import re
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import format_datetime

from .voucher_token import TOKEN_KINDS, parse_token

# Codes printed on the tickets:
#   <barcode>          admission ticket (check-in)
#   <barcode>-MEAL     meal voucher (scanned up to the meal allowance)
#   <barcode>-DRINKS   drinks voucher (scanned once per drink, up to the drinks allowance)
#   <barcode>-D<n>     drink voucher number n (one voucher per drink; each works once)
#   <barcode>-ALL      combined meal-and-drinks voucher: the voucher type or the station says which
DRINK_SUFFIX = re.compile(r'^D(\d+)$')
VOUCHER_TYPES = [('meal', 'Meal'), ('drinks', 'Drink'), ('checkin', 'Check-in')]
# 'dessert' is not a voucher of its own: it is the dessert part of the meal voucher (kind meal, part dessert).
# Inside redeem() it travels as the item 'dessert' and is stored as kind 'meal', part 'dessert'.
VOUCHER_LABELS = dict(VOUCHER_TYPES, dessert='Dessert')
PARTS = [('plate', 'Plate'), ('dessert', 'Dessert'), ('plate_and_dessert', 'Plate + dessert')]
PART_LABELS = dict(PARTS)
PLURALS = {'meal': 'meals', 'dessert': 'desserts', 'drinks': 'drinks'}
# counted like meals: one scan, one item (drinks can serve several in one scan)
SINGLE_ITEMS = ('meal', 'dessert')

# The scan result catalogue: status -> (severity, label). Every scan row stores its status.
STATUSES = [
    ('checked_in', 'Checked in'),
    ('meal_redeemed', 'Meal redeemed'),
    ('dessert_redeemed', 'Dessert served'),
    ('drink_redeemed', 'Drink served'),
    ('drink_final', 'Last drink served'),
    ('already_redeemed', 'Already redeemed'),
    ('allowance_exhausted', 'Allowance used up'),
    ('already_checked_in', 'Already checked in'),
    ('invalid_code', 'Code not recognised'),
    ('wrong_event', 'Ticket for another event'),
    ('cancelled', 'Ticket cancelled'),
    ('not_eligible', 'Not in allowance'),
    ('not_checked_in', 'Not checked in yet'),
    ('checkin_required', 'Check in at the gate first'),
    ('wrong_station', 'Wrong station'),
    ('duplicate_scan', 'Just scanned'),
    ('outside_hours', 'Service not open'),
    ('dessert_not_open', 'Dessert not open yet'),
    ('undone', 'Undone'),
]
STATUS_LABELS = dict(STATUSES)
SUCCESS = {'checked_in', 'meal_redeemed', 'dessert_redeemed', 'drink_redeemed', 'drink_final'}
REJECTED = {'already_redeemed', 'allowance_exhausted', 'already_checked_in', 'invalid_code', 'wrong_event',
            'cancelled', 'not_eligible', 'checkin_required'}
ATTENTION = {'not_checked_in', 'wrong_station', 'duplicate_scan', 'outside_hours', 'dessert_not_open'}
QUESTIONS = {'choose_drink', 'choose_quantity', 'confirm_last', 'choose_part'}   # asked before serving; nothing is recorded
# kept for reports and filters made before the status catalogue
REJECT_REASONS = [
    ('already_redeemed', 'Already redeemed'),
    ('invalid_code', 'Invalid code'),
    ('wrong_event', 'Wrong event'),
    ('allowance_exhausted', 'Allowance used up'),
    ('not_checked_in', 'Not checked in'),
    ('checkin_required', 'Check-in at the gate required'),
    ('cancelled', 'Registration cancelled or unconfirmed'),
    ('wrong_station', 'Wrong voucher for this station'),
    ('not_eligible', 'Not in allowance'),
    ('duplicate_scan', 'Scanned twice within seconds'),
    ('outside_hours', 'Outside service hours'),
]
STATUS_REASON = {'already_checked_in': 'already_redeemed', 'dessert_not_open': 'outside_hours'}
SCAN_SOURCES = [
    ('camera', 'In-app camera'),
    ('phone_link', 'Phone camera (link)'),
    ('keyboard', 'Keyboard scanner'),
    ('manual', 'Typed code'),
    ('backoffice', 'Back office'),
]
STATION_VOUCHER = {'bar': 'drinks', 'food': 'meal', 'gate': 'checkin'}   # roaming: any
STATION_WORDS = {'meal': 'food counter', 'dessert': 'dessert table', 'drinks': 'bar', 'checkin': 'gate'}
SCAN_CONTEXT = 'ilri_voucher_scan'
DUPLICATE_WINDOW = 5      # seconds: the same code at the same station is a double read, not a second drink
UNDO_WINDOW = 10          # seconds the scanning staff member has to undo a redemption


def drink_nouns(key, label=''):
    """('beer', 'beers'), ('juice / soda', 'juices / sodas'), ('drink', 'drinks') when no type is known."""
    one = (label or '').strip().lower()
    if not one:
        return _("drink"), _("drinks")
    many = {'juice_soda': _("juices / sodas")}.get(key) or (one if one.endswith('s') else one + 's')
    return one, many


def short_name(name):
    """'Tony Mwangi' -> 'Tony M.'"""
    parts = (name or '').split()
    return '%s %s.' % (parts[0], parts[-1][0]) if len(parts) > 1 else (name or '')


def severity_of(status):
    if status in SUCCESS:
        return 'success'
    if status in ATTENTION:
        return 'attention'
    return 'rejected'


class IlriVoucherRedemption(models.Model):
    """One row per scan attempt: valid, rejected or needing attention. Rows are only created by
    redeem() (and the check-in desk), and only a system administrator can change or delete them;
    an undo marks the redemption 'reversed' and adds an 'undo' row. The redemption figures on
    event.registration count the valid rows."""
    _name = 'ilri.voucher.redemption'
    _description = 'Voucher Scan'
    _order = 'redeemed_at desc, id desc'
    _rec_name = 'registration_id'

    registration_id = fields.Many2one('event.registration', 'Attendee', index=True, ondelete='set null',
                                      readonly=True)
    event_id = fields.Many2one('event.event', 'Event', index=True, readonly=True, ondelete='cascade')
    department = fields.Char(related='registration_id.department')
    kind = fields.Selection(VOUCHER_TYPES, 'Voucher Type', readonly=True)
    part = fields.Selection(PARTS, 'Part', readonly=True, index='btree_not_null',
                            help="Meal scans: the plate, the dessert, or both in one scan (dessert with the plate).")
    sequence = fields.Integer('No.', readonly=True, help="1 for the first drink, 2 for the second, ...")
    quantity = fields.Integer('Quantity', default=1, readonly=True,
                              help="Drinks served in this one scan. Undo reverses all of them.")
    drink_from = fields.Integer('From Drink', readonly=True, help="Number of the first drink in this scan.")
    drink_to = fields.Integer('To Drink', readonly=True, help="Number of the last drink in this scan.")
    voucher_code = fields.Char('Voucher Code', readonly=True, help="MEAL, DRINKS, D1, D2..., ALL, or empty for the admission ticket.")
    scanned_code = fields.Char('Scanned Code', readonly=True)
    redeemed_at = fields.Datetime('Scanned At', required=True, default=fields.Datetime.now, readonly=True, index=True)
    device_time = fields.Char('Device Time', readonly=True, help="The scanning device's clock when the code was read.")
    user_id = fields.Many2one('res.users', 'Scanned By', default=lambda self: self.env.user, readonly=True, index=True)
    station_id = fields.Many2one('ilri.voucher.station', 'Station', readonly=True, index='btree_not_null')
    state = fields.Selection([
        ('valid', 'Valid'),
        ('rejected', 'Rejected'),
        ('attention', 'Needs attention'),
        ('reversed', 'Undone'),
        ('undo', 'Undo'),
    ], 'Result', required=True, default='valid', readonly=True, index=True)
    status = fields.Selection(STATUSES, 'Status', readonly=True, index=True)
    severity = fields.Selection([('success', 'Success'), ('rejected', 'Rejected'), ('attention', 'Attention')],
                                'Severity', compute='_compute_severity', store=True)
    reject_reason = fields.Selection(REJECT_REASONS, 'Reason', readonly=True)
    message = fields.Char('Message', readonly=True)
    scanner_id = fields.Many2one('ilri.voucher.scanner', 'Scanned By (staff)', readonly=True, index='btree_not_null',
                                 ondelete='set null', help="The scanning staff member who signed in with a PIN.")
    client_ip = fields.Char('IP Address', readonly=True)
    user_agent = fields.Char('User Agent', readonly=True)
    staff_name = fields.Char('Staff', compute='_compute_staff_name')
    is_override = fields.Boolean('Override', readonly=True,
                                 help="Redeemed by an event manager despite a warning, or by hand.")
    override_reason = fields.Char('Override Reason', readonly=True)
    beverage = fields.Selection(selection=lambda self: self.env['event.registration']._fields['drink_choice'].selection,
                                string='Beverage', readonly=True, help="What was served, for drinks.")
    is_comp = fields.Boolean(related='registration_id.is_comp', store=True, string='Complimentary')
    scan_source = fields.Selection(SCAN_SOURCES, 'Source', readonly=True, index='btree_not_null',
                                   help="How the code reached the scanner.")
    token_id = fields.Many2one('ilri.voucher.token', 'QR Token', readonly=True, ondelete='set null',
                               index='btree_not_null')
    token_kind = fields.Selection(TOKEN_KINDS + [('legacy', 'Old plain code')], 'Code Type', readonly=True)
    undo_of_id = fields.Many2one('ilri.voucher.redemption', 'Undo Of', readonly=True, index='btree_not_null',
                                 ondelete='set null')

    def _ilri_is(self, item):
        """plate: a meal scan that served the plate (plate, plate + dessert, or a meal before parts existed);
        dessert: one that served the dessert; else the voucher kind."""
        self.ensure_one()
        if item == 'plate':
            return self.kind == 'meal' and self.part != 'dessert'
        if item == 'dessert':
            return self.kind == 'meal' and self.part in ('dessert', 'plate_and_dessert')
        return self.kind == item

    def _ilri_item(self):
        """'dessert' for the dessert part, else the kind."""
        self.ensure_one()
        return 'dessert' if self.kind == 'meal' and self.part == 'dessert' else self.kind

    @api.depends('scanner_id', 'user_id')
    def _compute_staff_name(self):
        for scan in self:
            scan.staff_name = scan.scanner_id.name or scan.user_id.name or ''

    @api.depends('status', 'state')
    def _compute_severity(self):
        for scan in self:
            scan.severity = False if scan.state in ('undo', 'reversed') or not scan.status else severity_of(scan.status)

    # ------------------------------------------------------------
    # Write protection
    # ------------------------------------------------------------

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get(SCAN_CONTEXT) and not self.env.user._is_system():
            raise AccessError(_("Voucher scans are recorded by the scanner; they cannot be created by hand."))
        return super().create(vals_list)

    def write(self, vals):
        undo = self.env.context.get(SCAN_CONTEXT) and set(vals) <= {'state'} and vals.get('state') == 'reversed'
        if not undo and not self.env.user._is_system():
            raise AccessError(_("Voucher scans cannot be changed."))
        return super().write(vals)

    def unlink(self):
        # the Configuration page's "Reset test scans" (event managers, before the event starts) runs as sudo
        reset = self.env.su and self.env.context.get('ilri_reset_test_scans')
        if not reset and not self.env.user._is_system():
            raise AccessError(_("Voucher scans can only be deleted by a system administrator."))
        return super().unlink()

    # ------------------------------------------------------------
    # Scanning
    # ------------------------------------------------------------

    @api.model
    def _ilri_log(self, registration, kind, code, station, reason=None, message=None, event=None,
                  sequence=0, voucher_code=None, status=None, **extra):
        if not status:
            status = reason or {'checkin': 'checked_in', 'meal': 'meal_redeemed',
                                'dessert': 'dessert_redeemed'}.get(kind, 'drink_redeemed')
        if kind == 'dessert':   # the dessert part of the meal voucher
            kind, extra = 'meal', dict(extra, part='dessert')
        elif kind == 'meal' and not extra.get('part'):
            extra = dict(extra, part='plate_and_dessert' if registration.event_id.ilri_dessert_mode == 'with_plate'
                         else 'plate')
        severity = severity_of(status)
        state = {'success': 'valid', 'attention': 'attention'}.get(severity, 'rejected')
        ctx = self.env.context
        log_event = registration.event_id or event or station and station.event_id or self.env['event.event']
        if ctx.get('ilri_scanner_id'):
            extra = dict(extra, scanner_id=ctx['ilri_scanner_id'], client_ip=ctx.get('ilri_client_ip') or False,
                         user_agent=(ctx.get('ilri_user_agent') or '')[:256] or False)
        elif log_event and not self.env.user._is_public() and 'scanner_id' not in extra:
            # a back-office user who also has a PIN scanner for this event: one person, one row in reports
            own = self.env['ilri.voucher.scanner'].sudo().search(
                [('event_id', '=', log_event.id), ('user_id', '=', self.env.uid)], limit=1)
            if own:
                extra = dict(extra, scanner_id=own.id)
        return self.sudo().with_context(**{SCAN_CONTEXT: True}).create(dict({
            'registration_id': registration.id or False,
            'event_id': log_event.id or False,
            'kind': kind or False,
            'scanned_code': (code or '')[:128],
            'voucher_code': voucher_code or False,
            'station_id': station.id if station else False,
            'user_id': False if self.env.user._is_public() else self.env.uid,
            'state': state,
            'status': status,
            'reject_reason': False if state == 'valid' else STATUS_REASON.get(status, status)
            if STATUS_REASON.get(status, status) in dict(REJECT_REASONS) else False,
            'message': message or False,
            'sequence': sequence,
        }, **extra))

    def _ilri_when(self, dt, event=None):
        """'21:14' today (in the event's time zone, else Nairobi), else '21:14, Thu 3 Dec'."""
        if not dt:
            return ''
        tz = (event or self.env['event.event'])._ilri_tz()
        now = fields.Datetime.now()
        same_day = format_datetime(self.env, dt, tz=tz, dt_format='yMd') == \
            format_datetime(self.env, now, tz=tz, dt_format='yMd')
        return format_datetime(self.env, dt, tz=tz, dt_format='HH:mm' if same_day else 'HH:mm, EEE d MMM')

    def _ilri_scan_line(self, event=None):
        self.ensure_one()
        return {
            'id': self.id,
            'type': self.kind or '',
            'type_label': self._ilri_voucher_label(),
            'quantity': self.quantity or 1,
            'datetime': self._ilri_when(self.redeemed_at, event or self.event_id),
            'station': self.station_id.name or '',
            'scanned_by': self.staff_name,
            'state': self.state,
            'status': self.status or '',
            'status_label': STATUS_LABELS.get(self.status, ''),
            'minutes_ago': int((fields.Datetime.now() - self.redeemed_at).total_seconds() // 60),
            'is_override': self.is_override,
        }

    def _ilri_voucher_label(self):
        """'Meal', 'Drink 1', 'Drinks 2–4'."""
        self.ensure_one()
        if self.kind == 'drinks' and (self.quantity or 1) > 1:
            first = self.drink_from or self.sequence or 1
            return _("Drinks %(a)s–%(b)s", a=first, b=first + self.quantity - 1)
        if self.kind == 'meal' and self.part and self.event_id.ilri_dessert_mode != 'none':
            return {'plate': _("Plate"), 'dessert': _("Dessert"), 'plate_and_dessert': _("Meal + dessert")}[self.part]
        return VOUCHER_LABELS.get(self.kind, _('Scan')) + (
            ' %s' % self.sequence if self.kind == 'drinks' and self.sequence else '')

    def _ilri_ago(self, scan):
        minutes = int((fields.Datetime.now() - scan.redeemed_at).total_seconds() // 60)
        if minutes < 1:
            return _("just now")
        if minutes < 60:
            return _("1 minute ago") if minutes == 1 else _("%s minutes ago", minutes)
        return ''

    @api.model
    def redeem(self, code, voucher_type=None, station_id=None, event_id=None, check_in=False,
               override_reason=None, device_time=None, source=None, beverage=None, quantity=None,
               serve_more=False, confirm=False, part=None):
        """Scan one code. Every attempt is recorded, whatever the outcome.

        :param code: the raw QR value
        :param voucher_type: 'meal', 'drinks' (or 'drink') or 'checkin'; optional when the code
            or the station says it. A combined (-ALL) voucher needs it, or a bar/food station.
        :param station_id: id of the ilri.voucher.station the scan happens at (optional)
        :param event_id: the event the scanner is working (else the station's, else the current one)
        :param check_in: 'Check in & serve': check the guest in first when the event requires it
        :param override_reason: event managers only: redeem despite a wrong station or service hours
        :param device_time: the scanning device's clock, stored with the scan
        :param beverage: the answer to "WHICH DRINK?" at the first drink (juice_soda, beer, wine), or
            'registered' to use the registered preference without asking (back-office callers)
        :param quantity: drinks to serve in this one scan (1 to the drinks left). Without it, a scanner
            gets the "SERVE HOW MANY?" question when more than one drink is left.
        :param serve_more: "Serve more" after ALREADY SERVED JUST NOW: skip the repeat-scan check and
            ask how many (even when one drink is left)
        :param confirm: the answer to CONFIRM LAST MEAL / DRINK: serve the guest's last item. Without it,
            and when the event's "Confirm the Last Meal or Drink" is on, a scan that would use the last
            item only asks (status confirm_last) and records nothing.
        :param part: the answer to SERVE WHICH? at a counter serving plate and dessert ('plate' or
            'dessert'), when the event scans them separately.
        :param source: how the code arrived: camera, link, keyboard, manual (scanners) or backoffice.
            Old plain codes are refused from scanners after the event's cut-off date.
        :return: dict with status, severity, title, message, attendee, allowance, history,
            last_redemption, actions and redemption_id (plus the older keys state, reason, used...)
        """
        pin_scanner = self.env.su and self.env.context.get('ilri_scanner_id')
        if not pin_scanner and not self.env.user.has_group('event.group_event_registration_desk'):
            raise AccessError(_("Only registration desk staff can scan vouchers."))
        is_manager = not pin_scanner and self.env.user.has_group('event.group_event_manager')
        if override_reason and not is_manager:
            raise AccessError(_("Only event managers can redeem anyway."))
        code = raw_code = (code or '').strip()
        requested_quantity = quantity
        backoffice_call = beverage == 'registered'
        # a tap already said "serve": check in & serve, redeem anyway, a picked quantity
        part = part if part in ('plate', 'dessert') else None
        deliberate = bool(confirm or check_in or override_reason or backoffice_call or part)
        if voucher_type == 'drink':
            voucher_type = 'drinks'
        if voucher_type == 'dessert':   # the dessert part of the meal voucher
            voucher_type, part = 'meal', 'dessert'
        voucher_type = voucher_type if voucher_type in VOUCHER_LABELS else None
        station = self.env['ilri.voucher.station'].browse(station_id or []).exists()
        Registration = self.env['event.registration']
        Event = self.env['event.event']
        source = source if source in dict(SCAN_SOURCES) else 'backoffice'
        extra = {'device_time': (device_time or '')[:64] or False, 'scan_source': source}
        # A QR link (<base url>/v/<token>) or a bare token: the token says which attendee and voucher.
        token_value = parse_token(code)
        token = self.env['ilri.voucher.token']._ilri_find(token_value) if token_value else \
            self.env['ilri.voucher.token']._ilri_find_short_code(code)   # the 5 digits under the QR
        if token and token.registration_id.is_test and not self.env.context.get('ilri_test_run_id'):
            token = token.browse()   # a test ticket is not a ticket outside its test run
        if token:
            code = token.token   # one value per QR, link or not: the repeat-scan check compares it
            parse_code = token._ilri_legacy_code()
            extra.update(token_id=token.id, token_kind=token.kind)
        else:
            parse_code = code

        ctx = {'status': None, 'registration': Registration, 'kind': None, 'scan': self.browse(),
               'title': '', 'subtitle': '', 'info': '', 'previous': self.browse(), 'event': Event}

        def finish(status, registration, kind, message, title, subtitle='', info='', previous=None,
                   log=True, sequence=0, suffix=None, actions=None, other_event=None, **log_extra):
            scan = self.browse()
            if log:
                scan = self._ilri_log(registration, kind, code, station, message=message, sequence=sequence,
                                      voucher_code=suffix, status=status, event=ctx['event'],
                                      **dict(extra, **log_extra))
            return self._ilri_result(status, registration, kind, message, title, subtitle, info,
                                     previous or self.browse(), scan, actions, station, code,
                                     raw_code=raw_code, event=ctx['event'])

        if token and not token.active:
            return finish('invalid_code', Registration, None,
                          _("This QR code was replaced by a newer one (regenerated %(when)s).",
                            when=self._ilri_when(token.revoked_at, token.event_id) or '-'),
                          _("NOT A VALID VOUCHER"), _("This QR was replaced. Ask the guest for their latest ticket"))

        # 1. Which ticket and which voucher?
        barcode, sep, suffix = parse_code.rpartition('-')
        suffix = suffix.upper()
        drink_match = DRINK_SUFFIX.match(suffix)
        if sep and barcode and (suffix in ('MEAL', 'DRINKS', 'ALL') or drink_match):
            code_kind = {'MEAL': 'meal', 'ALL': None}.get(suffix, 'drinks')
        else:
            barcode, suffix, code_kind = parse_code, '', 'checkin'
        registration = Registration.sudo().search([('barcode', '=', barcode)], limit=1).with_env(self.env) \
            if barcode else Registration
        station_kind = STATION_VOUCHER.get(station.station_type)
        wanted = voucher_type or station_kind
        # "One QR for entry, meal and drinks": the admission QR works everywhere; the station (or the
        # voucher type the scanner chose) says what is redeemed, and a check-in when nothing says it
        one_qr = code_kind == 'checkin' and registration.event_id.ilri_voucher_layout == 'one_qr'
        if one_qr:
            code_kind = None
        kind = code_kind or wanted or ('checkin' if one_qr else None)
        scanner_event = station.event_id or Event.browse(event_id or []).exists()
        ctx['event'] = registration.event_id or scanner_event

        # 2. A double read of the same code at the same station: ignore it, do not count it again.
        window = self._ilri_duplicate_window(ctx['event'])
        recent = self.sudo().search([
            ('scanned_code', '=', code[:128]), ('station_id', '=', station.id or False),
            ('redeemed_at', '>=', fields.Datetime.now() - timedelta(seconds=window)),
            ('state', '=', 'valid'),
        ], limit=1) if code and window and not check_in and not override_reason and not serve_more \
            else self.browse()
        if recent:
            served = recent.kind in SINGLE_ITEMS + ('drinks',)
            more = recent.kind == 'drinks' and registration and \
                registration.drinks_count < registration.drinks_allowance
            result = finish('duplicate_scan', registration, recent.kind or kind,
                            _("This code was scanned a moment ago. Nothing was counted again."),
                            _("ALREADY SERVED JUST NOW") if served else _("ALREADY CHECKED IN JUST NOW"),
                            _("You scanned this a few seconds ago. Nothing new was served.") if served
                            else _("You scanned this a few seconds ago. Nothing new was recorded."),
                            previous=recent, actions=['serve_more'] if more else [])
            result['last_line'] = recent._ilri_last_line(self.env.context.get('ilri_scanner_id'))
            result['info'] = ''
            return result

        if station and not pin_scanner and not station._ilri_allows(self.env.user):
            return finish('wrong_station', registration, kind,
                          _("You are not on the staff list of %(station)s.", station=station.name),
                          _("NOT YOUR STATION"), _("Pick your own station before scanning."))
        if not registration:
            return finish('invalid_code', registration, wanted or (code_kind if suffix else None),
                          _("'%(code)s' is not a ticket or voucher code.", code=code or '-'),
                          _("NOT A VALID VOUCHER"),
                          _("This code isn't a ticket for %s", ctx['event'].name) if ctx['event']
                          else _("This code isn't a ticket for this event"))
        event = registration.event_id
        if not token:
            extra['token_kind'] = 'legacy'
            cutoff = event.ilri_legacy_codes_until
            if cutoff and source != 'backoffice' and fields.Datetime.now() > cutoff:
                return finish('invalid_code', registration, kind, _(
                    "Old-format ticket codes are no longer accepted (since %(when)s).",
                    when=self._ilri_when(cutoff, event)),
                    _("NOT A VALID VOUCHER"), _("Old ticket code. Ask the guest for their latest ticket"))
        if scanner_event and event != scanner_event and not scanner_event.ilri_accept_other_events:
            year = format_datetime(self.env, event.date_begin, tz=event._ilri_tz(), dt_format='y') \
                if event.date_begin else ''
            return finish('wrong_event', registration, kind, _(
                "%(name)s is registered for %(event)s, not %(here)s.",
                name=registration.name, event=event.name, here=scanner_event.name),
                _("NOT A VALID VOUCHER"),
                _("Ticket for %s", ("%s %s" % (event.name, year)).strip()))
        if registration.state in ('cancel', 'draft'):
            who = registration.sudo().ilri_cancelled_by.name
            when = self._ilri_when(registration.ilri_cancelled_at, event) if registration.ilri_cancelled_at else ''
            if registration.state == 'cancel':
                subtitle = _("Cancelled %(when)s by %(who)s", when=when, who=who) if who and when else \
                    _("Cancelled %s", when) if when else _("This registration was cancelled.")
                if registration.comp_batch_id:
                    subtitle += ' · ' + _("comp batch %s", registration.comp_batch_id.name)
            else:
                subtitle = _("This registration is not confirmed.")
            return finish('cancelled', registration, kind, _(
                "The registration of %(name)s is %(state)s.", name=registration.name,
                state=_('cancelled') if registration.state == 'cancel' else _('not confirmed')),
                _("TICKET CANCELLED") if registration.state == 'cancel' else _("TICKET NOT CONFIRMED"), subtitle)
        if not kind:
            return finish('choose', registration, None, _(
                "%(name)s has a combined meal and drinks voucher: choose what to redeem.",
                name=registration.name), _("MEAL OR DRINK?"), _("Choose what to serve."), log=False,
                actions=['meal', 'drinks'])
        if wanted and code_kind and wanted != code_kind and not override_reason:
            if code_kind == 'checkin':
                return finish('wrong_station', registration, code_kind, _(
                    "This is the admission ticket of %(name)s. Scan the %(voucher)s voucher.",
                    name=registration.name, voucher=VOUCHER_LABELS[wanted].upper()),
                    _("ADMISSION TICKET, NOT A VOUCHER"), _("Scan the %s voucher.", VOUCHER_LABELS[wanted].upper()))
            at_station = station_kind and not voucher_type
            where = STATION_WORDS[wanted] if at_station else VOUCHER_LABELS[wanted].lower()
            message = _("This is a %(voucher)s voucher, but this scanner is set to the %(station)s station.",
                        voucher=VOUCHER_LABELS[code_kind].upper(),
                        station={'meal': _('food'), 'dessert': _('dessert'), 'drinks': _('bar'),
                                 'checkin': _('gate')}[wanted]) \
                if at_station else \
                _("This is a %(voucher)s voucher, not %(wanted)s.",
                  voucher=VOUCHER_LABELS[code_kind].upper(), wanted=where)
            return finish('wrong_station', registration, code_kind, message,
                _("%(voucher)s VOUCHER AT %(station)s", voucher=VOUCHER_LABELS[code_kind].upper(),
                  station=where.upper()),
                _("Send the guest to the %s.", STATION_WORDS[code_kind]),
                actions=['override'] if is_manager and code_kind != 'checkin'
                and registration.event_id.ilri_manager_wrong_station else [])
        if override_reason and code_kind and wanted and wanted != code_kind:
            kind = code_kind

        # 3. Lock the attendee so two scanners cannot redeem the same voucher at once; the
        #    loser waits, then sees the first scan.
        self.env.cr.execute('SELECT id FROM event_registration WHERE id = %s FOR UPDATE', [registration.id])
        registration.invalidate_recordset()
        all_scans = registration.sudo().ilri_redemption_ids

        # 4. Service hours (the event's, then the station's service window)
        closed = self._ilri_closed(event, station, kind)
        if closed and not override_reason:
            return finish('outside_hours', registration, kind, closed,
                          _("SERVICE NOT OPEN"), closed, actions=['override'] if is_manager else [])

        if kind == 'checkin':
            if registration.state == 'done':
                earlier = all_scans.filtered(lambda r: r.kind == 'checkin' and r.state == 'valid')[:1]
                result = finish('already_checked_in', registration, kind, _(
                    "%(name)s is already checked in%(time)s.", name=registration.name,
                    time=_(' (at %s)', self._ilri_when(earlier.redeemed_at, event)) if earlier else ''),
                    _("ALREADY CHECKED IN"),
                    _("Arrived at %s.", ' · '.join(p for p in (self._ilri_when(earlier.redeemed_at, event),
                                                                earlier.station_id.name) if p))
                    if earlier else _("Already checked in. Don't admit twice."), info=' ',
                    previous=earlier)
                if registration._ilri_everything_used():
                    result.update(title=_("TICKET FULLY USED"), subtitle=_(
                        "Entry, meal and all drinks have been used. Don't serve anything."))
                result['voucher_history'] = [earlier._ilri_history_line(event)] if earlier else []
                result['info'] = ''
                return result
            registration.sudo().action_set_done()
            return finish('checked_in', registration, kind, registration._ilri_redemption_message(kind),
                          _("WELCOME, %s", (registration.name or '').split()[0].upper() if registration.name else ''),
                          self._ilri_vouchers_left_line(registration),
                          **({'is_override': True, 'override_reason': override_reason} if override_reason else {}))

        allowance = registration[f'{kind}_allowance']
        if not allowance:
            return finish('not_eligible', registration, kind, _(
                "%(name)s has no %(voucher)s in their allowance.", name=registration.name, voucher=PLURALS[kind]),
                _("NO %s IN THIS ALLOWANCE", PLURALS[kind].upper()),
                _("Do not serve. This guest's vouchers do not include %s.", PLURALS[kind]),
                actions=['request_comp'] if is_manager else [])

        if event.ilri_before_checkin == 'refuse' and registration.state != 'done':
            return finish('checkin_required', registration, kind, _(
                "%(name)s has not checked in at the gate yet; meals and drinks are served after check-in.",
                name=registration.name),
                _("CHECK IN AT THE GATE FIRST"), _("Do not serve. Send the guest to the gate to check in."))
        if event.ilri_before_checkin == 'check_in_here' and registration.state != 'done':
            if not check_in:
                return finish('not_checked_in', registration, kind, _(
                    "%(name)s has not checked in at the gate yet.", name=registration.name),
                    _("NOT CHECKED IN YET"), _("Check the guest in and serve in one tap, or cancel."),
                    actions=['check_in_and_serve'])
            registration.sudo().action_set_done()
            self._ilri_log(registration, 'checkin', code, station, status='checked_in',
                           message=_("Checked in at the %s.", STATION_WORDS[kind]), **extra)

        # 4b. The meal voucher: plate, dessert, or both (the event's dessert mode, then the station)
        food_part = False
        if kind == 'meal':
            mode = event.ilri_dessert_mode or 'none'
            if mode == 'with_plate':
                food_part = 'plate_and_dessert'
            elif mode == 'none':
                food_part = 'plate'
            else:
                meal_scans = all_scans.filtered(lambda r: r.kind == 'meal' and r.state == 'valid')
                plates_left = registration.meal_allowance - len(meal_scans.filtered(lambda r: r._ilri_is('plate')))
                desserts_left = registration.dessert_allowance \
                    - len(meal_scans.filtered(lambda r: r._ilri_is('dessert')))
                dessert_closed = self._ilri_dessert_closed(event)
                # No station: the plate (as before dessert existed). A station serving both asks which part.
                serves = part or (station._ilri_serves() if station else 'plate')
                if serves == 'plate_and_dessert':
                    if plates_left > 0 and desserts_left > 0 and not dessert_closed:
                        return self._ilri_part_step(finish, registration, event)
                    # one part left (or dessert not open yet): serve it directly; none left: MEAL FULLY USED
                    serves = 'plate' if plates_left > 0 else 'dessert' if desserts_left > 0 else 'plate'
                food_part = serves
            if food_part == 'dessert':
                kind = 'dessert'
                allowance = registration.dessert_allowance
                closed = self._ilri_dessert_closed(event)
                if closed and not override_reason:
                    return finish('dessert_not_open', registration, kind, closed, _("DESSERT NOT OPEN YET"),
                                  closed, actions=['override'] if is_manager else [])

        item = 'plate' if kind == 'meal' else kind
        scans = all_scans.filtered(lambda r: r._ilri_is(item) and r.state == 'valid')
        used = sum(scan.quantity or 1 for scan in scans) if kind == 'drinks' else len(scans)
        if drink_match:
            number = int(drink_match.group(1))
            if not 1 <= number <= allowance:
                return finish('invalid_code', registration, kind, _(
                    "Drink voucher %(number)s is not valid: %(name)s is allowed %(count)s drink(s).",
                    number=number, name=registration.name, count=allowance),
                    _("NOT A VALID VOUCHER"), _("Drink voucher %(n)s of %(total)s does not exist.",
                                                 n=number, total=allowance))
            earlier = scans.filtered(lambda r: r.voucher_code == suffix)[:1]
            if earlier:
                return finish('already_redeemed', registration, kind, _(
                    "Drink voucher %(number)s for %(name)s was already redeemed at %(time)s.", number=number,
                    name=registration.name, time=self._ilri_when(earlier.redeemed_at, event)),
                    _("DRINK %s ALREADY SERVED", number), _("Do not serve."),
                    info=self._ilri_previous_line(earlier, registration), previous=earlier)
        if used >= allowance:
            last = scans[:1]   # newest first
            return self._ilri_fully_used(finish, registration, kind, allowance, scans, last, event, is_manager)

        left = allowance - used
        # 5. Drinks: the first drink fixes the beverage for all drinks, and one scan can serve several.
        serve = False
        quantity = 1
        if kind == 'drinks':
            options = registration._fields['drink_choice']._description_selection(self.env)
            ask_beverage = not registration.drink_choice_locked and used == 0 and not backoffice_call
            if backoffice_call:
                beverage = registration.drink_preference or False
            if not registration.drink_choice_locked and used == 0 and beverage:
                # the drink being chosen sets the allowance (e.g. 4 beers but 1 wine)
                allowance = registration._ilri_drinks_allowance_for(beverage)
                if not allowance:
                    return finish('not_eligible', registration, kind, _(
                        "%(name)s has no %(drink)s in their allowance.", name=registration.name,
                        drink=dict(options).get(beverage, beverage)),
                        _("NOT IN THIS ALLOWANCE"), _("Do not serve. Choose another drink."))
                left = allowance - used
            per_scan = event.ilri_max_drinks_per_scan if event.ilri_max_drinks_per_scan > 0 else allowance
            most = max(1, min(left, per_scan)) if not drink_match else 1
            ask_quantity = (most > 1 or serve_more) and not requested_quantity and not backoffice_call
            if (ask_beverage and not beverage) or ask_quantity:
                return self._ilri_serve_step(finish, registration, allowance, used, most, options,
                                             ask_beverage and not beverage, beverage)
            quantity = 1 if drink_match else int(requested_quantity or 1)
            if quantity < 1 or quantity > per_scan:
                raise UserError(_("Serve between 1 and %s drinks in one scan.", min(per_scan, allowance)))
            if quantity > left:
                # another station served some meanwhile: confirm the smaller number, never serve part silently
                return self._ilri_serve_step(finish, registration, allowance, used, most, options,
                                             ask_beverage, beverage, only_left=True)
            if used + quantity >= allowance and event.ilri_confirm_last_item and not deliberate \
                    and not requested_quantity:
                label = dict(options).get(registration.drink_choice or registration.drink_preference, '')
                return self._ilri_confirm_last_step(finish, registration, 'drinks', used + 1, allowance, label)
            if ask_beverage:
                if beverage not in dict(options):
                    raise UserError(_("Unknown beverage: %s", beverage))
            if registration.drink_choice_locked:
                serve = registration.drink_choice      # a simultaneous first scan lands here too
            elif used == 0 and beverage:
                staff = self.env['ilri.voucher.scanner'].browse(self.env.context.get('ilri_scanner_id') or []) \
                    .sudo().name or self.env.user.name
                registration.sudo().write({
                    'drink_choice': beverage, 'drink_choice_locked': True,
                    'drink_choice_at': fields.Datetime.now(), 'drink_choice_by': staff,
                    'drink_choice_station_id': station.id or False,
                    'drink_choice_changed': bool(registration.drink_preference)
                    and beverage != registration.drink_preference,
                })
                serve = beverage
            else:   # drinks served before choices were recorded
                serve = registration.drink_choice or registration.drink_preference or False

        # 6. Redeem: one record, whatever the quantity
        override = {'is_override': True, 'override_reason': override_reason} if override_reason else {}
        number = used + 1
        if kind == 'dessert':
            if number >= allowance and event.ilri_confirm_last_item and not deliberate:
                return self._ilri_confirm_last_step(finish, registration, 'dessert', number, allowance)
            title = _("DESSERT SERVED") if allowance == 1 else \
                _("DESSERT %(n)s OF %(total)s SERVED", n=number, total=allowance)
            plate = all_scans.filtered(lambda r: r._ilri_is('plate') and r.state == 'valid')[:1]   # newest first
            subtitle = _("Enjoy! Plate was served at %s", self._ilri_when(plate.redeemed_at, event)) if plate \
                else _("Plate not collected yet")
            return finish('dessert_redeemed', registration, kind,
                          registration._ilri_redemption_message(kind, number), title, subtitle, sequence=number,
                          suffix=suffix, **override)
        if kind == 'meal':
            pref = registration._ilri_meal_label() if registration.meal_preference else ''
            if food_part == 'plate_and_dessert':   # dessert with the plate: one scan serves both
                if number >= allowance and event.ilri_confirm_last_item and not deliberate:
                    return self._ilri_confirm_last_step(finish, registration, 'meal', number, allowance, pref)
                title = _("MEAL SERVED") if allowance == 1 else \
                    _("MEAL %(n)s OF %(total)s SERVED", n=number, total=allowance)
                subtitle = _("Serve %s plate + dessert", pref) if pref else _("Serve plate + dessert")
                return finish('meal_redeemed', registration, kind,
                              registration._ilri_redemption_message(kind, number), title, subtitle,
                              sequence=number, suffix=suffix, part='plate_and_dessert', **override)
            if event.ilri_dessert_mode == 'separate':
                if number >= allowance and event.ilri_confirm_last_item and not deliberate:
                    return self._ilri_confirm_last_step(finish, registration, 'plate', number, allowance, pref)
                title = _("PLATE SERVED") if allowance == 1 else \
                    _("PLATE %(n)s OF %(total)s SERVED", n=number, total=allowance)
                desserts_left = registration.dessert_count < registration.dessert_allowance
                subtitle = (_("Serve %s plate", pref) if pref else _("Serve plate")) \
                    + (' · ' + _("dessert later") if desserts_left else '')
                return finish('meal_redeemed', registration, kind,
                              registration._ilri_redemption_message('plate', number), title, subtitle,
                              sequence=number, suffix=suffix, part='plate', **override)
            if number >= allowance and event.ilri_confirm_last_item and not deliberate:
                return self._ilri_confirm_last_step(finish, registration, 'meal', number, allowance, pref)
            status = 'meal_redeemed'
            title = _("MEAL SERVED") if allowance == 1 else _("MEAL %(n)s OF %(total)s SERVED", n=number, total=allowance)
            subtitle = _("Serve: %s", registration._ilri_meal_label() + ' ' + _('plate')) \
                if registration.meal_preference else _("Serve: preference not specified")
            return finish(status, registration, kind, registration._ilri_redemption_message(kind, number), title,
                          subtitle, sequence=number, suffix=suffix, part='plate', **override)

        last_number = used + quantity
        remaining = allowance - last_number
        label = dict(options).get(serve, '')
        what = ('%s × %s' % (quantity, label) if quantity > 1 else label) if label else \
            (_("%s drinks", quantity) if quantity > 1 else _("drink"))
        if remaining <= 0:
            status = 'drink_final'
            title = (_("LAST DRINKS SERVED") if quantity > 1 else _("LAST DRINK SERVED")) if allowance > 1 \
                else _("DRINK SERVED")
            subtitle = _("Serve: %s · drinks allowance fully used", what)
        else:
            status = 'drink_redeemed'
            title = _("%s DRINKS SERVED", quantity) if quantity > 1 else \
                _("DRINK %(n)s OF %(total)s SERVED", n=number, total=allowance)
            subtitle = _("Serve: %(what)s · %(left)s", what=what,
                         left=_("1 drink left") if remaining == 1 else _("%s drinks left", remaining))
        info = _("Recorded as %(n)s drinks in one scan. Undo reverses all %(n)s.", n=quantity) if quantity > 1 \
            else (_("Serve: %s", label) if label else _("Serve: beverage not chosen"))
        message = _("Drinks %(a)s–%(b)s of %(total)s redeemed for %(name)s.", a=number, b=last_number,
                    total=allowance, name=registration.name) if quantity > 1 \
            else registration._ilri_redemption_message(kind, number)
        result = finish(status, registration, kind, message, title,
                        subtitle, info=info, sequence=number, suffix=suffix, quantity=quantity,
                        drink_from=number, drink_to=last_number, beverage=serve or False, **override)
        result['drink_choice'] = {'key': serve or False, 'label': label,
                                  'locked': bool(registration.drink_choice_locked),
                                  'registered': registration._ilri_drink_label() or _("Not specified"),
                                  'changed': bool(registration.drink_choice_changed)}
        result['quantity'] = quantity
        return result

    def _ilri_confirm_last_step(self, finish, registration, kind, number, allowance, label=''):
        """CONFIRM LAST MEAL / DRINK: the scan would use the guest's last item. Redeems nothing; staff
        confirm with a tap (redeem(..., confirm=True)) or cancel."""
        if kind == 'meal':
            title = _("CONFIRM LAST MEAL") if allowance > 1 else _("CONFIRM MEAL")
            what = _("Meal %(n)s of %(total)s", n=number, total=allowance) if allowance > 1 else _("Their only meal")
            button = _("Confirm & serve meal")
        elif kind == 'plate':
            title = _("CONFIRM LAST PLATE") if allowance > 1 else _("CONFIRM PLATE")
            what = _("Plate %(n)s of %(total)s", n=number, total=allowance) if allowance > 1 \
                else _("Their only plate")
            button = _("Confirm & serve plate")
        elif kind == 'dessert':
            title = _("CONFIRM LAST DESSERT") if allowance > 1 else _("CONFIRM DESSERT")
            what = _("Dessert %(n)s of %(total)s", n=number, total=allowance) if allowance > 1 \
                else _("Their only dessert")
            button = _("Confirm & serve dessert")
        else:
            title = _("CONFIRM LAST DRINK") if allowance > 1 else _("CONFIRM DRINK")
            what = _("Drink %(n)s of %(total)s", n=number, total=allowance) if allowance > 1 else _("Their only drink")
            button = _("Confirm & serve drink")
        subtitle = _("%(what)s%(label)s · nothing left after this. Confirm to record it, or cancel.",
                     what=what, label=(' · %s' % label) if label else '')
        result = finish('confirm_last', registration, 'meal' if kind == 'plate' else kind, subtitle, title,
                        subtitle, log=False, actions=['confirm_redeem'])
        if kind in ('plate', 'dessert'):
            result['part'] = kind
        result['confirm_label'] = button
        return result

    def _ilri_dessert_closed(self, event):
        """'Opens at 21:30.' before the event's dessert time, else ''."""
        opens = event.ilri_dessert_opens_at
        if opens and fields.Datetime.now() < opens:
            return _("Opens at %s.", format_datetime(self.env, opens, tz=event._ilri_tz(), dt_format='HH:mm'))
        return ''

    def _ilri_part_step(self, finish, registration, event):
        """SERVE WHICH? at a counter serving plate and dessert while both are left. Redeems nothing; the
        answer comes back as redeem(..., part='plate' or 'dessert'). Cancel redeems nothing."""
        pref = registration._ilri_meal_label() if registration.meal_preference else ''
        subtitle = _("Plate and dessert are both available. Pick one: one scan never serves both.")
        result = finish('choose_part', registration, 'meal', subtitle, _("SERVE WHICH?"), subtitle, log=False,
                        actions=['serve_part'])
        result['part_choice'] = {
            'default': 'plate',
            'options': [
                {'key': 'plate', 'label': _("Plate"), 'detail': pref or _("Preference not specified"),
                 'button': _("Serve plate")},
                {'key': 'dessert', 'label': _("Dessert"), 'detail': _("Then the plate is still to come"),
                 'button': _("Serve dessert")},
            ],
        }
        return result

    def _ilri_serve_step(self, finish, registration, allowance, used, most, options, ask_beverage, beverage,
                         only_left=False):
        """The question before serving drinks: which drink (first drink only) and how many. Redeems nothing."""
        left = allowance - used
        label = dict(options).get(registration.drink_choice, '')
        if only_left:
            status, title = 'only_left', _("ONLY %s LEFT", left)
            subtitle = _("Another station served drinks meanwhile. Confirm %s or cancel.", left)
        elif ask_beverage:
            status, title = 'choose_drink', _("PICK A DRINK TYPE")
            subtitle = _("Asked once. All their drinks will be this type.")
        else:
            status = 'choose_quantity'
            one, many = drink_nouns(registration.drink_choice, label)
            title = _("HOW MANY %s?", many.upper())
            subtitle = _("Already had %(used)s of %(total)s.", used=used, total=allowance)
            if registration.drink_choice_locked and label:
                subtitle += ' ' + _("Type is locked: %s.", label)
        per_scan = registration.event_id.ilri_max_drinks_per_scan
        choices = []
        if ask_beverage:
            for key, text in sorted(options, key=lambda o: ['juice_soda', 'beer', 'wine'].index(o[0])
                                    if o[0] in ('juice_soda', 'beer', 'wine') else 9):
                own = registration._ilri_drinks_allowance_for(key)
                top = max(0, min(own - used, per_scan if per_scan > 0 else own))
                one, many = drink_nouns(key, text)
                choices.append({'key': key, 'label': text, 'allowance': own, 'max': top, 'one': one, 'many': many,
                                'chips': sorted({n for n in (1, 2, 3) if n < top} | {top}) if top else []})
        result = finish(status, registration, 'drinks', subtitle, title, subtitle, log=False, actions=['serve'])
        result.update({
            'serve': {
                'ask_beverage': ask_beverage,
                'options': choices,
                'preselect': (beverage or registration.drink_preference or False) if ask_beverage else False,
                'locked': bool(registration.drink_choice_locked),
                'registered': registration.drink_preference or False,
                'choice_label': label,
                'used': used,
                'allowance': allowance,
                'left': left,
                'max': min(most, left),
                'default': min(most, left) if only_left else 1,
                'chips': sorted({n for n in (1, 2, 3) if n < min(most, left)} | {min(most, left)}),
                'beverage': beverage or False,
                'one': drink_nouns(registration.drink_choice, label)[0],
                'many': drink_nouns(registration.drink_choice, label)[1],
            },
        })
        return result

    def _ilri_fully_used(self, finish, registration, kind, allowance, scans, last, event, is_manager):
        """Every meal (or every drink) is served: the message names the item; TICKET FULLY USED only when
        entry, meal and all drinks are used. The history lists the records of the item."""
        status = 'already_redeemed' if allowance == 1 or kind in SINGLE_ITEMS else 'allowance_exhausted'
        when = self._ilri_when(last.redeemed_at, event)
        separate = event.ilri_dessert_mode == 'separate'
        if kind in ('meal', 'dessert') and separate and registration.meal_count >= registration.meal_allowance \
                and registration.dessert_count >= registration.dessert_allowance:
            title = _("MEAL FULLY USED")
            subtitle = _("Plate and dessert both served. Don't serve anything.")
        elif kind == 'meal' and separate:
            title = _("PLATE ALREADY SERVED") if allowance == 1 else _("ALL %s PLATES ALREADY SERVED", allowance)
            where = ' · '.join(p for p in (when, last.station_id.name) if p)
            subtitle = _("Served %s. Don't serve another plate.", where) if where else _("Don't serve another plate.")
        elif kind == 'meal':
            title = _("MEAL ALREADY SERVED") if allowance == 1 else _("ALL %s MEALS ALREADY SERVED", allowance)
            where = ' · '.join(p for p in (when, last.station_id.name) if p)
            subtitle = _("Served at %s. Don't serve another meal.", where) if where else _("Don't serve another meal.")
        elif kind == 'dessert':
            title = _("DESSERT ALREADY SERVED") if allowance == 1 else _("ALL %s DESSERTS ALREADY SERVED", allowance)
            subtitle = _("Collected at %s. Don't serve another dessert.", when) if when \
                else _("Don't serve another dessert.")
        else:
            label = dict(registration._fields['drink_choice']._description_selection(self.env)).get(
                registration.drink_choice, '')
            one, many = drink_nouns(registration.drink_choice, label)
            title = _("NO DRINKS LEFT")
            subtitle = _("All %(n)s %(drinks)s already served. Don't serve a drink.", n=allowance, drinks=many) \
                if allowance > 1 else _("1 %s already served. Don't serve a drink.", one)
        if registration._ilri_everything_used():
            title = _("TICKET FULLY USED")
            subtitle = _("Entry, meal, dessert and all drinks have been used. Don't serve anything.") \
                if registration.dessert_allowance else \
                _("Entry, meal and all drinks have been used. Don't serve anything.")
        message = _("All %(count)s %(voucher)s for %(name)s are used (last at %(time)s).", count=allowance,
                    voucher=PLURALS[kind], name=registration.name, time=when) if allowance > 1 else \
            _("The %(voucher)s for %(name)s was already redeemed at %(time)s.",
              voucher=VOUCHER_LABELS[kind].lower(), name=registration.name, time=when)
        result = finish(status, registration, kind, message, title, subtitle, info=' ', previous=last,
                        actions=['request_comp'] if is_manager else [])
        result['voucher_history'] = [scan._ilri_history_line(event)
                                     for scan in scans.sorted(lambda r: (r.redeemed_at, r.id))]
        result['info'] = ''
        return result

    def _ilri_last_line(self, scanner_id=None):
        """'2 beers served · 19:51 · Bar 1 · by you' for ALREADY SERVED JUST NOW."""
        self.ensure_one()
        if self.kind == 'drinks':
            label = dict(self._fields['beverage']._description_selection(self.env)).get(self.beverage, '')
            one, many = drink_nouns(self.beverage, label)
            qty = self.quantity or 1
            what = _("%(n)s %(drinks)s served", n=qty, drinks=one if qty == 1 else many)
        elif self.kind == 'meal':
            what = {'plate': _("Plate served"), 'dessert': _("Dessert served"),
                    'plate_and_dessert': _("Meal served")}.get(self.part if self.event_id.ilri_dessert_mode != 'none'
                                                               else False, _("Meal served"))
        else:
            what = _("Checked in")
        mine = (scanner_id and self.scanner_id.id == scanner_id) or (not scanner_id and self.user_id == self.env.user)
        who = _("by you") if mine else (_("by %s", short_name(self.staff_name)) if self.staff_name else '')
        return ' · '.join(p for p in (what, self._ilri_when(self.redeemed_at, self.event_id), self.station_id.name, who) if p)

    def _ilri_history_line(self, event=None):
        """'Beers 1–2 — 18:41 · Bar 1 · Tony M.', 'Beer 3 — …', 'Meal — …', 'Checked in — …'."""
        self.ensure_one()
        if self.kind == 'drinks':
            qty = self.quantity or 1
            first = self.drink_from or self.sequence or 1
            label = dict(self._fields['beverage']._description_selection(self.env)).get(self.beverage, '')
            one, many = drink_nouns(self.beverage, label)
            what = ('%s %s–%s' % (many.capitalize(), first, first + qty - 1)) if qty > 1 \
                else ('%s %s' % (one.capitalize(), first))
        elif self.kind == 'meal':
            what = self._ilri_voucher_label()
        else:
            what = _("Checked in")
        where = ' · '.join(p for p in (self._ilri_when(self.redeemed_at, event), self.station_id.name,
                                       short_name(self.staff_name)) if p)
        return '%s — %s' % (what, where)

    @api.model
    def _ilri_duplicate_window(self, event=None):
        return int(event.ilri_duplicate_window or DUPLICATE_WINDOW) if event else DUPLICATE_WINDOW

    def _ilri_closed(self, event, station, kind):
        """Why the station cannot serve now, or ''."""
        now = fields.Datetime.now()
        tz = event._ilri_tz()
        if event.ilri_enforce_hours and event.date_begin and event.date_end:
            opens = event.date_begin - timedelta(minutes=event.ilri_doors_open_minutes) if kind == 'checkin' \
                else event.date_begin
            if now < opens:
                return _("Opens %s", format_datetime(self.env, opens, tz=tz, dt_format='HH:mm, EEE d MMM'))
            if now > event.date_end:
                return _("Closed at %s", format_datetime(self.env, event.date_end, tz=tz, dt_format='HH:mm, EEE d MMM'))
        if station and (station.service_start or station.service_end):
            local = fields.Datetime.context_timestamp(self.with_context(tz=tz), now)
            hour = local.hour + local.minute / 60
            start, end = station.service_start or 0.0, station.service_end or 24.0
            if not start <= hour < end:
                return _("%(station)s serves %(start)s to %(end)s", station=station.name,
                         start='%02d:%02d' % divmod(round(start * 60), 60),
                         end='%02d:%02d' % divmod(round(end * 60), 60))
        return ''

    def _ilri_previous_line(self, scan, registration):
        """'Redeemed at 21:14 · Bar 1 by Jane' for the scan shown under a rejection."""
        if not scan:
            return ''
        when = self._ilri_when(scan.redeemed_at, registration.event_id)
        parts = [_("Redeemed at %s", when) if scan.kind != 'checkin' else _("Checked in at %s", when)]
        if scan.station_id:
            parts.append(scan.station_id.name)
        line = ' · '.join(parts)
        if scan.staff_name:
            line += ' ' + _("by %s", scan.staff_name)
        return line

    def _ilri_vouchers_left_line(self, registration):
        parts = []
        if registration.meal_allowance:
            meals = _("1 meal") if registration.meal_allowance == 1 else _("%s meals", registration.meal_allowance)
            parts.append(meals + (' ' + _("& dessert") if registration.dessert_allowance else ''))
        if registration.drinks_allowance:
            parts.append(_("1 drink") if registration.drinks_allowance == 1 else _("%s drinks", registration.drinks_allowance))
        return _("Vouchers: %s", ' · '.join(parts)) if parts else _("No meal or drink vouchers")

    def _ilri_result(self, status, registration, kind, message, title, subtitle, info, previous, scan,
                     actions, station, code, raw_code=None, event=None):
        registration.invalidate_recordset()
        severity = 'question' if status in QUESTIONS else 'attention' if status in ('choose', 'only_left') \
            else severity_of(status)
        invalid = status in ('invalid_code', 'wrong_event')
        used = allowance = 0
        if registration and kind in SINGLE_ITEMS + ('drinks',):
            used, allowance = registration[f'{kind}_count'], registration[f'{kind}_allowance']
        history_scans = registration.sudo().ilri_redemption_ids.filtered(
            lambda r: r.state in ('valid', 'reversed', 'undo'))[:5] if registration else self.browse()
        event = registration.event_id
        all_used = bool(registration) and severity == 'success' and kind != 'checkin' \
            and registration.meal_count >= registration.meal_allowance \
            and registration.dessert_count >= registration.dessert_allowance \
            and registration.drinks_count >= registration.drinks_allowance
        if not info and severity == 'success' and kind == 'drinks' and registration.drink_preference:
            info = _("Serve: %s", registration._ilri_drink_label())
        elif not info and severity == 'success' and kind in SINGLE_ITEMS:
            info = registration.meal_preference and _("Dietary: %s", registration._ilri_meal_label()) or ''
        elif not info and previous and severity != 'success':
            info = self._ilri_previous_line(previous, registration)
        actions = list(actions or [])
        if severity == 'success' and scan and kind != 'checkin' and event._ilri_undo_seconds():
            actions.insert(0, 'undo')
        if registration and 'view_history' not in actions and severity != 'success':
            actions.append('view_history')
        if registration and severity == 'rejected' and status in ('already_redeemed', 'allowance_exhausted') \
                and 'request_comp' not in actions and self.env.user.has_group('event.group_event_manager'):
            actions.append('request_comp')
        last = previous or (scan if scan and scan.state == 'valid' else self.browse())
        name = registration.name or ''
        result = {
            'status': status,
            'severity': severity,
            'title': title,
            'subtitle': subtitle,
            'message': message,
            'info': info,
            'all_used': all_used,
            'code': code,
            'attendee': registration and {
                'id': registration.id,
                'name': name,
                'initials': ''.join(part[0] for part in name.split()[:2]).upper() or '?',
                'ticket_no': registration._ilri_ticket_code(),
                'ticket_type': registration.event_ticket_id.name or '',
                'department': registration.department or '',
                'is_comp': registration.is_comp,
                'comp_category': dict(registration._fields['comp_category'].selection).get(registration.comp_category, ''),
                'meal_pref': registration._ilri_meal_label(),
                'drink_pref': registration._ilri_drink_label(),
                'event': event.name or '',
            } or False,
            'allowance': registration and {
                'meal_total': registration.meal_allowance,
                'meal_left': max(0, registration.meal_allowance - registration.meal_count),
                'dessert_total': registration.dessert_allowance,
                'dessert_left': max(0, registration.dessert_allowance - registration.dessert_count),
                'drink_total': registration.drinks_allowance,
                'drink_left': registration.drinks_remaining,
                'checked_in': registration.state == 'done',
            } or False,
            'history': [line._ilri_scan_line(event) for line in history_scans],
            'last_redemption': last and dict(last._ilri_scan_line(event), ago=self._ilri_ago(last)) or False,
            'actions': actions,
            'redemption_id': scan.id or False,
            'undo_seconds': event._ilri_undo_seconds() if event else UNDO_WINDOW,
            'auto_return': int(event.ilri_auto_return or 3) if event else 3,
            'cues': event.ilri_scan_cues if event else True,
            # the keys earlier scanners read
            'state': 'choose' if status in ('choose', 'only_left') or status in QUESTIONS else {'success': 'valid'}.get(severity, 'rejected'),
            'registration_id': registration.id or False,
            'voucher_type': kind or False,
            'voucher_label': VOUCHER_LABELS.get(kind, ''),
            'used': used,
            'remaining': max(0, allowance - used),
            'reason': False if severity in ('success', 'question') or status in ('choose', 'only_left') else STATUS_REASON.get(status, status),
            'reason_label': '' if severity == 'success' else STATUS_LABELS.get(status, ''),
            'part': 'dessert' if kind == 'dessert' else ('plate_and_dessert' if kind == 'meal' and event
                                                          and event.ilri_dessert_mode == 'with_plate'
                                                          else 'plate' if kind == 'meal' else False),
            'dessert_mode': event.ilri_dessert_mode if event else 'none',
            'meals': registration.meals_progress or '',
            'desserts': registration.desserts_progress or '',
            'drinks': registration.drinks_progress or '',
            'station': station.name or '',
        }
        if registration and not invalid:
            result['items'] = registration._ilri_scan_items(event, kind)
        if invalid:
            # never show a stranger's details; another of our events: the name only
            result.update({
                'attendee': {'name': name, 'initials': result['attendee']['initials']}
                if status == 'wrong_event' and registration else False,
                'allowance': False, 'history': [], 'last_redemption': False,
                'actions': ['scan_again', 'enter_code'], 'info': '',
                'scanned': (raw_code or code or '')[:80],
                'what_to_do': [_("Scan again, holding steady"), _("Type the short code under the QR"),
                               _("Ask the guest for their emailed ticket")],
                'what_to_do_footer': _("Still failing? Send them to the Registration desk."),
            })
        if status in ('already_redeemed', 'allowance_exhausted', 'already_checked_in'):
            result['fully_used'] = True
        return result

    @api.model
    def undo(self, redemption_id):
        """Reverse a redemption within UNDO_WINDOW seconds; only the staff member who scanned it."""
        scan = self.sudo().browse(redemption_id).exists()
        pin_scanner = self.env.su and self.env.context.get('ilri_scanner_id')
        owner = scan.scanner_id.id == pin_scanner if pin_scanner else bool(scan.user_id) and scan.user_id == self.env.user
        if not scan or not owner:
            raise AccessError(_("Only the staff member who scanned this voucher can undo it."))
        if scan.state != 'valid' or scan.kind not in ('meal', 'drinks'):
            raise UserError(_("Only a served meal, dessert or drink can be undone."))
        window = scan.event_id._ilri_undo_seconds()
        if not window or fields.Datetime.now() - scan.redeemed_at > timedelta(seconds=window + 5):
            raise UserError(_("Too late to undo: ask an event manager."))
        self.env.cr.execute('SELECT id FROM event_registration WHERE id = %s FOR UPDATE', [scan.registration_id.id])
        scan.with_context(**{SCAN_CONTEXT: True}).write({'state': 'reversed'})
        undo = self._ilri_log(scan.registration_id, scan.kind, scan.scanned_code, scan.station_id, status='undone',
                              message=_("Undid %s", scan._ilri_scan_line()['type_label']),
                              sequence=scan.sequence, voucher_code=scan.voucher_code, undo_of_id=scan.id,
                              quantity=scan.quantity or 1, drink_from=scan.drink_from, drink_to=scan.drink_to,
                              part=scan.part or False)
        self.env.cr.execute("UPDATE ilri_voucher_redemption SET state = 'undo' WHERE id = %s", [undo.id])
        undo.invalidate_recordset(['state'])
        registration = scan.registration_id
        registration.invalidate_recordset()
        registration.sudo()._compute_redemptions()
        if scan.kind == 'drinks' and registration.drink_choice_locked and not registration.drinks_count:
            # undoing the first drink is the only way to change the beverage
            registration.sudo().write({'drink_choice': False, 'drink_choice_locked': False, 'drink_choice_at': False,
                                       'drink_choice_by': False, 'drink_choice_station_id': False,
                                       'drink_choice_changed': False})
            registration.sudo().message_post(body=_("Drink choice cleared: drink 1 was undone."))
        registration.sudo().message_post(body=_("%(what)s undone by %(who)s.", what=scan._ilri_scan_line()['type_label'],
                                                who=scan.staff_name))
        return {
            'status': 'undone', 'severity': 'attention', 'title': _("UNDONE"),
            'subtitle': _("%(what)s were not counted.", what=scan._ilri_scan_line()['type_label'])
            if (scan.quantity or 1) > 1 else _("%s was not counted.", scan._ilri_scan_line()['type_label']),
            'allowance': {
                'meal_total': registration.meal_allowance,
                'meal_left': max(0, registration.meal_allowance - registration.meal_count),
                'dessert_total': registration.dessert_allowance,
                'dessert_left': max(0, registration.dessert_allowance - registration.dessert_count),
                'drink_total': registration.drinks_allowance,
                'drink_left': registration.drinks_remaining,
            },
        }

    # ------------------------------------------------------------
    # Scanner screen helpers
    # ------------------------------------------------------------

    @api.model
    def get_scanner_state(self, event_id=None):
        """Stations this user may pick (the remembered one first) and the latest scans."""
        if not self.env.user.has_group('event.group_event_registration_desk'):
            raise AccessError(_("Only registration desk staff can scan vouchers."))
        Event = self.env['event.event']
        event = Event.browse(event_id or Event.ilri_dashboard_events()['default_id'] or []).exists()
        stations = self.env['ilri.voucher.station']._ilri_available(event or None)
        current = self.env.user.ilri_station_id
        return {
            'staff': self.env.user.name,
            'event': event._ilri_caption() if event else '',
            'event_id': event.id or False,
            'station_id': current.id if current in stations else False,
            'stations': [{'id': s.id, 'name': s.display_name, 'type': s.station_type} for s in stations],
            'recent': self._ilri_recent(),
        }

    @api.model
    def set_scanner_station(self, station_id):
        """Remember the station this user scans at (kept on the user, so it follows them across devices)."""
        station = self.env['ilri.voucher.station'].browse(station_id or []).exists()
        if station and station not in self.env['ilri.voucher.station']._ilri_available():
            raise AccessError(_("You are not on the staff list of station %s.", station.name))
        self.env.user.sudo().ilri_station_id = station
        return True

    @api.model
    def _ilri_recent(self, limit=10, scanner=None, test_run=None):
        domain = [('scanner_id', '=', scanner.id)] if scanner else [('user_id', '=', self.env.uid), ('scanner_id', '=', False)]
        if test_run:   # training mode: this run's practice scans, as on the day
            domain += [('test_run_id', '=', test_run.id), ('is_test', '=', True)]
        scans = self.sudo().search(domain, limit=limit)
        return [{
            'time': format_datetime(self.env, scan.redeemed_at, dt_format='HH:mm:ss',
                                    tz=scan.event_id._ilri_tz()),
            'attendee': (scan.registration_id or scan.test_registration_id).name or scan.scanned_code or '',
            'voucher': scan._ilri_voucher_label(),
            'state': scan.state,
            'reason': STATUS_LABELS.get(scan.status, '') if scan.state != 'valid' else '',
        } for scan in scans]
