"""/v/<token>: the link inside every QR code.

A GET never changes anything (Outlook Safe Links, chat previews and similar bots open these links):
- on a phone where a scanning staff member is signed in with a PIN (session cookie), it opens the scanner
  app, which redeems the code with a JSON POST from JavaScript (bots do not run it);
- for anyone else, a public status page: first name and last initial, the voucher and whether it is
  still valid. No email or other personal details. Views are counted on the token, nothing else.
"""
from odoo import _, fields, http
from odoo.http import request
from odoo.tools.misc import format_datetime

from odoo.addons.ilri_event_voucher.controllers.scanner_pin import (
    SESSION_COOKIE, IlriScannerPin, _throttled)
from odoo.addons.ilri_event_voucher.models.voucher_token import TOKEN_RE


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

    def _had_session(self, event):
        """A scanner of this event signed in on this browser before (now locked or idle)."""
        cookie = request.httprequest.cookies.get(SESSION_COOKIE)
        if not cookie:
            return False
        from odoo.addons.ilri_event_voucher.models.voucher_scanner import token_hash
        return bool(request.env['ilri.voucher.scanner.session'].sudo().search_count(
            [('token_hash', '=', token_hash(cookie)), ('scanner_id.event_id', '=', event.id)], limit=1))

    @http.route('/v/<string:token>', type='http', auth='public', methods=['GET'], sitemap=False)
    def qr_link(self, token, staff=None, **kwargs):
        ip = request.httprequest.remote_addr or ''
        if _throttled('v:' + ip):
            response = request.make_response(_("Too many requests. Wait a minute."), status=429)
            return self._headers(response)
        record = request.env['ilri.voucher.token']._ilri_find(token) if TOKEN_RE.match(token or '') else None
        event = record.event_id if record else None
        if record and record.active and event:
            pin = IlriScannerPin()
            if not pin._closed(event) and (pin._session(event, touch=False) or staff or self._had_session(event)):
                return self._headers(pin._render_page(event, pending={'token': record.token, 'kind': record.kind}))
        if record:
            record._ilri_count_view()
        values = self._status(record)
        response = request.render('ilri_event_voucher.qr_status_page', values)
        return self._headers(response)

    def _status(self, record):
        """What the public page shows. Never the email, the ticket number or anything else personal."""
        values = {'valid': False, 'name': '', 'kind': '', 'status': _("Not valid"), 'detail': '',
                  'event': '', 'token': record.token if record else '',
                  'short_code': record.short_code if record else '', 'staff_url': '', 'vote_url': ''}
        if not record:
            values['detail'] = _("This code is not a ticket or voucher.")
            return values
        reg = record.registration_id.sudo()
        event = reg.event_id
        tz = event.date_tz or 'Africa/Nairobi'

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
            'staff_url': '/v/%s?staff=1' % record.token,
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
            used = scans.filtered(lambda r: r.kind == kind)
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
        for kind in (('meal', 'drinks') if record.kind == 'all' else (record.kind,)):
            allowance, used = left_of(kind)
            left = max(0, allowance - (sum(r.quantity or 1 for r in used) if kind == 'drinks' else len(used)))
            last = last or used[:1]
            if left:
                parts.append((_("1 meal left") if left == 1 else _("%s meals left", left)) if kind == 'meal'
                             else (_("1 drink left") if left == 1 else _("%s drinks left", left)))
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
