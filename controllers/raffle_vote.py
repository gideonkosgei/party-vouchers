"""Public pages of raffles and voting.

/vote/<token>             attendees vote with the admission QR of their ticket (no sign-in, no names typed)
/event/<slug>/screen      the big screen (projector), protected by the display key in its URL
/event/<slug>/present     the presenter (event managers): steps through what the big screen reveals
"""
import io
import json
import re
import threading
import time
from collections import defaultdict, deque

from odoo import _, fields, http
from odoo.exceptions import AccessError
from odoo.http import content_disposition, request
from odoo.tools import consteq

from odoo.addons.ilri_event_voucher.controllers.qr_link import opens_in, public_name
from odoo.addons.ilri_event_voucher.models.presenter_control import device_name
from odoo.addons.ilri_event_voucher.models.vote import REFUSALS
from odoo.addons.ilri_event_voucher.models.voucher_token import TOKEN_RE

VOTES_PER_MINUTE_TOKEN = 10   # a voter needs one POST per category
VOTES_PER_MINUTE_IP = 120     # a venue Wi-Fi puts many phones behind one IP
_votes = defaultdict(deque)
_votes_lock = threading.Lock()


def _vote_throttled(token, ip):
    now = time.monotonic()
    with _votes_lock:
        for key, limit in (('t:' + token, VOTES_PER_MINUTE_TOKEN), ('i:' + ip, VOTES_PER_MINUTE_IP)):
            calls = _votes[key]
            while calls and now - calls[0] > 60:
                calls.popleft()
            if len(calls) >= limit:
                return True
        for key in ('t:' + token, 'i:' + ip):
            _votes[key].append(now)
        if len(_votes) > 5000:
            for key in [k for k, v in _votes.items() if not v or now - v[-1] > 60]:
                del _votes[key]
    return False


def initials(name):
    parts = [p for p in (name or '').split() if p[:1].isalpha()]
    return ((parts[0][0] + (parts[-1][0] if len(parts) > 1 else '')) if parts else '?').upper()


def _no_store(response):
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


class IlriVote(http.Controller):

    # ------------------------------------------------------------ voter

    def _voter(self, token):
        """The attendee of an active admission token (None: not a voter's ticket)."""
        if not TOKEN_RE.match(token or ''):
            return None, None
        record = request.env['ilri.voucher.token'].sudo()._ilri_find(token, active_only=True)
        if not record or record.kind != 'admit':
            return None, None
        return record, record.registration_id.sudo()

    def _categories(self, event):
        """Categories attendees see: open or done ones, and drafts with an opening time ("Voting opens 20:00")."""
        return event.sudo().ilri_vote_category_ids.filtered(lambda c: c.state != 'draft' or c.opens_at)

    @staticmethod
    def _phone_phase(category, now=None):
        phase = category._ilri_phase(now)
        return 'scheduled' if phase == 'draft' else phase

    @http.route('/vote/<string:token>', type='http', auth='public', methods=['GET'], sitemap=False)
    def vote_page(self, token, c=None, q=None, done=None, error=None, **kwargs):
        record, voter = self._voter(token)
        values = {'token': token, 'state': 'invalid', 'csrf': request.csrf_token()}
        if voter and voter.state in ('open', 'done'):
            values.update(self._page_values(token, voter, c, q, done, error))
        elif voter:
            values.update(state='not_eligible', voter_name=public_name(voter.name))
        return _no_store(request.render('ilri_event_voucher.vote_page', values))

    def _page_values(self, token, voter, c, q, done, error):
        event = voter.event_id
        categories = self._categories(event)
        votes = request.env['event.vote'].sudo().search(
            [('voter_registration_id', '=', voter.id), ('category_id', 'in', categories.ids)])
        voted = {v.category_id.id: v for v in votes}
        now = fields.Datetime.now()
        phases = {cat.id: self._phone_phase(cat, now) for cat in categories}
        current = categories.filtered(lambda cat: str(cat.id) == str(c))[:1] or \
            categories.filtered(lambda cat: phases[cat.id] == 'open' and cat.id not in voted)[:1] or \
            categories.filtered(lambda cat: phases[cat.id] in ('open', 'scheduled'))[:1] or categories[:1]
        values = {
            'event': event, 'voter_name': public_name(voter.name),
            'pills': [{'id': cat.id, 'name': cat.name, 'current': cat == current, 'done': cat.id in voted,
                       'closed': phases[cat.id] in ('closed', 'presented')} for cat in categories],
            'error': REFUSALS.get(error) and _(REFUSALS[error]),
        }
        if not current:
            return dict(values, state='no_categories')
        refusal = current._ilri_voter_refusal(voter)
        phase = phases[current.id]
        index = list(categories).index(current) + 1
        upcoming = categories.filtered(lambda cat: phases[cat.id] == 'open' and cat.id not in voted)
        words = (current.name or '').split(' ', 1)
        values.update({
            'category': current, 'index': index, 'count': len(categories), 'phase': phase,
            'cat_title': words[0], 'cat_accent': words[1] if len(words) > 1 else '',
            'opens': current._ilri_local(current.opens_at, 'EEE d MMM, HH:mm'),
            'countdown': opens_in(current.opens_at, now) if current.opens_at and current.opens_at > now else False,
            'closes': current._ilri_local(current.closes_at),
            'my_vote': voted.get(current.id) and voted[current.id].nominee_registration_id.name,
            'next_url': upcoming and '/vote/%s?c=%s' % (token, upcoming[0].id),
            'done': done and current.id in voted,
            'status_url': '/vote/%s/status?c=%s' % (token, current.id),
        })
        if refusal:
            return dict(values, state=refusal, next_url=False)
        if phase == 'presented' and current.results_visible_to == 'attendees_after_close':
            values['results'] = current._ilri_results()
        if phase != 'open' or current.id in voted:
            return dict(values, state=phase if current.id not in voted else 'voted')
        nominees = current._ilri_nominees()
        if not current.allow_self_vote:
            nominees -= voter
        query = (q or '').strip()
        if current.nominee_mode == 'any_attendee':
            nominees = nominees.filtered(lambda r: query.lower() in (r.name or '').lower())[:12] \
                if len(query) >= 2 else nominees.browse()
        lines = current._ilri_nominee_lines()
        values.update({
            'state': 'vote', 'query': query, 'search_mode': current.nominee_mode == 'any_attendee',
            'nominees': [dict({'id': r.id, 'name': r.name or '', 'initials': initials(r.name),
                               'ticket': '%04d' % r.id}, **self._nominee_photo(token, lines.get(r.id)))
                         for r in nominees],
        })
        return values

    @staticmethod
    def _nominee_photo(token, line):
        """The uploaded nominee photo for the voting page (a circle with the same crop as the big screen)."""
        if not line or not line.sudo().photo_unique:
            return {'photo': False, 'photo_style': ''}
        crop = line._ilri_crop()
        return {'photo': '/vote/%s/nominee/%s/%s' % (token, line.id, line.photo_unique),
                'photo_style': 'object-position:%(x)s%% %(y)s%%;transform:scale(%(zoom)s);'
                               'transform-origin:%(x)s%% %(y)s%%' % crop}

    @http.route('/vote/<string:token>/nominee/<int:line_id>/<string:unique>', type='http', auth='public',
                methods=['GET'], sitemap=False)
    def vote_nominee_photo(self, token, line_id, unique, **kwargs):
        """A nominee's photo for voters of the same event (their ticket token), nobody else."""
        _record, voter = self._voter(token)
        if not voter or voter.state not in ('open', 'done'):
            return request.make_response('', status=403)
        line = request.env['event.vote.nominee'].sudo().browse(line_id).exists()
        if not line or line.event_id != voter.event_id or not line.photo:
            return request.not_found()
        return self._image_response(line, 'photo')

    @staticmethod
    def _image_response(record, field):
        stream = request.env['ir.binary']._get_image_stream_from(record, field)
        response = stream.get_response(max_age=60)
        response.headers['Cache-Control'] = 'private, max-age=60'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    @http.route('/vote/<string:token>/status', type='http', auth='public', methods=['GET'], sitemap=False)
    def vote_status(self, token, c=None, **kwargs):
        """The phase of a category, polled every 5 s by the phone: it reloads when voting opens or closes."""
        _record, voter = self._voter(token)
        if not voter or voter.state not in ('open', 'done'):
            return _no_store(request.make_json_response({'phase': 'invalid'}, status=403))
        category = self._categories(voter.event_id).filtered(lambda cat: str(cat.id) == str(c))
        return _no_store(request.make_json_response({'phase': self._phone_phase(category) if category else 'gone'}))

    @http.route('/vote/<string:token>', type='http', auth='public', methods=['POST'], sitemap=False)
    def vote_cast(self, token, category_id=None, nominee_id=None, **kwargs):
        ip = request.httprequest.remote_addr or ''
        agent = request.httprequest.headers.get('User-Agent', '')
        record, voter = self._voter(token)
        Vote = request.env['event.vote'].sudo()
        category = request.env['event.vote.category'].sudo().browse(
            int(category_id) if (category_id or '').isdigit() else 0).exists()
        nominee = request.env['event.registration'].sudo().browse(
            int(nominee_id) if (nominee_id or '').isdigit() else 0).exists()
        if _vote_throttled(token or '', ip):
            Vote.env['event.vote.log'].sudo().create({
                'event_id': voter.event_id.id if voter else False, 'category_id': category.id or False,
                'voter_registration_id': voter.id if voter else False, 'result': 'rate_limited',
                'token_hint': (token or '')[:6], 'ip': ip, 'user_agent': agent[:255]})
            code = 'rate_limited'
        else:
            _vote, code = Vote._ilri_cast(voter, category, nominee, ip=ip, user_agent=agent, token_hint=token)
        if not voter:
            return _no_store(request.render('ilri_event_voucher.vote_page', {'token': token, 'state': 'invalid'}))
        target = '/vote/%s?c=%s' % (token, category.id or '')
        return request.redirect(target + ('&done=1' if not code else '&error=%s' % code), code=303)

    # ------------------------------------------------------------ big screen

    def _screen_event(self, slug, key):
        match = re.search(r'(\d+)$', slug or '')
        event = request.env['event.event'].sudo().browse(int(match.group(1)) if match else 0).exists()
        stored = event.ilri_screen_token if event else ''
        if not event or not stored or not key or not consteq(stored, key):
            return None
        return event

    @http.route('/event/<string:slug>/screen', type='http', auth='public', methods=['GET'], sitemap=False)
    def screen(self, slug, key=None, preview=None, token=None, fs=None, **kwargs):
        """The big screen. preview=1: the presenter's mini preview (not counted as a display, no cursor
        hiding, no sound of its own). token= is the same as key=. fs=1 (the launcher's "Open on this
        computer"): asks for full screen."""
        key = key or token
        event = self._screen_event(slug, key)
        if not event:
            response = request.render('ilri_event_voucher.screen_refused', {}, status=403)
            return _no_store(response)
        first = event._ilri_screen_payload()
        state_url = '/event/%s/screen/state?key=%s' % (slug, key) + ('&preview=1' if preview else '')
        response = request.render('ilri_event_voucher.screen_page', {
            'event': event, 'state_url': state_url, 'preview': bool(preview),
            'image_url': '/event/%s/screen/image/' % slug, 'key': key, 'fullscreen': bool(fs) and not preview,
            'first': first, 'first_json': json.dumps(first)})
        if preview:
            response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        return _no_store(response)

    @http.route('/event/<string:slug>/screen/state', type='http', auth='public', methods=['GET'], sitemap=False)
    def screen_state(self, slug, key=None, client=None, preview=None, **kwargs):
        event = self._screen_event(slug, key)
        if not event:
            return _no_store(request.make_json_response({'error': 'bad_key'}, status=403))
        if client and not preview:
            request.env['ilri.screen.display'].sudo()._ilri_seen(event, re.sub(r'[^\w-]', '', client))
        return _no_store(request.make_json_response(event._ilri_screen_payload()))

    @http.route(['/event/<string:slug>/screen/image/<string:kind>/<int:record_id>',
                 '/event/<string:slug>/screen/image/<string:kind>/<int:record_id>/<string:unique>'],
                type='http', auth='public', methods=['GET'], sitemap=False)
    def screen_image(self, slug, kind, record_id, key=None, unique=None, **kwargs):
        """Pictures of the big screen: approved photo posts, prize pictures, approved spotlights, nominee
        photos. Anything else (a pending or hidden photo, another event's picture) is 404."""
        event = self._screen_event(slug, key)
        if not event:
            return request.make_response('', status=403)
        env = request.env
        record, field = None, 'image'
        if kind == 'post':
            record = env['event.screen.post'].sudo().browse(record_id).exists()
            if record and (record.event_id != event or record.state != 'approved' or record.kind != 'photo'):
                record = None
            field = 'image' if kwargs.get('full') else 'image_1024'
        elif kind == 'prize':
            record = env['event.raffle.prize'].sudo().browse(record_id).exists()
            if record and record.raffle_id.event_id != event:
                record = None
        elif kind == 'spot':
            record = env['event.screen.spotlight'].sudo().browse(record_id).exists()
            if record and (record.event_id != event or not record.colleague_approved or not record.active):
                record = None
        elif kind in ('nominee', 'honoree'):
            record = env['event.vote.nominee' if kind == 'nominee' else 'event.service.honoree'].sudo().browse(
                record_id).exists()
            if record and (record.event_id != event or (kind == 'honoree' and not record.consent_to_display)):
                record = None
            field = 'photo'
        if not record or not record[field]:
            return request.not_found()
        return self._image_response(record, field)

    # ------------------------------------------------------------ presenter

    def _presenter_event(self, slug):
        if not request.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can present."))
        match = re.search(r'(\d+)$', slug or '')
        return request.env['event.event'].browse(int(match.group(1)) if match else 0).exists()

    @http.route('/event/<string:slug>/present', type='http', auth='user', methods=['GET'], sitemap=False)
    def present(self, slug, kind=None, id=None, **kwargs):
        """The presenter, on a phone or laptop. ?kind=vote&id=<category> (raffle, or service for the long
        service awards) opens it at that item."""
        event = self._presenter_event(slug)
        if not event:
            return request.not_found()
        event._ilri_remember()
        config = {
            'event_id': event.id, 'name': event.name,
            'kind': kind if kind in ('vote', 'raffle', 'service') else '',
            'id': int(id) if (id or '').isdigit() else 0,
            'preview_url': '%s&preview=1' % event._ilri_screen_url(),
            'back_url': '/odoo/event-dashboard',
        }
        return _no_store(request.render('ilri_event_voucher.presenter_page', {
            'event': event, 'config_json': json.dumps(config)}))

    @http.route('/event/<string:slug>/present/state', type='json', auth='user', methods=['POST'], sitemap=False)
    def present_state(self, slug, kind=None, id=None, session=None, **kwargs):
        event = self._presenter_event(slug)
        if not event:
            return {'error': 'not_found'}
        return event.ilri_present_state(kind, id, session=session, device=self._device())

    @http.route('/event/<string:slug>/present/action', type='json', auth='user', methods=['POST'], sitemap=False)
    def present_action(self, slug, action=None, kind=None, id=None, value=None, session=None, confirm=False,
                       **kwargs):
        """Every command carries the page's session key: only the driving session's commands go through."""
        event = self._presenter_event(slug)
        if not event:
            return {'error': 'not_found'}
        return event.ilri_present_action(action, kind, id, value=value, session=session, device=self._device(),
                                         confirm=bool(confirm))

    @staticmethod
    def _device():
        return device_name(request.httprequest.headers.get('User-Agent'))

    # ------------------------------------------------------------ exports

    @http.route('/ilri_voucher/raffle_export/<int:event_id>/<string:kind>', type='http', auth='user', methods=['GET'])
    def raffle_export(self, event_id, kind, **kwargs):
        """Raffle log (every draw) or vote results per category, as .xlsx."""
        if not request.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can export raffles and votes."))
        event = request.env['event.event'].browse(event_id).exists()
        if not event or kind not in ('raffles', 'votes'):
            return request.not_found()
        event = event.sudo()
        tz = event._ilri_tz()
        from odoo.tools.misc import format_datetime
        when = lambda dt: format_datetime(request.env, dt, tz=tz, dt_format='yyyy-MM-dd HH:mm:ss') if dt else ''
        sheets = []
        if kind == 'raffles':
            states = dict(request.env['event.raffle.draw']._fields['state']._description_selection(request.env))
            rows = [[d.raffle_id.name, d.prize_name or '', d.registration_id.name or '',
                     d.registration_id._ilri_ticket_code(), states.get(d.state, d.state), when(d.drawn_at),
                     d.drawn_by.name or '', d.note or '']
                    for d in request.env['event.raffle.draw'].sudo().search(
                        [('event_id', '=', event.id)], order='raffle_id, id')]
            sheets.append((_('Raffle log'), [_('Raffle'), _('Prize'), _('Name'), _('Ticket'), _('State'),
                                             _('Drawn at'), _('Drawn by'), _('Note')], rows))
        else:
            summary = []
            for category in event.ilri_vote_category_ids:
                eligible = category._ilri_eligible_voters()
                results = category._ilri_results()
                summary.append([category.name, category.state, results['total'], eligible,
                                round(100 * results['total'] / eligible) if eligible else 0])
                sheets.append((category.name, [_('Rank'), _('Name'), _('Ticket'), _('Votes'), _('%')],
                               [[r['rank'], r['name'], r['ticket'], r['votes'], r['pct']] for r in results['rows']]))
            sheets.insert(0, (_('Turnout'), [_('Category'), _('State'), _('Votes'), _('Eligible voters'),
                                             _('Turnout %')], summary))
        import xlsxwriter
        output = io.BytesIO()
        book = xlsxwriter.Workbook(output, {'in_memory': True})
        bold = book.add_format({'bold': True})
        used = set()
        for title, headers, rows in sheets:
            name = re.sub(r'[\[\]:*?/\\]', '-', title)[:31] or 'Sheet'
            while name.lower() in used:   # Excel ignores case in sheet names
                name = name[:28] + '-%d' % len(used)
            used.add(name.lower())
            sheet = book.add_worksheet(name)
            for col, header in enumerate(headers):
                sheet.write(0, col, header, bold)
            for r, row in enumerate(rows, 1):
                for col, value in enumerate(row):
                    sheet.write(r, col, value)
            sheet.freeze_panes(1, 0)
            sheet.set_column(0, len(headers) - 1, 20)
        book.close()
        filename = '%s - %s.xlsx' % (event.name.replace('/', '-'), _('raffle log') if kind == 'raffles' else _('votes'))
        return request.make_response(output.getvalue(), headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition(filename)),
        ])
