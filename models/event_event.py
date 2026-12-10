from collections import Counter
from datetime import timedelta

import re

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import format_date, format_datetime

MAX_BUCKETS = 96   # at most one day of 15-minute steps on the redemption chart
STAFF_BUCKET = timedelta(minutes=30)
STAFF_BUCKETS = 16      # the staff mini charts show the last 8 hours in 30-minute steps
RECENT = timedelta(minutes=5)
ALLOWANCE_FIELDS = {'ilri_meal_allowance', 'ilri_drinks_allowance', 'ilri_dessert_mode', 'ilri_dessert_opens_at', 'ilri_drink_allowance_ids',
                    'ilri_voucher_layout', 'ilri_drinks_voucher_mode', 'ilri_before_checkin'}
# Everything the Configuration page edits: copied by "Copy settings from another event",
# editable by event managers only, and every change is logged on the event's chatter.
ILRI_SETTINGS = [
    'ilri_meal_allowance', 'ilri_dessert_mode', 'ilri_dessert_opens_at', 'ilri_dessert_buffer',
    'ilri_drinks_allowance', 'ilri_voucher_layout',
    'ilri_drinks_voucher_mode', 'ilri_before_checkin', 'ilri_dress_code', 'ilri_meal_limit', 'ilri_drink_limit',
    'ilri_enforce_hours', 'ilri_doors_open_minutes', 'ilri_duplicate_window', 'ilri_undo_window',
    'ilri_manager_wrong_station', 'ilri_scan_cues', 'ilri_accept_other_events', 'ilri_auto_return',
    'ilri_require_name', 'ilri_require_email', 'ilri_require_meal', 'ilri_require_drink',
    'ilri_website_registration', 'ilri_registration_deadline', 'ilri_duplicate_email_policy',
    'ilri_comp_meals', 'ilri_comp_drinks', 'ilri_comp_categories', 'ilri_comp_approver_ids',
    'ilri_comp_max_per_batch', 'ilri_ticket_logo', 'ilri_ticket_caption', 'ilri_hashtag', 'ilri_ticket_prefix',
    'ilri_email_ticket', 'ilri_email_comp', 'ilri_email_reminder', 'ilri_email_day_before',
    'ilri_day_before_hour', 'ilri_archive_after',
    'ilri_pin_max_tries', 'ilri_pin_lock_minutes', 'ilri_idle_lock_minutes',
    'ilri_confirm_before_redeem', 'ilri_legacy_codes_until', 'ilri_max_drinks_per_scan',
    'ilri_confirm_last_item',
]
SOURCE_SHORT = {'camera': 'Camera', 'phone_link': 'Phone link', 'keyboard': 'Scanner gun', 'manual': 'Typed',
                'backoffice': 'Back office'}
EAT = 'Africa/Nairobi'   # every time the module shows is East African Time unless the event says otherwise
MAX_DRINK_VOUCHERS = 8   # one voucher per drink: the meal + 8 drinks fill the A4 ticket page


class IlriEventDrinkAllowance(models.Model):
    _name = 'ilri.event.drink.allowance'
    _description = 'Drinks per Beverage'
    _order = 'sequence, id'

    event_id = fields.Many2one('event.event', required=True, ondelete='cascade', index=True)
    sequence = fields.Integer(default=10)
    beverage = fields.Char('Beverage', required=True,
                           help="Matched against the attendee's beverage preference (Juice / Soda, Wine or Beer), "
                                "ignoring case and punctuation: 'Juice' matches 'Juice / Soda'.")
    drinks = fields.Integer('Drinks', required=True, default=1)

    _sql_constraints = [
        ('drinks_positive', 'CHECK(drinks >= 0)', 'The number of drinks cannot be negative.'),
    ]

    def _matches(self, preference):
        """preference: a drink_preference key ('juice_soda') or its label ('Juice / Soda')."""
        self.ensure_one()
        from ..models.event_registration import DRINK_PREFERENCES
        label = dict(DRINK_PREFERENCES).get(preference, preference)
        line, text = (re.sub(r'[^a-z0-9]', '', (value or '').lower()) for value in (self.beverage, label))
        return bool(line and text) and line in text


class EventEvent(models.Model):
    _inherit = 'event.event'

    date_tz = fields.Selection(default=EAT)
    ilri_meal_allowance = fields.Integer(
        'Meals per Attendee', default=1,
        help="How many times each attendee's MEAL voucher can be scanned.")
    ilri_dessert_mode = fields.Selection([
        ('none', 'No dessert'),
        ('with_plate', 'Dessert with the plate'),
        ('separate', 'Plate and dessert scanned separately'),
    ], 'Dessert', default='separate', required=True,
        help="No dessert: the meal voucher covers the plate only. With the plate: one scan serves plate and "
             "dessert together. Separately: plate and dessert are each scanned once; the station decides "
             "which, and counters serving both ask. The meal voucher keeps one QR in every mode.")
    ilri_dessert_opens_at = fields.Datetime(
        'Dessert Opens At', help="Dessert can't be served before this time (empty: whenever food is served).")
    ilri_dessert_buffer = fields.Integer(
        'Dessert Buffer %', default=10, help="Extra desserts to plan for, as a percentage, in the caterer export.")
    ilri_drinks_allowance = fields.Integer(
        'Default Drinks', default=1,
        help="Drinks for attendees whose beverage preference matches no line of the drinks per beverage table.")
    ilri_drink_allowance_ids = fields.One2many('ilri.event.drink.allowance', 'event_id', 'Drinks per Beverage',
                                               copy=True)
    ilri_voucher_layout = fields.Selection([
        ('separate', 'Separate meal and drinks vouchers'),
        ('combined', 'One voucher for meal and drinks'),
        ('one_qr', 'One QR for entry, meal and drinks'),
    ], 'Vouchers', default='one_qr', required=True,
        help="Combined: one voucher QR for meal and drinks. One QR: the admission QR also serves meals and "
             "drinks. The scanner's station says which is redeemed.")
    def _ilri_venue_short(self):
        """The venue in a few words for phone pages: the address's name (its street when it is the company's
        own address: the company name never shows), else ''."""
        self.ensure_one()
        address = self.address_id.sudo()
        if not address:
            return ''
        company = (self.company_id or self.env.company).partner_id
        own = address == company or address.commercial_partner_id == company or \
            (address.name or '').strip().lower() == (company.name or '').strip().lower()
        return ((address.street or address.city) if own else address.name) or ''

    def _ilri_sheet_report(self):
        """The report for printing a batch of tickets: 6 per page with one QR, else one A4 page each."""
        self.ensure_one()
        return self.env.ref('ilri_event_voucher.action_report_ilri_tickets_6up' if self.ilri_voucher_layout == 'one_qr'
                            else 'event.action_report_event_registration_full_page_ticket')

    ilri_before_checkin = fields.Selection([
        ('allow', 'Allowed'),
        ('check_in_here', 'Check in at the bar or food counter'),
        ('refuse', 'Refused: check in at the gate first'),
    ], 'Meals and Drinks Before Check-in', default='allow', required=True,
        help="Allowed: guests are served without checking in. Check in at the bar or food counter: the "
             "scanner offers 'Check in & serve' in one tap. Refused: the guest is sent to the gate first.")
    ilri_require_checkin = fields.Boolean(
        'Check-in Required', compute='_compute_ilri_require_checkin', inverse='_inverse_ilri_require_checkin',
        help="Kept for older callers: true unless meals and drinks are allowed before check-in.")

    @api.depends('ilri_before_checkin')
    def _compute_ilri_require_checkin(self):
        for event in self:
            event.ilri_require_checkin = event.ilri_before_checkin != 'allow'

    def _inverse_ilri_require_checkin(self):
        for event in self:
            if event.ilri_require_checkin != (event.ilri_before_checkin != 'allow'):
                event.ilri_before_checkin = 'check_in_here' if event.ilri_require_checkin else 'allow'
    ilri_theme = fields.Char(
        'Theme', translate=True,
        help="The headline of the website home page. A | breaks the line, and the part after it is shown in "
             "maroon italics, e.g. 'One ILRI, | Many Cultures!'. Empty: the event name.")
    ilri_dress_code = fields.Char('Dress Code', default='Gen Z vibes. Bring your best drip', translate=True)
    ilri_meal_limit = fields.Integer('Caterer Meal Limit', help="Most meals the caterer can serve (0: no limit).")
    ilri_drink_limit = fields.Integer('Caterer Drink Limit', help="Most drinks the bar can serve (0: no limit).")

    # scanning rules
    ilri_enforce_hours = fields.Boolean(
        'Only Serve During the Event', default=True,
        help="Refuse scans before the event starts (doors open earlier for check-in) and after it ends.")
    ilri_doors_open_minutes = fields.Integer('Doors Open (minutes before start)', default=60)
    ilri_duplicate_window = fields.Selection([('3', '3 seconds'), ('5', '5 seconds'), ('10', '10 seconds')],
                                             'Ignore Repeat Scans Within', default='5', required=True)
    ilri_undo_window = fields.Selection([('0', 'Off'), ('10', '10 seconds'), ('30', '30 seconds')],
                                        'Allow Undo For', default='10', required=True)
    ilri_manager_wrong_station = fields.Boolean('Managers Can Redeem at the Wrong Station', default=True)
    ilri_scan_cues = fields.Boolean('Sound and Vibration Cues', default=True)
    ilri_accept_other_events = fields.Boolean('Accept Tickets from Other Events')
    ilri_auto_return = fields.Selection([('2', '2 seconds'), ('3', '3 seconds'), ('5', '5 seconds'),
                                         ('0', "Until 'Scan next'")],
                                        'Auto-return After a Success', default='3', required=True,
                                        help="How long a success stays on screen (camera open or not) before the "
                                             "scanner is ready again. 'Until Scan next': staff tap Scan next.")

    # registration form
    ilri_require_name = fields.Boolean('Name Required', default=True)
    ilri_require_email = fields.Boolean('Email Required', default=True)
    ilri_require_meal = fields.Boolean('Dietary Preference Required', default=True)
    ilri_require_drink = fields.Boolean('Beverage Preference Required', default=True)
    ilri_website_registration = fields.Boolean('Public Website Registration', default=True)
    ilri_registration_deadline = fields.Datetime('Registration Deadline')
    ilri_duplicate_email_policy = fields.Selection([('block', 'Block'), ('warn', 'Warn')],
                                                   'Duplicate Email', default='block', required=True)

    # complimentary
    ilri_comp_meals = fields.Integer('Meals per Comp', default=1)
    ilri_comp_drinks = fields.Integer('Drinks per Comp', default=2)
    ilri_comp_categories = fields.Char('Comp Categories', default='guest_vip,vendor,performer,staff,other',
                                       help="Comma-separated keys of the allowed comp categories.")
    ilri_comp_approver_ids = fields.Many2many('res.users', 'ilri_event_comp_approver_rel', 'event_id', 'user_id',
                                              'Comp Approvers', help="Empty: every event manager can approve.")
    ilri_comp_max_per_batch = fields.Integer('Most Comps per Batch', default=50)

    # ticket & emails
    ilri_ticket_logo = fields.Image('Ticket Logo', max_width=600, max_height=300)
    ilri_ticket_caption = fields.Char('Ticket Caption', translate=True)
    ilri_hashtag = fields.Char('Hashtag')
    ilri_ticket_prefix = fields.Char('Ticket Number Prefix', help="e.g. ILRI-SP26-. Empty: ILRI-SP<year>-.")
    ilri_email_ticket = fields.Boolean('Send Ticket Email', default=True)
    ilri_email_comp = fields.Boolean('Send Comp Email', default=True)
    ilri_email_reminder = fields.Boolean('Send Preference Reminder', default=True)
    ilri_email_day_before = fields.Boolean('Send Day-before Reminder', default=True)
    ilri_day_before_hour = fields.Float('Day-before Reminder At', default=10.0)
    ilri_archive_after = fields.Date('Archive Event After')
    ilri_pin_max_tries = fields.Integer('Wrong PIN Tries', default=5)
    ilri_pin_lock_minutes = fields.Integer('PIN Lock (minutes)', default=5)
    ilri_idle_lock_minutes = fields.Integer('Idle Lock (minutes)', default=2)
    ilri_max_drinks_per_scan = fields.Integer(
        'Max Drinks per Scan', default=0,
        help="How many drinks staff can serve in one scan. 0: the guest's whole allowance. 1: one drink per scan "
             "(no quantity step).")
    ilri_confirm_before_redeem = fields.Boolean(
        'Confirm Before Redeeming',
        help="When a staff phone opens a QR link, show the result and wait for a tap on Redeem.")
    ilri_confirm_last_item = fields.Boolean(
        'Confirm the Last Meal or Drink', default=True,
        help="When a scan would use a guest's last meal or last drink, the scanner shows CONFIRM LAST MEAL / "
             "DRINK and records nothing until staff tap Confirm & serve. Off: the last item is served on the scan.")
    ilri_legacy_codes_until = fields.Datetime(
        'Accept Old Codes Until',
        help="The in-app reader accepts the old plain codes (ticket barcode, -MEAL, -DRINKS) until this "
             "date. Empty: always. Phones' camera apps only understand the new link QR codes.")
    ilri_scanner_ids = fields.One2many('ilri.voucher.scanner', 'event_id', 'Scanners',
                                       context={'active_test': False})
    ilri_catering_option_ids = fields.One2many('ilri.catering.option', 'event_id', 'Catering Options',
                                               context={'active_test': False})

    ilri_drinks_voucher_mode = fields.Selection([
        ('single', 'One drinks voucher, scanned once per drink'),
        ('per_drink', 'One voucher per drink'),
    ], 'Drinks Vouchers', default='single', required=True)

    _sql_constraints = [
        ('ilri_allowances_positive', 'CHECK(ilri_meal_allowance >= 0 AND ilri_drinks_allowance >= 0 '
                                     'AND COALESCE(ilri_dessert_buffer, 0) >= 0)',
         'Meal and drink allowances cannot be negative.'),
    ]

    @api.model_create_multi
    def create(self, vals_list):
        events = super().create(vals_list)
        events._ilri_ensure_options()
        events._ilri_ensure_dessert_station()
        return events

    def _ilri_ensure_dessert_station(self):
        """Plate and dessert scanned separately: make sure some food station serves dessert (a shared
        'Dessert table' by default)."""
        events = self.filtered(lambda e: e.ilri_dessert_mode == 'separate')
        if not events:
            return
        Station = self.env['ilri.voucher.station'].sudo()
        for event in events:
            if not Station.search_count([('station_type', 'in', ('food', 'roaming')), ('active', '=', True),
                                         ('serves', 'in', ('dessert', 'plate_and_dessert')),
                                         ('event_id', 'in', [False, event.id])]):
                Station.create({'name': _("Dessert table"), 'station_type': 'food', 'serves': 'dessert',
                                'sequence': 4})
                return   # shared by every event

    def _ilri_meals_served(self):
        self.ensure_one()
        return bool(self.env['ilri.voucher.redemption'].sudo().search_count(
            [('event_id', '=', self.id), ('kind', '=', 'meal'), ('state', '=', 'valid')], limit=1))

    def _ilri_ensure_options(self):
        """Every event offers at least the built-in dietary and beverage options."""
        from .catering_option import BASE
        Option = self.env['ilri.catering.option'].sudo().with_context(active_test=False)
        for event in self:
            have = {(o.kind, o.code) for o in Option.search([('event_id', '=', event.id)])}
            Option.create([
                {'event_id': event.id, 'kind': kind, 'code': code, 'name': label, 'sequence': 10 * index}
                for kind, options in BASE.items() for index, (code, label) in enumerate(options, 1)
                if (kind, code) not in have
            ])

    def _ilri_options(self, kind):
        """Active options of the event: [(code, label)] in their order (the built-in ones if none)."""
        self.ensure_one()
        options = self.sudo().ilri_catering_option_ids.filtered(lambda o: o.kind == kind and o.active) \
            .sorted(lambda o: (o.sequence, o.id))
        if options:
            return [(o.code, o.name) for o in options]
        from .catering_option import BASE
        return list(BASE[kind])

    def _ilri_option_labels(self, kind):
        self.ensure_one()
        return {o.code: o.name for o in self.sudo().ilri_catering_option_ids if o.kind == kind}

    def _ilri_pin_expiry(self):
        """PINs stop working the day after the event ends."""
        self.ensure_one()
        return (self.date_end + timedelta(days=1)) if self.date_end else False

    def _ilri_scan_slug(self):
        self.ensure_one()
        name = re.sub(r'[^a-z0-9]+', '-', (self.name or 'event').lower()).strip('-') or 'event'
        return '%s-%s' % (name, self.id)

    def _ilri_base_url_problem(self):
        """Why phones at the venue may not open the QR links, or ''."""
        from urllib.parse import urlsplit
        import ipaddress
        url = self.get_base_url() if self else self.env['ir.config_parameter'].sudo().get_param('web.base.url', '')
        parts = urlsplit(url or '')
        host = (parts.hostname or '').lower()
        internal = host in ('', 'localhost') or host.endswith(('.local', '.lan', '.internal', '.localdomain')) \
            or '.' not in host
        try:
            ip = ipaddress.ip_address(host)
            internal = internal or ip.is_private or ip.is_loopback or ip.is_link_local
        except ValueError:
            pass
        if internal:
            return _("The web address (%s) is a local or internal address: phones at the venue cannot open the "
                     "QR links. Set web.base.url to the public HTTPS address.", url or '-')
        if parts.scheme != 'https':
            return _("The web address (%s) is not HTTPS: phone cameras need HTTPS. Set web.base.url to the "
                     "public HTTPS address.", url)
        return ''

    def _ilri_scan_url(self):
        self.ensure_one()
        return '%s/voucher/scan/%s' % (self.get_base_url(), self._ilri_scan_slug())

    def _ilri_scanning_window(self):
        """(opens, closes) of the public scanner page: doors open before the start, PINs expire after."""
        self.ensure_one()
        opens = self.date_begin - timedelta(minutes=(self.ilri_doors_open_minutes or 0) + 60 * 24) \
            if self.date_begin else False
        return opens, self._ilri_pin_expiry()

    # ------------------------------------------------------------ website home page (/)
    @api.model
    def _ilri_home_event(self):
        """The event the home page announces: the next published event that has not ended, else the
        latest published one. Read as superuser: the page is public."""
        Event = self.sudo().with_context(active_test=True)
        domain = [('website_published', '=', True)]
        website = self.env['website'].get_current_website() if 'website' in self.env else False
        if website:
            domain += website.website_domain()
        return Event.search(domain + [('date_end', '>=', fields.Datetime.now())], order='date_begin asc', limit=1) \
            or Event.search(domain, order='date_begin desc', limit=1)

    def _ilri_tz(self):
        """The time zone every time of this event is shown in: East African Time (Africa/Nairobi), unless the
        event is set to another zone than UTC (an event left on UTC is an ILRI Nairobi event too)."""
        tz = self[:1].date_tz
        return tz if tz and tz not in ('UTC', 'GMT', 'Etc/UTC', 'Etc/GMT') else EAT

    def _ilri_home_values(self):
        """Headline, date, time and venue for the home page, in the event's time zone."""
        self.ensure_one()
        tz = self._ilri_tz()
        lines = [part.strip() for part in (self.ilri_theme or '').split('|') if part.strip()] or [self.name or '']
        begin = self.date_begin and pytz.utc.localize(self.date_begin).astimezone(pytz.timezone(tz))
        end = self.date_end and pytz.utc.localize(self.date_end).astimezone(pytz.timezone(tz))

        def clock(moment):
            """'12:00 noon', '7:00 pm', '12:00 midnight', '9:30 am'."""
            if moment.hour == 12 and moment.minute == 0:
                return _('12:00 noon')
            if moment.hour == 0 and moment.minute == 0:
                return _('12:00 midnight')
            return '%d:%02d %s' % (moment.hour % 12 or 12, moment.minute, 'am' if moment.hour < 12 else 'pm')

        address = self.address_id
        company = (self.company_id or self.env.company).partner_id
        # the event's own venue name; a venue set to the company's address shows its street instead
        own = address and (address == company or address.commercial_partner_id == company)
        parts = (address.street, address.city) if own else (address.name, address.city)
        return {
            'year': begin.strftime('%Y') if begin else '',
            'theme_lines': lines,
            'date': format_date(self.env, begin.date(), date_format='EEEE, d MMMM y') if begin else '',
            'time': '%s – %s' % (clock(begin), clock(end)) if begin and end else '',
            'venue': ', '.join(p.strip() for p in parts if p and p.strip()) if address else '',
        }

    def _ilri_caption(self):
        """'STAFF PARTY 2026': the name, with the year when the name does not carry it."""
        self.ensure_one()
        year = self.date_begin.strftime('%Y') if self.date_begin else ''
        name = self.name or ''
        return (name if not year or year in name else '%s %s' % (name, year)).upper()

    @api.model
    def ilri_attendee_caption(self, domain=None):
        """Caption of the attendee list: the event its domain filters on, else the current event."""
        event_id = False
        for leaf in domain or []:
            if isinstance(leaf, (list, tuple)) and len(leaf) == 3 and leaf[0] == 'event_id' and leaf[1] == '=':
                event_id = leaf[2]
        event = self.browse(event_id or self.ilri_dashboard_events()['default_id'] or []).exists()
        return event._ilri_caption() if event else ''

    def _ilri_undo_seconds(self):
        return int(self[:1].ilri_undo_window or 0) if self else 10

    def _ilri_drinks_for(self, preference):
        """Drinks allowed for a beverage preference: the first matching line, else the default."""
        self.ensure_one()
        for line in self.ilri_drink_allowance_ids.sorted(lambda l: (l.sequence, l.id)):
            if line._matches(preference):
                return line.drinks
        return self.ilri_drinks_allowance

    ilri_venue_warning = fields.Char('Venue Warning', compute='_compute_ilri_venue_warning')

    @api.depends('address_id', 'company_id')
    def _compute_ilri_venue_warning(self):
        for event in self:
            company_partner = (event.company_id or self.env.company).partner_id
            event.ilri_venue_warning = _(
                "The venue is your company's own address (%s). Tickets print the venue: pick the place "
                "where the party happens.", company_partner.name) \
                if event.address_id and event.address_id == company_partner else False

    @api.onchange('address_id')
    def _onchange_ilri_venue(self):
        if self.ilri_venue_warning:
            return {'warning': {'title': _("Is this the venue?"), 'message': self.ilri_venue_warning}}

    @api.constrains('date_begin', 'date_end')
    def _check_ilri_end_after_start(self):
        for event in self:
            if event.date_begin and event.date_end and event.date_end <= event.date_begin:
                raise ValidationError(_("The event must end after it starts (%s).", event.name))

    @api.constrains('ilri_voucher_layout', 'ilri_drinks_voucher_mode', 'ilri_drinks_allowance',
                    'ilri_drink_allowance_ids')
    def _check_ilri_per_drink_vouchers(self):
        for event in self:
            if event.ilri_voucher_layout != 'separate' or event.ilri_drinks_voucher_mode != 'per_drink':
                continue
            most = max([event.ilri_drinks_allowance] + event.ilri_drink_allowance_ids.mapped('drinks'))
            if most > MAX_DRINK_VOUCHERS:
                raise ValidationError(_(
                    "One voucher per drink fits at most %(max)s drinks on the ticket page, but %(event)s "
                    "allows %(most)s. Use one drinks voucher scanned once per drink instead.",
                    max=MAX_DRINK_VOUCHERS, event=event.name, most=most,
                ))

    def action_ilri_load_beverages(self):
        """Add a drinks line for each beverage preference among the attendees that has none yet."""
        from ..models.event_registration import DRINK_PREFERENCES
        labels = dict(DRINK_PREFERENCES)
        for event in self:
            preferences = {
                labels[pref]
                for pref in event.registration_ids.filtered(lambda r: r.state != 'cancel').mapped('drink_preference')
                if pref
            }
            covered = {p for p in preferences if any(l._matches(p) for l in event.ilri_drink_allowance_ids)}
            event.ilri_drink_allowance_ids = [
                (0, 0, {'beverage': pref, 'drinks': event.ilri_drinks_allowance})
                for pref in sorted(preferences - covered)
            ]

    @api.model
    def ilri_dashboard_events(self):
        """Events for the dashboard selector, and the one to show first:
        the ongoing event, else the next upcoming one, else the most recent."""
        events = self.search([], order='date_begin desc', limit=50)
        now = fields.Datetime.now()
        ongoing = events.filtered(lambda e: e.date_begin and e.date_end and e.date_begin <= now <= e.date_end)
        upcoming = events.filtered(lambda e: e.date_begin and e.date_begin > now).sorted('date_begin')
        default = (ongoing or upcoming or events)[:1]
        return {
            'events': [{
                'id': event.id,
                'name': event.name,
                'date': format_datetime(self.env, event.date_begin, tz=event._ilri_tz(),
                                        dt_format='EEE, d MMM y') if event.date_begin else '',
            } for event in events],
            'default_id': default.id or False,
        }

    def write(self, vals):
        if ALLOWANCE_FIELDS & set(vals) and not self.env.su \
                and not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can change meal and drink allowances and voucher settings."))
        if 'ilri_dessert_mode' in vals:
            for event in self:
                if event.ilri_dessert_mode != vals['ilri_dessert_mode'] and event._ilri_meals_served():
                    raise UserError(_("Meals have already been served. Change the dessert mode before the event."))
        # ticket types that still follow the event's allowance keep following it
        follow = {}
        for name, ticket_field in (('ilri_meal_allowance', 'ilri_meal_allowance'),
                                   ('ilri_drinks_allowance', 'ilri_drink_allowance')):
            if name in vals:
                for event in self:
                    follow.setdefault(ticket_field, self.env['event.event.ticket'])
                    follow[ticket_field] |= event.event_ticket_ids.filtered(lambda t: t[ticket_field] == event[name])
        # scanner PINs that still expire on the event's default (the day after it ends) follow a new end date;
        # an expiry set by hand stays
        old_expiry = {event.id: event._ilri_pin_expiry() for event in self} if 'date_end' in vals else {}
        result = super().write(vals)
        for event in self.filtered(lambda e: e.id in old_expiry):
            new_expiry = event._ilri_pin_expiry()
            if new_expiry and new_expiry != old_expiry[event.id]:
                event.sudo().with_context(active_test=False).ilri_scanner_ids.filtered(
                    lambda s: not s.pin_expires_at or s.pin_expires_at == old_expiry[event.id]
                ).write({'pin_expires_at': new_expiry})
        for ticket_field, tickets in follow.items():
            new = vals['ilri_meal_allowance' if ticket_field == 'ilri_meal_allowance' else 'ilri_drinks_allowance']
            tickets.sudo().write({ticket_field: new})
        if vals.get('ilri_dessert_mode') == 'separate':
            self._ilri_ensure_dessert_station()
        return result

    # ------------------------------------------------------------
    # Dashboard
    # ------------------------------------------------------------

    @api.model
    def get_voucher_dashboard(self, event_id=None):
        """Everything the event dashboard shows, in one call. Times are in the event's time zone."""
        user = self.env.user
        can_open = user.has_group('ilri_event_voucher.group_ilri_viewer')
        if not can_open and not user.has_group('ilri_event_voucher.group_ilri_service_provider'):
            raise AccessError(_("Only event staff can open the event dashboard."))
        # service providers read no events themselves: the dashboard figures are computed as superuser
        selector = self.sudo().ilri_dashboard_events()
        event = self.sudo().browse(event_id or self.sudo()._ilri_current_event().id or selector['default_id']).exists()
        if event:
            event._ilri_remember()   # the Show menu (presenter, big screen) opens the event shown here
        data = {'events': selector['events'], 'event': False,
                'is_manager': user.has_group('event.group_event_manager'),
                'is_event_user': user.has_group('event.group_event_user'),
                # dashboard only (service providers): no buttons, no links to attendees or scans
                'can_open': can_open,
                'can_act': user.has_group('event.group_event_registration_desk')}
        if event:
            data.update(event.sudo()._ilri_dashboard())
        return data

    def _ilri_dashboard(self):
        self.ensure_one()
        tz = pytz.timezone(self._ilri_tz())
        now = fields.Datetime.now()

        def local(dt):
            return pytz.utc.localize(dt).astimezone(tz)

        def full_date(dt):
            return format_datetime(self.env, dt, tz=tz.zone, dt_format='EEE, d MMM y') if dt else ''

        def clock(dt, pattern='HH:mm'):
            return format_datetime(self.env, dt, tz=tz.zone, dt_format=pattern) if dt else ''

        Registration = self.env['event.registration']
        by_state = dict(Registration._read_group([('event_id', '=', self.id)], ['state'], ['__count']))
        attendees = Registration.search([('event_id', '=', self.id), ('state', 'in', ('open', 'done'))], order='id')
        scans = self.env['ilri.voucher.redemption'].search([('event_id', '=', self.id)], order='redeemed_at, id')
        valid = scans.filtered(lambda r: r.state == 'valid')

        # hero
        words = (self.name or '').split()
        if len(words) >= 3:
            name_parts = [' '.join(words[:1]), ' '.join(words[1:-1]), ' '.join(words[-1:])]
        else:
            name_parts = [words[0] if words else '', ' '.join(words[1:]), '']
        if self.date_end and now > self.date_end:
            phase, days = 'ended', 0
        elif self.date_begin and (now >= self.date_begin or local(now).date() == local(self.date_begin).date()):
            phase, days = 'live', 0
        else:
            phase = 'upcoming'
            days = (local(self.date_begin).date() - local(now).date()).days if self.date_begin else 0
        address = self.address_id
        venue = ', '.join(part for part in (address.name, address.city) if part) if address else ''

        # KPIs
        registered = len(attendees)
        kpi = {
            'registered': registered,
            'seats': self.seats_max if self.seats_limited else 0,
            'comps': len(attendees.filtered('is_comp')),
            'unconfirmed': by_state.get('draft', 0),
            'cancelled': by_state.get('cancel', 0),
            'checked_in': by_state.get('done', 0),
            'meals_served': sum(attendees.mapped('meal_count')),
            'meals_allowed': sum(attendees.mapped('meal_allowance')),
            'meals_comp': sum(attendees.mapped('comp_extra_meals')),
            'dessert_mode': self.ilri_dessert_mode or 'none',
            'desserts_served': sum(attendees.mapped('dessert_count')),
            'desserts_allowed': sum(attendees.mapped('dessert_allowance')),
            'drinks_served': sum(attendees.mapped('drinks_count')),
            'drinks_allowed': sum(attendees.mapped('drinks_allowance')),
            'drinks_comp': sum(attendees.mapped('comp_extra_drinks')),
            'rejected': len(scans) - len(valid),
        }

        # redemption chart: valid meal and drink scans
        redemptions = [(local(scan.redeemed_at), {'meal': 'Meal', 'dessert': 'Dessert'}.get(scan._ilri_item(), 'Drinks'),
                        scan.registration_id.name, scan.quantity or 1)
                       for scan in valid if scan.kind in ('meal', 'drinks')]

        # latest scans, all results
        latest = [{
            'id': scan.id,
            'time': clock(scan.redeemed_at, 'HH:mm:ss'),
            'attendee': scan.registration_id.name or scan.scanned_code or '-',
            'kind': scan._ilri_item() or '',
            'kind_label': scan._ilri_voucher_label() if scan.kind else '?',
            'station': scan.station_id.name or '',
            'user': scan.staff_name,
            'state': scan.state,
            'reason': dict(scan._fields['reject_reason'].selection).get(scan.reject_reason, ''),
        } for scan in scans.sorted(lambda r: (r.redeemed_at, r.id), reverse=True)[:10]]

        return {
            'event': {
                'id': self.id,
                'name': self.name,
                'name_parts': name_parts,
                'date': full_date(self.date_begin),
                'start': clock(self.date_begin, 'h:mm a'),
                'venue': venue,
                'dress_code': self.ilri_dress_code or '',
                'tz': tz.zone,
                'phase': phase,
                'days': days,
            },
            'now': clock(now),
            'kpi': kpi,
            'redemption_series': self._ilri_redemption_series(redemptions),
            'latest': latest,
            'staff': self._ilri_staff_rows(scans, now, local, clock),
            'catering': self._ilri_catering(attendees, valid),
            'registrations': self._ilri_registrations_per_day(attendees, local),
        }

    def _ilri_staff_rows(self, scans, now, local, clock):
        """One row per scanner and station: valid meals/drinks/check-ins, rejects, and scans per 30 min."""
        rows = {}
        for scan in scans:
            if scan.state in ('undo', 'reversed'):
                continue
            # staff who signed in with a PIN are their scanner record; others their Odoo user
            who = ('s', scan.scanner_id.id) if scan.scanner_id else ('u', scan.user_id.id)
            key = (who, scan.station_id.id)
            name = scan.staff_name or '?'
            row = rows.setdefault(key, {
                'key': '%s%s-%s' % (who[0], who[1], scan.station_id.id),
                'user_id': scan.user_id.id if not scan.scanner_id else False,
                'scanner_id': scan.scanner_id.id or False,
                'user': name,
                'initials': ''.join(part[0] for part in name.split()[:2]).upper(),
                'station': scan.station_id.name or _('No station'),
                'station_type': scan.station_id.station_type or 'roaming',
                'meals': 0, 'desserts': 0, 'drinks': 0, 'drink_scans': 0, 'checkins': 0, 'rejected': 0, 'last': None, 'times': [],
                'source_counts': {},
            })
            if scan.scan_source:
                row['source_counts'][scan.scan_source] = row['source_counts'].get(scan.scan_source, 0) + 1
            if scan.state != 'valid':
                row['rejected'] += 1
            else:
                units = (scan.quantity or 1) if scan.kind == 'drinks' else 1
                row[{'meal': 'meals', 'dessert': 'desserts', 'drinks': 'drinks',
                     'checkin': 'checkins'}.get(scan._ilri_item(), 'meals')] += units
                row['drink_scans'] += scan.kind == 'drinks'
                row['times'].extend([scan.redeemed_at] * units)
            row['last'] = max(row['last'] or scan.redeemed_at, scan.redeemed_at)
        if not rows:
            return {'rows': [], 'max': 0, 'buckets': []}

        last_scan = max(row['last'] for row in rows.values())
        end = local(last_scan).replace(minute=0 if local(last_scan).minute < 30 else 30, second=0, microsecond=0) \
            + STAFF_BUCKET
        start = end - STAFF_BUCKET * STAFF_BUCKETS
        order = {'gate': 0, 'bar': 1, 'food': 2, 'roaming': 3}
        result = []
        for row in rows.values():
            counts = [0] * STAFF_BUCKETS
            for when in row.pop('times'):
                index = int((local(when) - start) / STAFF_BUCKET)
                if 0 <= index < STAFF_BUCKETS:
                    counts[index] += 1
            source_counts = row.pop('source_counts')
            row.update({
                'sources': ' · '.join('%s %s' % (SOURCE_SHORT.get(key, key), count) for key, count in
                                      sorted(source_counts.items(), key=lambda item: -item[1])),
                'total': row['meals'] + row['desserts'] + row['drinks'] + row['checkins'],
                'drinks_per_scan': round(row['drinks'] / row['drink_scans'], 1) if row['drink_scans'] else 0,
                'spark': counts,
                'last_time': clock(row['last']),
                'recent': now - row['last'] <= RECENT,
            })
            row.pop('last')
            result.append(row)
        result.sort(key=lambda r: (order.get(r['station_type'], 9), r['station'], -r['total'], r['user']))
        return {
            'rows': result,
            'max': max([r['meals'] + r['desserts'] + r['drinks'] for r in result] + [1]),
            'buckets': [(start + STAFF_BUCKET * i).strftime('%H:%M') for i in range(STAFF_BUCKETS)],
        }

    def _ilri_catering(self, attendees, valid=None):
        """Guests per meal and per drink choice: every option, in the form's order, then 'Not specified';
        drinks served per beverage (counted by quantity) and guests who changed their drink at the bar."""
        def counts(field):
            counter = Counter(attendees.mapped(field))
            kind = 'meal' if field == 'meal_preference' else 'drink'
            options = self._ilri_options(kind)
            labels = self._ilri_option_labels(kind)
            options += [(code, labels.get(code, code)) for code in counter
                        if code and code not in dict(options)]
            rows = [{'name': label, 'count': counter.get(key, 0), 'muted': False} for key, label in options]
            missing = counter.get(False, 0)
            if missing:
                rows.append({'name': self.env._('Not specified'), 'count': missing, 'muted': True})
            return rows

        missing = attendees.filtered('ilri_preferences_missing')
        if valid is None:
            valid = attendees.ilri_redemption_ids.filtered(lambda r: r.state == 'valid')
        drink_scans = valid.filtered(lambda r: r.kind == 'drinks')
        served = Counter()
        for scan in drink_scans:
            served[scan.beverage or False] += scan.quantity or 1
        labels = dict(self.env['ilri.voucher.redemption']._fields['beverage']._description_selection(self.env))
        served_rows = [{'key': key, 'name': labels[key], 'count': served.get(key, 0), 'muted': False}
                       for key in ('juice_soda', 'beer', 'wine') if key in labels]
        if served.get(False):
            served_rows.append({'key': False, 'name': self.env._('Not recorded'), 'count': served[False], 'muted': True})
        return {
            'meal': counts('meal_preference'),
            'drink': counts('drink_preference'),
            'drinks_served': served_rows,
            'drinks_served_total': sum(served.values()),
            'drink_changed': len(attendees.filtered('drink_choice_changed')),
            'drink_locked': len(attendees.filtered('drink_choice_locked')),
            'missing': len(missing),
            'missing_with_email': len(missing.filtered('email')),
            'food': self._ilri_food_plan(attendees),
        }

    def _ilri_food_plan(self, attendees):
        """Plates and desserts to plan (desserts plus the event's buffer %) and served so far."""
        self.ensure_one()
        plates = sum(attendees.mapped('meal_allowance'))
        desserts = sum(attendees.mapped('dessert_allowance'))
        buffer = max(0, self.ilri_dessert_buffer or 0)
        return {
            'mode': self.ilri_dessert_mode or 'none',
            'plates_planned': plates,
            'plates_served': sum(attendees.mapped('meal_count')),
            'desserts_needed': desserts,
            'dessert_buffer': buffer if desserts else 0,
            'desserts_planned': desserts + (-(-desserts * buffer // 100) if desserts else 0),   # rounded up
            'desserts_served': sum(attendees.mapped('dessert_count')),
        }

    def _ilri_registrations_per_day(self, attendees, local):
        days = {}
        for attendee in attendees:
            day = local(attendee.create_date).date()
            row = days.setdefault(day, {'count': 0, 'imported': 0})
            row['count'] += 1
            row['imported'] += attendee.ilri_imported
        return [{
            'label': format_date(self.env, day, date_format='EEE, d MMM'),
            'date': format_date(self.env, day, date_format='EEE, d MMM y'),
            'count': row['count'],
            'imported': row['imported'],
        } for day, row in sorted(days.items())]

    def action_ilri_send_preference_reminder(self):
        """Email the preference reminder to confirmed attendees who have not picked a meal or a drink."""
        self.ensure_one()
        if not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can send reminders."))
        missing = self.registration_ids.filtered(
            lambda a: a.state in ('open', 'done') and a.ilri_preferences_missing)
        with_email = missing.filtered('email')
        template = self.env.ref('ilri_event_voucher.mail_template_ilri_preference_reminder')
        for attendee in with_email:
            template.send_mail(attendee.id)
        if with_email:
            self.env.ref('mail.ir_cron_mail_scheduler_action')._trigger()
        message = _("Reminder sent to %(sent)s guest(s).", sent=len(with_email))
        if len(missing) > len(with_email):
            message += ' ' + _("%(n)s have no email address: ask them in person.", n=len(missing) - len(with_email))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'message': message, 'type': 'success' if with_email else 'warning', 'sticky': False},
        }

    @api.model
    def _ilri_redemption_series(self, redemptions):
        """Cumulative meal/drinks redemptions in 15-minute steps (hourly if the span is long)."""
        if not redemptions:
            return {'labels': [], 'meal': [], 'dessert': [], 'drinks': []}
        first, last = redemptions[0][0], redemptions[-1][0]
        step = timedelta(minutes=15)
        if (last - first) / step > MAX_BUCKETS:
            step = timedelta(hours=1)
        start = first.replace(minute=first.minute - first.minute % 15 if step.seconds == 900 else 0,
                              second=0, microsecond=0)
        multi_day = first.date() != last.date()
        labels, meal_series, dessert_series, drinks_series = [], [], [], []
        index, meal, dessert, drinks = 0, 0, 0, 0
        bucket_end = start + step
        while True:
            while index < len(redemptions) and redemptions[index][0] < bucket_end:
                count = redemptions[index][3] if len(redemptions[index]) > 3 else 1
                meal += count if redemptions[index][1] == 'Meal' else 0
                dessert += count if redemptions[index][1] == 'Dessert' else 0
                drinks += count if redemptions[index][1] == 'Drinks' else 0
                index += 1
            labels.append(bucket_end.strftime('%a %H:%M' if multi_day else '%H:%M'))
            meal_series.append(meal)
            dessert_series.append(dessert)
            drinks_series.append(drinks)
            if index >= len(redemptions):
                break
            bucket_end += step
        return {'labels': labels, 'meal': meal_series, 'dessert': dessert_series, 'drinks': drinks_series}
