"""PIN sign-in for scanning staff (no Odoo login), like employee PINs in POS and the Attendance kiosk.

Only a hash of each PIN is stored (passlib pbkdf2, as for passwords). A PIN identifies its scanner
among the event's active scanners, so PINs are unique per event: uniqueness is checked by verifying
the candidate against every stored hash. A 4-digit PIN has 10,000 values, so the real protection is
the rate limiting (5 wrong tries, then 5 minutes locked) and the short server-side sessions.
"""
import hashlib
import re
import secrets
from datetime import timedelta

from passlib.context import CryptContext

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

PIN_RE = re.compile(r'^\d{4}$')
# cheaper than login passwords on purpose: a sign-in checks the PIN against every scanner of the event
PIN_CONTEXT = CryptContext(['pbkdf2_sha512'], pbkdf2_sha512__default_rounds=20000)
SESSION_MAX = timedelta(hours=12)


def pin_is_weak(pin):
    """0000, 1111, 1234, 4321, 2468-style steps, 1212-style pairs, 1990-2029 years..."""
    if not PIN_RE.match(pin or ''):
        return True
    digits = [int(c) for c in pin]
    steps = {digits[i + 1] - digits[i] for i in range(3)}
    if len(steps) == 1 and steps.pop() in (-2, -1, 0, 1, 2):
        return True                                  # repeats and runs: 0000, 1234, 9876, 2468
    if pin[:2] == pin[2:] or (pin[0] == pin[3] and pin[1] == pin[2]):
        return True                                  # 1212, 1221
    if 1950 <= int(pin) <= 2039:
        return True                                  # years
    return False


def token_hash(token):
    return hashlib.sha256((token or '').encode()).hexdigest()


class IlriVoucherScanner(models.Model):
    _name = 'ilri.voucher.scanner'
    _description = 'Scanning Staff (PIN sign-in)'
    _order = 'name, id'

    name = fields.Char('Name', required=True)
    event_id = fields.Many2one('event.event', 'Event', required=True, ondelete='cascade', index=True)
    station_ids = fields.Many2many('ilri.voucher.station', 'ilri_voucher_scanner_station_rel', 'scanner_id',
                                   'station_id', 'Stations')
    user_id = fields.Many2one('res.users', 'Odoo User', help="Optional: the Odoo user this person also has.")
    active = fields.Boolean(default=True)
    pin_hash = fields.Char('PIN Hash', copy=False, groups='base.group_system', prefetch=False)
    has_pin = fields.Boolean('PIN Set', copy=False, readonly=True)
    pin_set_date = fields.Datetime('PIN Set On', copy=False, readonly=True)
    pin_expires_at = fields.Datetime('PIN Expires', copy=False,
                                     help="Default: the day after the event ends.")
    failed_attempts = fields.Integer(copy=False, readonly=True)
    locked_until = fields.Datetime(copy=False, readonly=True)
    last_used_datetime = fields.Datetime('Last Used', copy=False, readonly=True)
    last_station_id = fields.Many2one('ilri.voucher.station', 'Last Station', copy=False, readonly=True)
    session_ids = fields.One2many('ilri.voucher.scanner.session', 'scanner_id', 'Sessions')
    status = fields.Selection([
        ('active', 'Active'),
        ('locked', 'Locked'),
        ('no_pin', 'PIN not set'),
        ('disabled', 'Disabled'),
        ('expired', 'Expired'),
    ], compute='_compute_status')

    @api.depends('active', 'has_pin', 'locked_until', 'pin_expires_at')
    @api.depends_context('uid')
    def _compute_status(self):
        now = fields.Datetime.now()
        for scanner in self:
            if not scanner.active:
                scanner.status = 'disabled'
            elif scanner.pin_expires_at and scanner.pin_expires_at < now:
                scanner.status = 'expired'
            elif not scanner.has_pin:
                scanner.status = 'no_pin'
            elif scanner.locked_until and scanner.locked_until > now:
                scanner.status = 'locked'
            else:
                scanner.status = 'active'

    # ------------------------------------------------------------ management (event managers)

    def _check_manager(self):
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can manage scanners and PINs."))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_manager()
        for vals in vals_list:
            if not vals.get('pin_expires_at') and vals.get('event_id'):
                vals['pin_expires_at'] = self.env['event.event'].browse(vals['event_id'])._ilri_pin_expiry()
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            self._check_manager()
        if vals.get('active') is False:
            self.sudo()._end_sessions('disabled')
            self.env['ilri.scanner.device'].sudo()._ilri_revoke(self.env['ilri.scanner.device'].sudo().search(
                [('scanner_id', 'in', self.ids), ('revoked_at', '=', False)]), 'disabled')
            for scanner in self:
                scanner._audit('disabled')
        elif vals.get('active') is True:
            for scanner in self:
                scanner._audit('enabled')
        return super().write(vals)

    def ilri_set_pin(self, pin=None):
        """Set (or reset) the PIN: the given one, else a random valid one. Returns it, once."""
        self.ensure_one()
        self._check_manager()
        if pin:
            pin = pin.strip()
            if not PIN_RE.match(pin):
                raise ValidationError(_("A PIN is 4 digits."))
            if pin_is_weak(pin):
                raise ValidationError(_("%s is too easy to guess. Avoid repeats, runs like 1234 and years.", pin))
            if self._pin_taken(pin):
                raise ValidationError(_("Another scanner of this event already uses this PIN. Choose another."))
        else:
            for _attempt in range(200):
                candidate = '%04d' % secrets.randbelow(10000)
                if not pin_is_weak(candidate) and not self._pin_taken(candidate):
                    pin = candidate
                    break
            else:
                raise UserError(_("Could not find a free PIN. Disable unused scanners first."))
        self.sudo().write({
            'pin_hash': PIN_CONTEXT.hash(pin),
            'has_pin': True,
            'pin_set_date': fields.Datetime.now(),
            'failed_attempts': 0,
            'locked_until': False,
            'pin_expires_at': self._ilri_fresh_expiry(),
        })
        self.sudo()._end_sessions('pin_reset')
        self._audit('pin_reset')
        return {'pin': pin, 'name': self.name}

    def _ilri_fresh_expiry(self):
        """The expiry after a PIN reset or a reactivation: the event's (the day after it ends) and never in
        the past; an event that has already ended gets 24 hours from now (its scanning window still applies)."""
        self.ensure_one()
        now = fields.Datetime.now()
        current = self.pin_expires_at if self.pin_expires_at and self.pin_expires_at > now else False
        default = self.event_id._ilri_pin_expiry()
        fresh = default if default and default > now else now + timedelta(hours=24)
        return max(current, fresh) if current else fresh

    def ilri_reactivate(self):
        """An expired (or disabled) scanner works again with its PIN, until the fresh expiry."""
        self._check_manager()
        for scanner in self:
            scanner.sudo().write({'active': True, 'pin_expires_at': scanner._ilri_fresh_expiry()})
            scanner._audit('enabled')
        return True

    def _pin_taken(self, pin):
        others = self.sudo().search([('event_id', '=', self.event_id.id), ('active', '=', True),
                                     ('has_pin', '=', True), ('id', '!=', self.id)])
        return any(PIN_CONTEXT.verify(pin, other.pin_hash) for other in others if other.pin_hash)

    def ilri_unlock(self):
        self._check_manager()
        self.sudo().write({'failed_attempts': 0, 'locked_until': False})
        for scanner in self:
            scanner._audit('unlock')
        return True

    def ilri_end_sessions(self):
        self._check_manager()
        self.sudo()._end_sessions('ended_by_manager')
        return True

    def _end_sessions(self, reason):
        self.session_ids.filtered(lambda s: not s.ended_at).write(
            {'ended_at': fields.Datetime.now(), 'end_reason': reason})

    def _audit(self, kind, note=None, ip=None, user_agent=None, event=None):
        return self.env['ilri.voucher.scanner.audit'].sudo().create({
            'event_id': (self.event_id or event).id,
            'scanner_id': self.id or False,
            'kind': kind,
            'note': note or False,
            'ip': ip or False,
            'user_agent': (user_agent or '')[:256] or False,
            'user_id': self.env.uid if not self.env.user._is_public() else False,
        })

    # ------------------------------------------------------------ sign-in (public routes, run as sudo)

    @api.model
    def _ilri_sign_in(self, event, pin, ip, user_agent, browser_key):
        """Match a PIN to one of the event's scanners. Every active scanner's hash is checked, match or
        not, so the time taken does not tell anything. Returns (scanner, error, tries_left)."""
        now = fields.Datetime.now()
        Audit = self.env['ilri.voucher.scanner.audit'].sudo()
        limit, lock = event.ilri_pin_max_tries or 5, timedelta(minutes=event.ilri_pin_lock_minutes or 5)
        recent = Audit.search_count([
            ('event_id', '=', event.id), ('kind', '=', 'pin_fail'), ('create_date', '>=', now - lock),
            '|', ('ip', '=', ip), ('browser_key', '=', browser_key),
        ])
        if recent >= limit:
            Audit.create({'event_id': event.id, 'kind': 'pin_fail', 'ip': ip, 'browser_key': browser_key,
                          'user_agent': (user_agent or '')[:256], 'note': 'refused: too many tries'})
            return self.browse(), 'locked', 0
        scanners = self.sudo().search([('event_id', '=', event.id), ('active', '=', True), ('has_pin', '=', True)])
        match = self.browse()
        for scanner in scanners:
            ok = PIN_CONTEXT.verify(pin or '', scanner.pin_hash) if scanner.pin_hash and PIN_RE.match(pin or '') \
                else False
            if ok and not match:
                match = scanner
        if not match:
            Audit.create({'event_id': event.id, 'kind': 'pin_fail', 'ip': ip, 'browser_key': browser_key,
                          'user_agent': (user_agent or '')[:256]})
            left = max(0, limit - recent - 1)
            if not left:
                Audit.create({'event_id': event.id, 'kind': 'lock', 'ip': ip, 'browser_key': browser_key,
                              'note': 'too many wrong PINs from this browser'})
            return self.browse(), 'wrong', left
        if match.locked_until and match.locked_until > now:
            match._audit('pin_fail', note='scanner locked', ip=ip, user_agent=user_agent)
            return self.browse(), 'locked', 0
        if match.pin_expires_at and match.pin_expires_at < now:
            match._audit('pin_fail', note='PIN expired', ip=ip, user_agent=user_agent)
            return self.browse(), 'expired', 0
        match.sudo().write({'failed_attempts': 0})
        match._audit('pin_ok', ip=ip, user_agent=user_agent)
        return match, None, limit

    def _ilri_register_wrong_pin(self):
        """A wrong PIN typed on a browser where this scanner was signed in (re-entry after a lock):
        it counts against this scanner too."""
        self.ensure_one()
        event = self.event_id
        attempts = self.failed_attempts + 1
        vals = {'failed_attempts': attempts}
        if attempts >= (event.ilri_pin_max_tries or 5):
            vals.update(failed_attempts=0,
                        locked_until=fields.Datetime.now() + timedelta(minutes=event.ilri_pin_lock_minutes or 5))
            self._audit('lock', note='too many wrong PINs')
        self.sudo().write(vals)


class IlriVoucherScannerSession(models.Model):
    _name = 'ilri.voucher.scanner.session'
    _description = 'Scanner Session'
    _order = 'started_at desc, id desc'

    scanner_id = fields.Many2one('ilri.voucher.scanner', required=True, ondelete='cascade', index=True)
    event_id = fields.Many2one(related='scanner_id.event_id', store=True)
    station_id = fields.Many2one('ilri.voucher.station', 'Station')
    token_hash = fields.Char(required=True, index=True, groups='base.group_system')
    ip = fields.Char('IP Address')
    user_agent = fields.Char('User Agent')
    device = fields.Char('Device', compute='_compute_device')
    started_at = fields.Datetime(default=fields.Datetime.now, required=True)
    last_seen = fields.Datetime(default=fields.Datetime.now)
    ended_at = fields.Datetime()
    end_reason = fields.Selection([
        ('lock', 'Locked'), ('idle', 'Idle'), ('expired', '12 hours'), ('disabled', 'Scanner disabled'),
        ('pin_reset', 'PIN reset'), ('ended_by_manager', 'Ended by a manager'),
        ('sign_out', 'Signed out of this device'),
    ])
    active_session = fields.Boolean('Active', compute='_compute_device')

    @api.depends('user_agent', 'ended_at', 'last_seen')
    def _compute_device(self):
        now = fields.Datetime.now()
        for session in self:
            ua = session.user_agent or ''
            kind = 'iPad' if 'iPad' in ua else 'iPhone' if 'iPhone' in ua else 'Android' if 'Android' in ua \
                else 'Mac' if 'Macintosh' in ua else 'Windows' if 'Windows' in ua else 'Linux' if 'Linux' in ua \
                else 'Browser'
            browser = 'Firefox' if 'Firefox' in ua else 'Edge' if 'Edg/' in ua else 'Chrome' if 'Chrome' in ua \
                else 'Safari' if 'Safari' in ua else ''
            session.device = ' · '.join(p for p in (kind, browser) if p)
            idle = timedelta(minutes=session.event_id.ilri_idle_lock_minutes or 2)
            session.active_session = not session.ended_at and session.last_seen and now - session.last_seen <= idle \
                and now - session.started_at <= SESSION_MAX

    @api.model
    def _ilri_open(self, scanner, station, ip, user_agent):
        token = secrets.token_urlsafe(32)
        self.sudo().create({'scanner_id': scanner.id, 'station_id': station.id or False, 'token_hash': token_hash(token),
                            'ip': ip, 'user_agent': (user_agent or '')[:256]})
        return token

    @api.model
    def _ilri_current(self, token, touch=True):
        """The live session of a cookie token, or an empty recordset (ended on idle / 12 hours / disabled)."""
        if not token:
            return self.browse()
        session = self.sudo().search([('token_hash', '=', token_hash(token)), ('ended_at', '=', False)], limit=1)
        if not session:
            return session
        now = fields.Datetime.now()
        scanner = session.scanner_id
        idle = timedelta(minutes=scanner.event_id.ilri_idle_lock_minutes or 2)
        reason = 'disabled' if not scanner.active else 'expired' if now - session.started_at > SESSION_MAX \
            else 'idle' if session.last_seen and now - session.last_seen > idle \
            else 'expired' if scanner.pin_expires_at and scanner.pin_expires_at < now else None
        if reason:
            session.write({'ended_at': now, 'end_reason': reason})
            return self.browse()
        if touch:
            session.write({'last_seen': now})
        return session


class IlriScannerDevice(models.Model):
    """A phone or tablet where a scanner signed in with a PIN (the 'ilri_scanner_device' cookie).

    The marker only decides what /v/<token> shows on that phone when no scanner session is active: the PIN
    keypad (staff device) instead of the attendee's ticket page. It carries no PIN and no identity, grants
    nothing by itself, and stops counting on 'Sign out of this device', when its scanner is disabled, and
    when the event is over.
    """
    _name = 'ilri.scanner.device'
    _description = 'Scanner Device'
    _order = 'id desc'

    event_id = fields.Many2one('event.event', required=True, index=True, ondelete='cascade')
    scanner_id = fields.Many2one('ilri.voucher.scanner', 'Last Scanner', ondelete='set null', index=True)
    token_hash = fields.Char(required=True, index=True, groups='base.group_system')
    expires_at = fields.Datetime(required=True)
    revoked_at = fields.Datetime()
    revoke_reason = fields.Selection([('sign_out', 'Signed out of this device'), ('disabled', 'Scanner disabled')])

    @api.model
    def _ilri_until(self, event):
        """The marker counts until the event is over (scanning closed); the cookie lives one day longer."""
        _opens, closes = event._ilri_scanning_window()
        ends = max(d for d in (event.date_end, closes) if d) if (event.date_end or closes) else \
            fields.Datetime.now() + timedelta(days=1)
        return ends

    @api.model
    def _ilri_find(self, token, event):
        """The valid marker of a cookie value for this event, or an empty recordset."""
        if not token or not event or len(token) > 100:
            return self.browse()
        device = self.sudo().search([('token_hash', '=', token_hash(token)), ('event_id', '=', event.id),
                                     ('revoked_at', '=', False)], limit=1)
        now = fields.Datetime.now()
        if not device or now >= self._ilri_until(event) or device.expires_at <= now or \
                (device.scanner_id and not device.scanner_id.active):
            return self.browse()
        return device

    @api.model
    def _ilri_issue(self, event, scanner, token=None):
        """After a correct PIN: keep this phone's marker (same event) or make a new one. Returns
        (cookie value, cookie expiry)."""
        expires = self._ilri_until(event) + timedelta(days=1)
        device = self._ilri_find(token, event)
        if device:
            device.write({'scanner_id': scanner.id, 'expires_at': expires})
            return token, expires
        token = secrets.token_urlsafe(24)
        self.sudo().create({'event_id': event.id, 'scanner_id': scanner.id, 'token_hash': token_hash(token),
                            'expires_at': expires})
        return token, expires

    @api.model
    def _ilri_revoke(self, devices, reason):
        devices.sudo().filtered(lambda d: not d.revoked_at).write(
            {'revoked_at': fields.Datetime.now(), 'revoke_reason': reason})

    @api.autovacuum
    def _gc_expired_devices(self):
        self.sudo().search([('expires_at', '<', fields.Datetime.now() - timedelta(days=30))]).unlink()


class IlriVoucherScannerAudit(models.Model):
    _name = 'ilri.voucher.scanner.audit'
    _description = 'Scanner Sign-in Audit'
    _order = 'create_date desc, id desc'

    event_id = fields.Many2one('event.event', index=True, ondelete='cascade')
    scanner_id = fields.Many2one('ilri.voucher.scanner', index=True, ondelete='set null')
    kind = fields.Selection([
        ('pin_ok', 'PIN accepted'), ('pin_fail', 'Wrong PIN'), ('lock', 'Locked'), ('unlock', 'Unlocked'),
        ('pin_reset', 'PIN set / reset'), ('session_end', 'Session ended'),
        ('disabled', 'Scanner disabled'), ('enabled', 'Scanner enabled'),
    ], required=True, index=True)
    ip = fields.Char('IP Address', index=True)
    browser_key = fields.Char('Browser', index=True)
    user_agent = fields.Char('User Agent')
    user_id = fields.Many2one('res.users', 'By')
    note = fields.Char()
