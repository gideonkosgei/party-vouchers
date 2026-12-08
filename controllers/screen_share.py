"""What attendees send to the big screen from their ticket page (/v/<token>): a photo, a thank-you note,
their culture, a poll answer.

GET pages only show a form; sending is a POST with the page's CSRF token, so link previews never post.
Everything sent waits for a manager's approval (poll answers are counted, never shown one by one).
"""
import base64

from odoo import _, http
from odoo.exceptions import UserError, ValidationError
from odoo.http import request

from odoo.addons.ilri_event_voucher.controllers.scanner_pin import _throttled
from odoo.addons.ilri_event_voucher.models.screen_content import (
    CAPTION_MAX, CULTURE_MAX, LIMITS, MESSAGE_MAX, PHOTO_MAX_BYTES, clean_photo)
from odoo.addons.ilri_event_voucher.models.voucher_token import TOKEN_RE

KINDS = ('photo', 'message', 'culture', 'poll')
TOGGLES = {'photo': 'ilri_share_photos', 'message': 'ilri_share_messages', 'culture': 'ilri_share_cultures',
           'poll': 'ilri_share_polls'}


def _headers(response):
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    response.headers['X-Frame-Options'] = 'DENY'
    return response


def attendee(token):
    """(token record, registration) of an active ticket link of a confirmed attendee, else (None, None)."""
    if not TOKEN_RE.match(token or ''):
        return None, None
    record = request.env['ilri.voucher.token'].sudo()._ilri_find(token, active_only=True)
    if not record or not record.registration_id or record.registration_id.state not in ('open', 'done'):
        return None, None
    return record, record.registration_id.sudo()


def open_polls(reg):
    event = reg.event_id
    if not event.ilri_share_polls:
        return request.env['event.poll']
    return event.ilri_poll_ids.filtered(lambda p: p.state == 'open' and len(p.option_ids) >= 2)


def answered(reg, polls):
    return request.env['event.poll.answer'].sudo().search(
        [('registration_id', '=', reg.id), ('poll_id', 'in', polls.ids)]).poll_id


def share_values(reg, token):
    """The "Share" card of the ticket page: a button per toggle that is on; None when every toggle is off."""
    event = reg.event_id
    Post = request.env['event.screen.post'].sudo()
    buttons = []
    labels = {'photo': _("Share a photo"), 'message': _("Send a thank-you"), 'culture': _("Add your culture"),
              'poll': _("Answer the poll")}
    for kind in KINDS:
        if not event[TOGGLES[kind]]:
            continue
        done = False
        if kind == 'poll':
            polls = open_polls(reg)
            if not polls:
                continue
            done = not (polls - answered(reg, polls))
        else:
            sent = Post.search_count([('registration_id', '=', reg.id), ('kind', '=', kind)])
            done = sent >= LIMITS[kind]
        buttons.append({'kind': kind, 'label': labels[kind], 'done': done,
                        'url': '/v/%s/share/%s' % (token, kind)})
    if not buttons:
        return None
    blocked = event.ilri_share_require_checkin and reg.state != 'done'
    return {'buttons': buttons, 'blocked': _("Check in at the gate to share") if blocked else ''}


class IlriScreenShare(http.Controller):

    def _refusal(self, reg, kind):
        event = reg.event_id
        if kind not in KINDS or not event[TOGGLES[kind]]:
            return _("This is not open right now.")
        if event.ilri_share_require_checkin and reg.state != 'done':
            return _("Check in at the gate first.")
        return ''

    def _page(self, token, reg, kind, error='', values=None):
        event = reg.event_id
        data = {'token': token, 'kind': kind, 'error': error, 'csrf': request.csrf_token(),
                'first_name': (reg.name or '').split()[0] if (reg.name or '').split() else _("there"),
                'back_url': '/v/%s' % token, 'caption_max': CAPTION_MAX, 'message_max': MESSAGE_MAX,
                'culture_max': CULTURE_MAX, 'event_name': event.name, 'values': values or {}}
        if kind == 'poll':
            polls = open_polls(reg)
            todo = polls - answered(reg, polls)
            data['poll'] = todo[:1]
        if kind == 'culture':
            data['left'] = max(0, LIMITS['culture'] - request.env['event.screen.post'].sudo().search_count(
                [('registration_id', '=', reg.id), ('kind', '=', 'culture')]))
        return _headers(request.render('ilri_event_voucher.share_page', data))

    @http.route('/v/<string:token>/share/<string:kind>', type='http', auth='public', methods=['GET'], sitemap=False)
    def share_form(self, token, kind, **kwargs):
        _record, reg = attendee(token)
        if not reg:
            return _headers(request.render('ilri_event_voucher.ticket_page', {'state': 'invalid'}))
        refusal = self._refusal(reg, kind)
        if refusal:
            return request.redirect('/v/%s' % token, code=303)
        return self._page(token, reg, kind)

    @http.route('/v/<string:token>/share/<string:kind>', type='http', auth='public', methods=['POST'],
                sitemap=False)
    def share_send(self, token, kind, **post):
        ip = request.httprequest.remote_addr or ''
        if _throttled('share:' + ip, 'share:' + (token or '')):
            return _headers(request.make_response(_("Too many requests. Wait a minute."), status=429))
        _record, reg = attendee(token)
        if not reg:
            return _headers(request.render('ilri_event_voucher.ticket_page', {'state': 'invalid'}))
        refusal = self._refusal(reg, kind)
        if refusal:
            return self._page(token, reg, kind, refusal)
        try:
            if kind == 'poll':
                self._answer(reg, post)
            else:
                self._post(reg, kind, post)
        except (UserError, ValidationError) as error:
            return self._page(token, reg, kind, error.args[0] if error.args else str(error), post)
        return request.redirect('/v/%s?sent=%s' % (token, kind), code=303)

    def _post(self, reg, kind, post):
        Post = request.env['event.screen.post'].sudo()
        used = Post.search_count([('registration_id', '=', reg.id), ('kind', '=', kind)])
        values = {'event_id': reg.event_id.id, 'registration_id': reg.id, 'kind': kind, 'state': 'pending'}
        if kind == 'photo':
            if used >= LIMITS['photo']:
                raise UserError(_("You've shared %s photos, the most for one person. Thank you!", LIMITS['photo']))
            upload = post.get('photo')
            data = upload.read(PHOTO_MAX_BYTES + 1) if hasattr(upload, 'read') else b''
            caption = ' '.join((post.get('caption') or '').split())
            if len(caption) > CAPTION_MAX:
                raise UserError(_("Keep the caption to %s characters.", CAPTION_MAX))
            Post.with_context(ilri_photo_clean=True).create(
                dict(values, image=base64.b64encode(clean_photo(data)), text=caption))
        elif kind == 'message':
            if used >= LIMITS['message']:
                raise UserError(_("You've sent %s notes, the most for one person. Thank you!", LIMITS['message']))
            text = ' '.join((post.get('text') or '').split())
            if not text:
                raise UserError(_("Write your thank-you first."))
            if len(text) > MESSAGE_MAX:
                raise UserError(_("Keep it to %s characters.", MESSAGE_MAX))
            Post.create(dict(values, text=text))
        else:
            entries = [' '.join((post.get(name) or '').split()) for name in ('culture', 'culture2')]
            entries = [e for e in entries if e]
            if not entries:
                raise UserError(_("Name your culture first."))
            if any(len(e) > CULTURE_MAX for e in entries):
                raise UserError(_("Keep each culture to %s characters.", CULTURE_MAX))
            if used + len(entries) > LIMITS['culture']:
                raise UserError(_("You can add up to %s cultures.", LIMITS['culture']))
            Post.create([dict(values, text=e) for e in entries])

    def _answer(self, reg, post):
        polls = open_polls(reg)
        poll = polls.filtered(lambda p: str(p.id) == str(post.get('poll_id')))
        if not poll:
            raise UserError(_("This poll is closed."))
        option = poll.option_ids.filtered(lambda o: str(o.id) == str(post.get('option_id')))
        if not option:
            raise UserError(_("Pick an answer."))
        Answer = request.env['event.poll.answer'].sudo()
        if Answer.search_count([('poll_id', '=', poll.id), ('registration_id', '=', reg.id)]):
            raise UserError(_("You already answered this poll."))
        try:
            with request.env.cr.savepoint():
                Answer.create({'poll_id': poll.id, 'option_id': option.id, 'registration_id': reg.id})
        except Exception:  # noqa: BLE001 - the unique constraint: a double tap
            raise UserError(_("You already answered this poll."))
