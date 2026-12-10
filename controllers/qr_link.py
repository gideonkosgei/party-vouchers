"""/v/<token>: the link inside every QR code.

A GET never changes anything (Outlook Safe Links, chat previews and similar bots open these links). What
it shows, in this order:
a) a scanner session is active on this phone: the scanner app, which redeems the code with a JSON POST from
   JavaScript at that scanner's station (bots do not run it);
b) no session, but this phone is a staff device of the event (DEVICE_COOKIE, set by a correct PIN): the PIN
   keypad, then the same redeem flow;
c) anyone else, i.e. every attendee's phone: the attendee's ticket page (never the PIN keypad, and no
   staff sign-in link: staff open /voucher/scan/<event> directly);
d) an unknown or replaced code: "This ticket link isn't valid."
"""
from datetime import timezone

from odoo import _, fields, http
from odoo.http import request
from odoo.tools.misc import format_datetime

from odoo.addons.ilri_event_voucher.controllers.scanner_pin import IlriScannerPin, _throttled
from odoo.addons.ilri_event_voucher.controllers.screen_share import share_values
from odoo.addons.ilri_event_voucher.models.voucher_token import TOKEN_RE


def opens_in(moment, now):
    """'in 12 min' until voting opens (the page counts down from opens_ms in the browser too)."""
    minutes = max(0, int(-(-(moment - now).total_seconds() // 60)))   # rounded up: never "in 0 min" too early
    if minutes >= 120:
        text = _("in %s h", minutes // 60)
    elif minutes >= 1:
        text = _("in %s min", minutes)
    else:
        text = _("in less than a minute")
    return {'opens_in': text, 'opens_minutes': minutes,
            'now_ms': int(now.replace(tzinfo=timezone.utc).timestamp() * 1000),
            'opens_ms': int(moment.replace(tzinfo=timezone.utc).timestamp() * 1000)}


def public_name(name):
    parts = (name or '').split()
    if not parts:
        return _("Guest")
    return parts[0] if len(parts) == 1 else '%s %s.' % (parts[0], parts[-1][0].upper())


class IlriQrLink(http.Controller):

    def _headers(self, response):
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        response.headers['Cache-Control'] = 'no-store'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Frame-Options'] = 'DENY'
        return response

    @http.route('/v/<string:token>', type='http', auth='public', methods=['GET'], sitemap=False)
    def qr_link(self, token, sent=None, **kwargs):
        ip = request.httprequest.remote_addr or ''
        if _throttled('v:' + ip):
            response = request.make_response(_("Too many requests. Wait a minute."), status=429)
            return self._headers(response)
        record = request.env['ilri.voucher.token']._ilri_find(token) if TOKEN_RE.match(token or '') else None
        event = record.event_id if record else None
        if not record or not record.active or not event:
            return self._headers(request.render('ilri_event_voucher.ticket_page', {'state': 'invalid'}))
        pin = IlriScannerPin()
        if not pin._closed(event) and (pin._session(event, touch=False) or pin._device(event)):
            return self._headers(pin._render_page(event, pending={'token': record.token, 'kind': record.kind}))
        record._ilri_count_view()
        values = self._ticket_values(record)
        values['sent'] = {'photo': _("Thanks! Your photo shows on the big screen once it's approved."),
                          'message': _("Thanks! Your note shows on the big screen once it's approved."),
                          'culture': _("Thanks! Your culture joins the big screen once it's approved."),
                          'poll': _("Thanks for answering!")}.get(sent, '') if values.get('state') == 'ticket' else ''
        return self._headers(request.render('ilri_event_voucher.ticket_page', values))

    # ------------------------------------------------------------ the attendee's ticket page

    def _ticket_values(self, record):
        """The attendee's own ticket: greeting, event, voting, and what is left on the ticket. Reads only."""
        reg = record.registration_id.sudo()
        event = reg.event_id
        tz = event._ilri_tz()

        def when(dt, pattern='HH:mm'):
            return format_datetime(request.env, dt, tz=tz, dt_format=pattern) if dt else ''

        venue = event._ilri_venue_short()
        values = {
            'state': 'ticket', 'first_name': (reg.name or '').split()[0] if (reg.name or '').split() else _("there"),
            'event_line': ' · '.join(p for p in (event.name, when(event.date_begin, 'EEE d MMM'), venue) if p),
        }
        if reg.state not in ('open', 'done'):
            return dict(values, state='cancelled' if reg.state == 'cancel' else 'unconfirmed')
        scans = reg.ilri_redemption_ids.filtered(lambda r: r.state == 'valid')
        checkin = scans.filtered(lambda r: r.kind == 'checkin').sorted('redeemed_at')[:1]
        checked_at = checkin.redeemed_at or reg.checkin_datetime if reg.state == 'done' else False
        meals = scans.filtered(lambda r: r._ilri_is('plate')).sorted('redeemed_at')
        drinks_used = sum(r.quantity or 1 for r in scans.filtered(lambda r: r.kind == 'drinks'))
        desserts = scans.filtered(lambda r: r._ilri_is('dessert')).sorted('redeemed_at')
        mode = reg.event_id.ilri_dessert_mode or 'none'
        meal_allowance, drink_allowance = reg.meal_allowance, reg.drinks_allowance
        dessert_allowance = reg.dessert_allowance
        if not meal_allowance:
            meal = _("Not included")
        elif len(meals) >= meal_allowance:
            meal = _("Served %s", when(meals[-1:].redeemed_at))
        elif meal_allowance == 1:
            meal = _("Available")
        else:
            meal = _("%(left)s of %(total)s available", left=meal_allowance - len(meals), total=meal_allowance)
        values['rows'] = [
            {'label': _("Entry"), 'value': (_("Checked in %s", when(checked_at)) if checked_at else _("Checked in"))
             if reg.state == 'done' else _("Not yet"), 'done': reg.state == 'done'},
            {'label': {'separate': _("Plate"), 'with_plate': _("Meal & dessert")}.get(mode, _("Meal")),
             'value': meal, 'done': bool(meal_allowance) and len(meals) >= meal_allowance},
        ]
        if dessert_allowance and mode == 'separate':
            opens = reg.event_id.ilri_dessert_opens_at
            if len(desserts) >= dessert_allowance:
                dessert = _("Served %s", when(desserts[-1:].redeemed_at))
            elif opens and fields.Datetime.now() < opens:
                dessert = _("From %s", when(opens))
            elif dessert_allowance == 1:
                dessert = _("Available")
            else:
                dessert = _("%(left)s of %(total)s available", left=dessert_allowance - len(desserts),
                            total=dessert_allowance)
            values['rows'].append({'label': _("Dessert"), 'value': dessert,
                                   'done': len(desserts) >= dessert_allowance})
        values['rows'] += [
            {'label': _("Drinks"), 'value': _("Up to %(total)s · %(used)s served", total=drink_allowance,
                                                used=drinks_used) if drink_allowance else _("Not included"),
             'done': bool(drink_allowance) and drinks_used >= drink_allowance},
        ]
        values['voting'] = self._voting_values(reg, record, when)
        values['share'] = share_values(reg, record.token)
        return values

    def _voting_values(self, reg, record, when):
        """The VOTE NOW card: open categories (✓ once voted), or when voting opens; None: nothing to show."""
        from odoo.addons.ilri_event_voucher.controllers.raffle_vote import IlriVote
        admit = record if record.kind == 'admit' else request.env['ilri.voucher.token'].sudo().search(
            [('registration_id', '=', reg.id), ('kind', '=', 'admit'), ('active', '=', True)], limit=1)
        if not admit:
            return None
        categories = IlriVote()._categories(reg.event_id)
        now = fields.Datetime.now()
        phases = {cat.id: IlriVote._phone_phase(cat, now) for cat in categories}
        open_cats = categories.filtered(lambda c: phases[c.id] == 'open')
        if not open_cats:
            upcoming = categories.filtered(lambda c: phases[c.id] == 'scheduled' and c.opens_at and c.opens_at > now)
            first = min(upcoming.mapped('opens_at')) if upcoming else False
            return {'open': False, 'opens': when(first), **opens_in(first, now)} if first else None
        voted = set(request.env['event.vote'].sudo().search(
            [('voter_registration_id', '=', reg.id), ('category_id', 'in', open_cats.ids)]).category_id.ids)
        refusal = open_cats[0]._ilri_voter_refusal(reg)
        return {
            'open': True,
            'categories': [{'name': c.name, 'voted': c.id in voted} for c in open_cats],
            'all_voted': all(c.id in voted for c in open_cats),
            'url': '/vote/%s' % admit.token,
            'blocked': {'not_checked_in': _("Check in at the gate to vote"),
                        'comp': _("Complimentary tickets can't vote"),
                        'not_eligible': _("This ticket can't vote")}.get(refusal, ''),
        }

    def _status(self, record):
        """What the public page shows. Never the email, the ticket number or anything else personal."""
        values = {'valid': False, 'name': '', 'kind': '', 'status': _("Not valid"), 'detail': '',
                  'event': '', 'token': record.token if record else '',
                  'short_code': record.short_code if record else '', 'vote_url': ''}
        if not record:
            values['detail'] = _("This code is not a ticket or voucher.")
            return values
        reg = record.registration_id.sudo()
        event = reg.event_id
        tz = event._ilri_tz()

        def when(dt):
            return format_datetime(request.env, dt, tz=tz, dt_format='HH:mm') if dt else ''

        # voting: the admission QR leads to /vote/<token> while a category is open
        if record.kind == 'admit' and record.active and reg.state in ('open', 'done') and any(
                cat._ilri_phase() == 'open' for cat in event.ilri_vote_category_ids):
            values['vote_url'] = '/vote/%s' % record.token
        values.update({
            'name': public_name(reg.name),
            'kind': {'admit': _("Admission ticket"), 'meal': _("Meal voucher"), 'drinks': _("Drinks voucher"),
                     'all': _("Meal + drinks voucher")}[record.kind]
            + (' %s' % record.number if record.kind == 'drinks' and record.number else ''),
            'event': event.name or '',
        })
        if not record.active:
            values['detail'] = _("This code was replaced by a newer ticket.")
            return values
        if reg.state == 'cancel':
            values['status'] = _("Cancelled")
            return values
        if reg.state == 'draft':
            values['status'] = _("Not confirmed")
            return values
        scans = reg.ilri_redemption_ids.filtered(lambda r: r.state == 'valid')
        if record.kind == 'admit':
            if reg.state == 'done':
                checkin = scans.filtered(lambda r: r.kind == 'checkin')[:1]
                values['status'] = _("Checked in at %s", when(checkin.redeemed_at or reg.checkin_datetime)) \
                    if (checkin or reg.checkin_datetime) else _("Checked in")
                values['valid'] = True
            else:
                values.update(valid=True, status=_("Valid"))
            return values

        def left_of(kind):
            allowance = reg[f'{kind}_allowance']
            used = scans.filtered(lambda r: r._ilri_is('plate' if kind == 'meal' else kind))
            return allowance, used

        if record.kind == 'drinks' and record.number:
            used = scans.filtered(lambda r: r.kind == 'drinks' and r.voucher_code == 'D%s' % record.number)[:1]
            if used:
                values['status'] = _("Drink already served at %s", when(used.redeemed_at))
            else:
                values.update(valid=True, status=_("Valid · 1 drink"))
            return values
        parts = []
        last = None
        # meal and combined vouchers also cover the dessert when it is scanned apart from the plate
        dessert = ('dessert',) if reg.event_id.ilri_dessert_mode == 'separate' else ()
        kinds = {'all': ('meal',) + dessert + ('drinks',), 'meal': ('meal',) + dessert}.get(record.kind, (record.kind,))
        for kind in kinds:
            allowance, used = left_of(kind)
            left = max(0, allowance - (sum(r.quantity or 1 for r in used) if kind == 'drinks' else len(used)))
            last = last or used[:1]
            if left:
                if kind == 'meal':
                    parts.append(_("1 meal left") if left == 1 else _("%s meals left", left))
                elif kind == 'dessert':
                    parts.append(_("1 dessert left") if left == 1 else _("%s desserts left", left))
                else:
                    parts.append(_("1 drink left") if left == 1 else _("%s drinks left", left))
        if parts:
            values.update(valid=True, status=_("Valid · %s", ', '.join(parts)))
        elif record.kind == 'meal' and last:
            values['status'] = _("Meal already used at %s", when(last.redeemed_at))
        elif last:
            values['status'] = _("All drinks used (last at %s)", when(last.redeemed_at)) if record.kind == 'drinks' \
                else _("Fully used (last at %s)", when(last.redeemed_at))
        else:
            values['status'] = _("Nothing on this voucher")
        return values
