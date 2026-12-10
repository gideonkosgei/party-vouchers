"""Public scanner page: staff sign in with a 4-digit PIN on any phone or tablet (no Odoo login).

GET  /voucher/scan/<event-slug>           the page (opens on the PIN lock screen)
JSON /voucher/scan/<event-slug>/state     who is signed in, stations, latest scans
JSON /voucher/scan/<event-slug>/login     {pin}
JSON /voucher/scan/<event-slug>/station   {station_id}
JSON /voucher/scan/<event-slug>/redeem    {code, check_in, device_time}
JSON /voucher/scan/<event-slug>/undo      {redemption_id}
JSON /voucher/scan/<event-slug>/lock
JSON /voucher/scan/<event-slug>/forget    sign out of this device (ends the session, removes the device marker)

The session is a random token kept server side (only its hash is stored) and sent back in an httpOnly
cookie. It ends after the event's idle time, after 12 hours, on Lock, or when the scanner is disabled.
A correct PIN also marks the phone as a staff device (DEVICE_COOKIE, see ilri.scanner.device): only then
does a ticket QR opened on it (/v/<token>) show the PIN keypad when the session is locked.
Every call checks the session and that its station is one of the scanner's; only redeem and undo run
as superuser, with the scanner in the context so each scan records who made it, from where.
"""
import json
import logging
import re
import secrets
import threading
import time
from collections import defaultdict, deque

from markupsafe import Markup

from odoo import _, fields, http
from odoo.http import request
from odoo.tools.misc import format_datetime

_logger = logging.getLogger(__name__)

SESSION_COOKIE = 'ilri_scan_session'
DEVICE_COOKIE = 'ilri_scanner_device'
BROWSER_COOKIE = 'ilri_scan_browser'
# Path / and SameSite=Lax: a QR link opened from the phone's camera app (/v/<token>) is a top-level
# navigation from another app, and must carry the session. Redeeming still needs a JSON POST from the page.
COOKIE_PATH = '/'
OLD_COOKIE_PATH = '/voucher/scan'
LOGIN_DELAY = 0.8          # every sign-in answer takes the same time, right or wrong
CALLS_PER_MINUTE = 120     # per IP and per session, all routes together (a fast scanner does ~30)
_calls = defaultdict(deque)
_calls_lock = threading.Lock()


def _throttled(*keys):
    """Small in-process sliding window. The PIN limit itself is in the database (audit log)."""
    now = time.monotonic()
    with _calls_lock:
        for key in keys:
            if not key:
                continue
            calls = _calls[key]
            while calls and now - calls[0] > 60:
                calls.popleft()
            if len(calls) >= CALLS_PER_MINUTE:
                return True
            calls.append(now)
        if len(_calls) > 5000:
            for key in [k for k, v in _calls.items() if not v or now - v[-1] > 60]:
                del _calls[key]
    return False


class IlriScannerPin(http.Controller):

    # ------------------------------------------------------------ helpers

    def _event(self, slug):
        match = re.search(r'-(\d+)$', slug or '')
        event = request.env['event.event'].sudo().browse(int(match.group(1)) if match else []).exists()
        if not event or event._ilri_scan_slug() != slug:
            return None
        return event

    def _closed(self, event):
        opens, closes = event._ilri_scanning_window()
        now = fields.Datetime.now()
        if opens and now < opens:
            return _("Scanning opens on %s.", format_datetime(request.env, opens, tz=event._ilri_tz(), dt_format='d MMM, HH:mm'))
        if (closes and now > closes) or not event.active:
            return _("Scanning for this event has closed.")
        return None

    def _client(self):
        httprequest = request.httprequest
        return httprequest.remote_addr or '', (httprequest.headers.get('User-Agent') or '')[:256]

    def _set_cookie(self, name, value, max_age):
        secure = request.httprequest.scheme == 'https'
        request.future_response.set_cookie(name, value, max_age=max_age, path=COOKIE_PATH, httponly=True,
                                           secure=secure, samesite='Lax')
        # earlier versions set the cookie on /voucher/scan, where it would shadow this one
        request.future_response.set_cookie(name, '', max_age=0, path=OLD_COOKIE_PATH, httponly=True,
                                           secure=secure, samesite='Lax')

    def _device(self, event):
        """This phone's valid staff-device marker for the event (empty: an attendee's phone, or signed out).
        A marker cookie that no longer counts (signed out, scanner disabled, event over) is removed."""
        token = request.httprequest.cookies.get(DEVICE_COOKIE)
        device = request.env['ilri.scanner.device'].sudo()._ilri_find(token, event)
        if token and not device and not request.env['ilri.scanner.device'].sudo().search_count(
                [('token_hash', '=', self._hash(token)), ('event_id', '!=', event.id), ('revoked_at', '=', False)]):
            self._set_cookie(DEVICE_COOKIE, '', 0)   # no longer a staff device for any event
        return device

    @staticmethod
    def _hash(token):
        from odoo.addons.ilri_event_voucher.models.voucher_scanner import token_hash
        return token_hash(token)

    def _browser_key(self):
        key = request.httprequest.cookies.get(BROWSER_COOKIE)
        if not key or not re.fullmatch(r'[\w-]{16,64}', key):
            key = secrets.token_urlsafe(18)
            self._set_cookie(BROWSER_COOKIE, key, 400 * 24 * 3600)
        return key

    def _session(self, event, touch=True):
        token = request.httprequest.cookies.get(SESSION_COOKIE)
        session = request.env['ilri.voucher.scanner.session'].sudo()._ilri_current(token, touch=touch)
        if session and session.scanner_id.event_id != event:
            return session.browse()
        return session

    class _Refused(Exception):
        """Answered to the page as {'refused': kind, 'message': ...} instead of an error dialog."""

    def _guard(self, slug, need_session=True):
        """(event, session); refuses on the rate limit, outside the scanning window, or without a session."""
        ip, _ua = self._client()
        token = request.httprequest.cookies.get(SESSION_COOKIE)
        if _throttled('ip:' + ip, token and 'tok:' + token[:16]):
            raise self._Refused('throttled', _("Too many requests. Wait a minute."))
        event = self._event(slug)
        if not event:
            raise self._Refused('missing', _("This scanner page does not exist."))
        closed = self._closed(event)
        if closed:
            raise self._Refused('closed', closed)
        session = self._session(event) if need_session else None
        if need_session and not session:
            raise self._Refused('locked', _("Locked. Enter your PIN."))
        return event, session

    def _answer(self, method, slug, **kwargs):
        try:
            return method(slug, **kwargs)
        except self._Refused as refused:
            return {'refused': refused.args[0], 'message': refused.args[1], 'signed_in': False}

    @staticmethod
    def _stations(scanner):
        stations = scanner.station_ids.filtered('active')
        if not stations:   # no stations assigned: any station of the event
            stations = request.env['ilri.voucher.station'].sudo().search(
                [('active', '=', True), ('event_id', 'in', [False, scanner.event_id.id])])
        return stations

    def _state(self, event, session):
        info = {
            'event': event._ilri_caption(),
            'event_name': event.name,
            'tz': event._ilri_tz(),
            'idle_minutes': event.ilri_idle_lock_minutes or 2,
            'max_tries': event.ilri_pin_max_tries or 5,
            'signed_in': bool(session),
        }
        if session:
            scanner = session.scanner_id
            stations = self._stations(scanner)
            info.update({
                'scanner': {'id': scanner.id, 'name': scanner.name},
                'stations': [{'id': s.id, 'name': s.name, 'type': s.station_type} for s in stations],
                'station_id': session.station_id.id if session.station_id in stations else False,
            })
            run, notice = session._ilri_sync_test_run(session.station_id)
            info['recent'] = request.env['ilri.voucher.redemption'].sudo()._ilri_recent(scanner=scanner, test_run=run)
            info['test_mode'] = run._ilri_banner() if run else False
            info['test_notice'] = notice
        return info

    def _scan_env(self, session):
        ip, ua = self._client()
        return request.env['ilri.voucher.redemption'].sudo().with_context(
            ilri_scanner_id=session.scanner_id.id, ilri_client_ip=ip, ilri_user_agent=ua, tz=session.event_id._ilri_tz())

    # ------------------------------------------------------------ routes

    @http.route('/voucher/scan/<string:slug>', type='http', auth='public', methods=['GET'], sitemap=False)
    def scanner_page(self, slug, **kwargs):
        event = self._event(slug)
        if not event:
            return request.not_found()
        return self._render_page(event)

    def _render_page(self, event, pending=None):
        """The scanner app; with pending = {'token': ...} it redeems that QR as soon as it can."""
        slug = event._ilri_scan_slug()
        self._browser_key()
        closed = self._closed(event)
        session = None if closed else self._session(event, touch=False)
        info = dict(self._state(event, session), slug=slug, closed=closed or False,
                    lang=(request.env.lang or 'en_US').replace('_', '-'),
                    confirm_before_redeem=event.ilri_confirm_before_redeem,
                    pending=pending or False,
                    legacy=bool(not event.ilri_legacy_codes_until
                                or fields.Datetime.now() <= event.ilri_legacy_codes_until))
        response = request.render('ilri_event_voucher.pin_scanner_page', {
            'event': event,
            # JSON inside <script>: no '<', '>' or '&' can close the tag
            'scanner_info': Markup(json.dumps(info).replace('<', '\\u003c').replace('>', '\\u003e')
                                   .replace('&', '\\u0026')),
        })
        response.headers['Cache-Control'] = 'no-store'
        response.headers['X-Frame-Options'] = 'DENY'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        # the in-app reader needs the camera on this page
        response.headers['Permissions-Policy'] = 'camera=(self)'
        return response

    @http.route('/voucher/scan/<string:slug>/state', type='json', auth='public', methods=['POST'])
    def scanner_state(self, slug):
        return self._answer(self._do_state, slug)

    def _do_state(self, slug):
        event, _session = self._guard(slug, need_session=False)
        return self._state(event, self._session(event, touch=False))

    @http.route('/voucher/scan/<string:slug>/login', type='json', auth='public', methods=['POST'])
    def scanner_login(self, slug, pin=None):
        started = time.monotonic()
        try:
            return self._answer(self._login, slug, pin=pin)
        finally:
            # same delay for every answer: the time taken tells nothing about the PIN
            time.sleep(max(0.0, LOGIN_DELAY - (time.monotonic() - started)))

    def _login(self, slug, pin):
        event, _session = self._guard(slug, need_session=False)
        ip, ua = self._client()
        browser = self._browser_key()
        pin = str(pin or '')[:8]
        Scanner = request.env['ilri.voucher.scanner'].sudo()
        # the scanner last signed in on this browser (locked or idle since): wrong PINs count against it too
        previous = request.env['ilri.voucher.scanner.session'].sudo().search(
            [('token_hash', '=', self._token_hash()), ('scanner_id.event_id', '=', event.id)], limit=1).scanner_id \
            if request.httprequest.cookies.get(SESSION_COOKIE) else Scanner
        scanner, error, left = Scanner._ilri_sign_in(event, pin, ip, ua, browser)
        if error == 'wrong' and previous:
            previous._ilri_register_wrong_pin()
            if previous.locked_until and previous.locked_until > fields.Datetime.now():
                error, left = 'locked', 0
            else:
                left = min(left, (event.ilri_pin_max_tries or 5) - previous.failed_attempts)
        if error:
            return {
                'ok': False,
                'error': error,
                'tries_left': left,
                'message': {
                    'wrong': _("Wrong PIN · %s tries left", left) if left != 1 else _("Wrong PIN · 1 try left"),
                    'locked': _("Too many tries. Locked for %s minutes.", event.ilri_pin_lock_minutes or 5),
                    'expired': _("This PIN has expired. Ask an event manager."),
                }[error],
            }
        stations = self._stations(scanner)
        station = scanner.last_station_id if scanner.last_station_id in stations else \
            stations if len(stations) == 1 else stations.browse()
        token = request.env['ilri.voucher.scanner.session'].sudo()._ilri_open(scanner, station, ip, ua)
        self._set_cookie(SESSION_COOKIE, token, 12 * 3600)
        marker, expires = request.env['ilri.scanner.device'].sudo()._ilri_issue(
            event, scanner, request.httprequest.cookies.get(DEVICE_COOKIE))
        self._set_cookie(DEVICE_COOKIE, marker, max(60, int((expires - fields.Datetime.now()).total_seconds())))
        scanner.write({'last_used_datetime': fields.Datetime.now()})
        session = request.env['ilri.voucher.scanner.session'].sudo()._ilri_current(token)
        return dict(self._state(event, session), ok=True)

    def _token_hash(self):
        from odoo.addons.ilri_event_voucher.models.voucher_scanner import token_hash
        return token_hash(request.httprequest.cookies.get(SESSION_COOKIE))

    @http.route('/voucher/scan/<string:slug>/station', type='json', auth='public', methods=['POST'])
    def scanner_station(self, slug, station_id=None):
        return self._answer(self._do_station, slug, station_id=station_id)

    def _do_station(self, slug, station_id=None):
        event, session = self._guard(slug)
        station = self._stations(session.scanner_id).filtered(lambda s: s.id == station_id)
        if not station:
            raise self._Refused('station', _("You are not assigned to this station."))
        session.write({'station_id': station.id})
        session.scanner_id.write({'last_station_id': station.id})
        return self._state(event, session)

    @http.route('/voucher/scan/<string:slug>/redeem', type='json', auth='public', methods=['POST'])
    def scanner_redeem(self, slug, code=None, check_in=False, device_time=None, voucher_type=None, source=None,
                       beverage=None, quantity=None, serve_more=False, confirm=False, part=None):
        return self._answer(self._do_redeem, slug, code=code, check_in=check_in, device_time=device_time,
                            voucher_type=voucher_type, source=source, beverage=beverage, quantity=quantity,
                            serve_more=serve_more, confirm=confirm, part=part)

    def _do_redeem(self, slug, code=None, check_in=False, device_time=None, voucher_type=None, source=None,
                   beverage=None, quantity=None, serve_more=False, confirm=False, part=None):
        event, session = self._guard(slug)
        scanner, station = session.scanner_id, session.station_id
        if not station or station not in self._stations(scanner):
            raise self._Refused('station', _("Pick your station first."))
        if voucher_type not in (None, 'meal', 'drinks'):   # 'choose' answer on a roaming station
            voucher_type = None
        if station.station_type == 'gate':
            voucher_type = 'checkin'
        if beverage not in ('juice_soda', 'beer', 'wine'):   # 'registered' is for the back office only
            beverage = None
        try:
            quantity = int(quantity) if quantity not in (None, '', False) else None
        except (TypeError, ValueError):
            quantity = None
        run, notice = session._ilri_sync_test_run(station)
        result = self._scan_env(session).with_context(ilri_test_run_id=run.id).redeem(
            (code or '')[:256], voucher_type, station.id, event_id=event.id, check_in=bool(check_in),
            device_time=device_time, source=source if source in ('camera', 'phone_link', 'keyboard', 'manual') else 'manual',
            beverage=beverage, quantity=quantity, serve_more=bool(serve_more), confirm=bool(confirm),
            part=part if part in ('plate', 'dessert') else None)
        scanner.write({'last_used_datetime': fields.Datetime.now(), 'last_station_id': station.id})
        # actions that need the back office are not offered on the public page
        result['actions'] = [a for a in result.get('actions') or [] if a in ('undo', 'check_in_and_serve', 'meal',
                                                                           'drinks', 'retry', 'serve',
                                                                           'scan_again', 'enter_code', 'serve_more',
                                                                           'confirm_redeem', 'serve_part')]
        if result.get('status') == 'choose':
            result['actions'] = ['meal', 'drinks']
        if notice:
            result['test_notice'] = notice
        return result

    @http.route('/voucher/scan/<string:slug>/peek', type='json', auth='public', methods=['POST'])
    def scanner_peek(self, slug, token=None):
        return self._answer(self._do_peek, slug, token=token)

    def _do_peek(self, slug, token=None):
        """What the QR shows before 'Confirm before redeeming' is tapped. Reads only."""
        from odoo.addons.ilri_event_voucher.controllers.qr_link import IlriQrLink
        event, _session = self._guard(slug)
        record = request.env['ilri.voucher.token']._ilri_find(str(token or '')[:16])
        if record and record.event_id != event:
            record = record.browse()
        values = IlriQrLink()._status(record or None)
        result = {key: values[key] for key in ('name', 'kind', 'status', 'valid', 'token')}
        result['short_code'] = record.short_code if record else ''
        return result

    @http.route('/voucher/scan/<string:slug>/undo', type='json', auth='public', methods=['POST'])
    def scanner_undo(self, slug, redemption_id=None):
        return self._answer(self._do_undo, slug, redemption_id=redemption_id)

    def _do_undo(self, slug, redemption_id=None):
        _event, session = self._guard(slug)
        return self._scan_env(session).undo(int(redemption_id or 0))

    @http.route('/voucher/scan/<string:slug>/lock', type='json', auth='public', methods=['POST'])
    def scanner_lock(self, slug, reason='lock'):
        event = self._event(slug)
        session = event and self._session(event, touch=False)
        if session:
            session.write({'ended_at': fields.Datetime.now(), 'end_reason': 'idle' if reason == 'idle' else 'lock'})
        # the cookie stays: it tells the next sign-in which scanner was here (for the per-scanner lock)
        return {'signed_in': False}

    @http.route('/voucher/scan/<string:slug>/forget', type='json', auth='public', methods=['POST'])
    def scanner_forget(self, slug):
        """Sign out of this device: the session ends and the phone is no longer a staff device, so a
        ticket QR opened on it shows the attendee's page again."""
        event = self._event(slug)
        if event:
            session = self._session(event, touch=False)
            if session:
                session.write({'ended_at': fields.Datetime.now(), 'end_reason': 'sign_out'})
            token = request.httprequest.cookies.get(DEVICE_COOKIE)
            if token:
                Device = request.env['ilri.scanner.device'].sudo()
                Device._ilri_revoke(Device.search([('token_hash', '=', self._hash(token))]), 'sign_out')
        for name in (SESSION_COOKIE, DEVICE_COOKIE):
            self._set_cookie(name, '', 0)
        return {'signed_in': False, 'signed_out': True}
