import base64
import re
from urllib.parse import quote as url_quote

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import email_normalize, format_date, format_datetime
from odoo.tools.image import image_data_uri

MAX_VOUCHER_CARDS = 9   # what fits on the A4 ticket page (3 rows of 3)

COMP_CATEGORIES = [
    ('guest_vip', 'Guest / VIP'),
    ('vendor', 'Vendor'),
    ('performer', 'Performer'),
    ('staff', 'Staff'),
    ('other', 'Other'),
]


MEAL_PREFERENCES = [
    ('non_veg', 'Non-vegetarian'),
    ('veg', 'Vegetarian'),
]
DRINK_PREFERENCES = [
    ('juice_soda', 'Juice / Soda'),
    ('wine', 'Wine'),
    ('beer', 'Beer'),
]


def _letters(value):
    return re.sub(r'[^a-z]', '', (value or '').lower())


def ilri_parse_meal(value):
    """'veg', 'Vegetarian', 'non-veg', 'Non vegetarian', 'Non-vegeterian' (sic), 'meat'... -> key or False."""
    if value in dict(MEAL_PREFERENCES):
        return value
    text = _letters(value)
    if not text or text in ('none', 'na', 'nil', 'no', 'nopreference', 'notspecified', 'any'):
        return False
    if text.startswith('nonveg') or text in ('meat', 'nonveg', 'omnivore', 'regular', 'normal', 'any'):
        return 'non_veg'
    if text.startswith('veg'):
        return 'veg'
    return False


def ilri_parse_drink(value):
    """'Juice/Soda', 'juice', 'soda', 'soft drinks', 'Wine', 'Beer'... -> key or False."""
    if value in dict(DRINK_PREFERENCES):
        return value
    text = _letters(value)
    if not text:
        return False
    if any(word in text for word in ('juice', 'soda', 'soft', 'water', 'nonalcoholic')):
        return 'juice_soda'
    if 'wine' in text:
        return 'wine'
    if 'beer' in text or 'lager' in text:
        return 'beer'
    return False


class IlriStationRequired(UserError):
    """A combined MEAL+DRINKS voucher was scanned without saying which to redeem."""

    def __init__(self, message, registration):
        super().__init__(message)
        self.registration = registration


class EventRegistration(models.Model):
    _inherit = 'event.registration'

    # Kept in the database, no longer shown: the attendee screens ask for four details only
    # (name, email, meal and drink preference).
    department = fields.Char('Program/Department', index='btree_not_null')
    dietary_preference = fields.Char('Dietary Preference (text)',
                                     help="Free text from earlier imports; see Dietary Preference.")
    beverage_preference = fields.Char('Beverage Preference (text)',
                                      help="Free text from earlier imports; see Beverage Preference.")

    meal_preference = fields.Selection(selection='_ilri_meal_selection', string='Dietary Preference', index=True,
                                       help="Empty means not specified yet.")
    drink_preference = fields.Selection(selection='_ilri_drink_selection', string='Beverage Preference', index=True,
                                        help="Empty means not specified yet. Sets the drinks allowance "
                                             "(see the event's drinks per beverage table).")
    ilri_preferences_missing = fields.Boolean('Preferences Not Specified', compute='_compute_ilri_preferences_missing',
                                              store=True)
    ilri_duplicate_registration_id = fields.Many2one('event.registration', 'Already Registered As',
                                                     compute='_compute_ilri_register_checks')
    ilri_duplicate_note = fields.Html('Already Registered', compute='_compute_ilri_register_checks', sanitize=False)
    ilri_email_error = fields.Char('Email Problem', compute='_compute_ilri_register_checks')
    ilri_register_note = fields.Char('Vouchers', compute='_compute_ilri_register_note')
    ilri_option_data = fields.Json('Catering Options', compute='_compute_ilri_option_data')
    ilri_event_caption = fields.Char('Event Caption', compute='_compute_ilri_event_caption')
    ilri_require_email = fields.Boolean(related='event_id.ilri_require_email')
    ilri_require_meal = fields.Boolean(related='event_id.ilri_require_meal')
    ilri_require_drink = fields.Boolean(related='event_id.ilri_require_drink')

    # Where the guest is (attendee list and detail view); recomputed from the scans
    attendee_status = fields.Selection([
        ('not_arrived', 'Not arrived'),
        ('checked_in', 'Checked in'),
        ('partly_used', 'Partly used'),
        ('all_used', 'All used'),
        ('cancelled', 'Cancelled'),
    ], 'Attendee Status', compute='_compute_redemptions', store=True, index=True)
    checkin_datetime = fields.Datetime('Checked In At', compute='_compute_redemptions', store=True)
    checkin_station_id = fields.Many2one('ilri.voucher.station', 'Check-in Station', compute='_compute_redemptions',
                                         store=True)
    checkin_by = fields.Many2one('res.users', 'Checked In By', compute='_compute_redemptions', store=True)
    meals_left = fields.Integer('Meals Left', compute='_compute_redemptions', store=True)
    last_activity_datetime = fields.Datetime('Last Activity', compute='_compute_redemptions', store=True)
    last_activity_label = fields.Char('Last Activity Label', compute='_compute_redemptions', store=True)
    ticket_email_state = fields.Selection([
        ('not_sent', 'Not sent'),
        ('sent', 'Ticket emailed'),
        ('opened', 'Opened'),
        ('bounced', 'Bounced'),
    ], 'Ticket Email', default='not_sent', copy=False, readonly=True)
    ticket_sent_at = fields.Datetime('Ticket Sent At', copy=False, readonly=True)
    ilri_cancelled_at = fields.Datetime('Cancelled At', copy=False, readonly=True)
    ilri_cancelled_by = fields.Many2one('res.users', 'Cancelled By', copy=False, readonly=True)
    ilri_source = fields.Selection([
        ('dialog', 'Register attendee dialog'),
        ('import', 'Attendee import'),
        ('website', 'Website'),
        ('comp', 'Comp vouchers'),
    ], 'Registered Through', copy=False, readonly=True)
    ilri_imported = fields.Boolean('Imported', readonly=True, copy=False,
                                   help="Created by the attendee import (CSV/Excel).")

    # Complimentary vouchers (see ilri.voucher.comp.batch)
    is_comp = fields.Boolean('Complimentary', readonly=True, copy=False, index=True)
    ilri_allowance_fixed = fields.Boolean(
        'Allowance Override', copy=False,
        help="This attendee keeps the meals and drinks below whatever the event's allowance becomes.")
    ilri_fixed_meals = fields.Integer('Fixed Meals', copy=False)
    ilri_fixed_drinks = fields.Integer('Fixed Drinks', copy=False)
    comp_category = fields.Selection(COMP_CATEGORIES, 'Comp Category', readonly=True, copy=False)
    comp_batch_id = fields.Many2one('ilri.voucher.comp.batch', 'Comp Batch', readonly=True, copy=False,
                                    index='btree_not_null', ondelete='set null')
    comp_approved_by = fields.Many2one('res.users', 'Comp Approved By', readonly=True, copy=False)
    comp_note = fields.Text('Comp Note', readonly=True, copy=False)
    comp_extra_meals = fields.Integer('Comp Meals', readonly=True, copy=False,
                                      help="Complimentary meals: the whole allowance of a comp guest, "
                                           "or extra meals given to a regular attendee.")
    comp_extra_drinks = fields.Integer('Comp Drinks', readonly=True, copy=False,
                                       help="Complimentary drinks: the whole allowance of a comp guest, "
                                            "or extra drinks given to a regular attendee.")

    # Every scan is a row in ilri.voucher.redemption; the figures below count the valid ones.
    ilri_redemption_ids = fields.One2many('ilri.voucher.redemption', 'registration_id', 'Voucher Scans')
    # The beverage chosen at the first drink: it applies to every drink and cannot be changed afterwards
    # (only undoing drink 1 within the undo window clears it). drink_preference stays as registered.
    drink_choice = fields.Selection(DRINK_PREFERENCES, 'Drink Choice', readonly=True, copy=False)
    drink_choice_locked = fields.Boolean('Drink Choice Locked', readonly=True, copy=False, index=True)
    drink_choice_at = fields.Datetime('Drink Chosen At', readonly=True, copy=False)
    drink_choice_by = fields.Char('Drink Chosen With', readonly=True, copy=False,
                                  help="The scanning staff member who served the first drink.")
    drink_choice_station_id = fields.Many2one('ilri.voucher.station', 'Drink Chosen At Station', readonly=True,
                                              copy=False, ondelete='set null')
    drink_choice_changed = fields.Boolean('Changed From Registration', readonly=True, copy=False, index=True,
                                          help="The beverage chosen at the first drink differs from the "
                                               "registered preference.")
    ilri_qr_src = fields.Char('QR Image URL', compute='_compute_ilri_qr',
                              help="The admission QR (a /v/ link) as an image URL, for emails.")
    ilri_qr_token = fields.Char('QR Short Code', compute='_compute_ilri_qr')
    ilri_qr_ticket_sent = fields.Boolean(
        'Has Link QR Ticket', default=True, copy=False,
        help="Off for attendees whose last ticket still carries the old plain QR codes: resend it so phone "
             "cameras can scan it.")
    ilri_token_ids = fields.One2many('ilri.voucher.token', 'registration_id', 'QR Codes',
                                     domain=[('active', '=', True)])
    meal_allowance = fields.Integer(
        'Meals Allowed', compute='_compute_allowances', store=True,
        help="The event's meals per attendee (none for comp guests), plus complimentary meals.")
    drinks_allowance = fields.Integer(
        'Drinks Allowed', compute='_compute_allowances', store=True,
        help="From the event's drinks per beverage table, matched on the beverage preference "
             "(none for comp guests), plus complimentary drinks.")
    dessert_allowance = fields.Integer(
        'Desserts Allowed', compute='_compute_allowances', store=True,
        help="One dessert with each meal, unless the event's dessert mode is 'No dessert'.")
    meal_count = fields.Integer('Meals Used', compute='_compute_redemptions', store=True,
                                help="Plates served (a meal served with its dessert counts once).")
    dessert_count = fields.Integer('Desserts Used', compute='_compute_redemptions', store=True)
    plate_used = fields.Boolean('Plate Served', compute='_compute_redemptions', store=True)
    plate_used_at = fields.Datetime('Plate Served At', compute='_compute_redemptions', store=True)
    dessert_used = fields.Boolean('Dessert Served', compute='_compute_redemptions', store=True)
    dessert_used_at = fields.Datetime('Dessert Served At', compute='_compute_redemptions', store=True)
    drinks_count = fields.Integer('Drinks Used', compute='_compute_redemptions', store=True)
    drinks_remaining = fields.Integer('Drinks Left', compute='_compute_redemptions', store=True)
    meal_redeemed = fields.Boolean('Meal Redeemed', compute='_compute_redemptions', store=True)
    meal_redeemed_at = fields.Datetime('Meal Redeemed At', compute='_compute_redemptions', store=True)
    drinks_redeemed = fields.Boolean('Drinks Redeemed', compute='_compute_redemptions', store=True,
                                     help="At least one drink was redeemed.")
    drinks_redeemed_at = fields.Datetime('Last Drink At', compute='_compute_redemptions', store=True)
    meals_progress = fields.Char('Meals', compute='_compute_progress')
    drinks_progress = fields.Char('Drinks', compute='_compute_progress')
    desserts_progress = fields.Char('Desserts', compute='_compute_progress')
    redemption_status = fields.Selection([
        ('none', 'Nothing redeemed'),
        ('partial', 'Partly redeemed'),
        ('done', 'All redeemed'),
    ], 'Redemption', compute='_compute_redemptions', store=True)

    @api.model
    def _ilri_meal_selection(self):
        return self.env['ilri.catering.option']._ilri_selection('meal')

    @api.model
    def _ilri_drink_selection(self):
        return self.env['ilri.catering.option']._ilri_selection('drink')

    def _ilri_option_label(self, kind):
        self.ensure_one()
        code = self.meal_preference if kind == 'meal' else self.drink_preference
        if not code:
            return ''
        return self.event_id._ilri_option_labels(kind).get(code) \
            or dict(self._fields['meal_preference' if kind == 'meal' else 'drink_preference']
                    ._description_selection(self.env)).get(code, code)

    def _ilri_meal_label(self):
        return self._ilri_option_label('meal')

    def _ilri_drink_label(self):
        return self._ilri_option_label('drink')

    def _ilri_everything_used(self):
        """Entry, meal and every drink used: TICKET FULLY USED."""
        self.ensure_one()
        return self.state == 'done' and self.meal_count >= self.meal_allowance \
            and self.dessert_count >= self.dessert_allowance and self.drinks_count >= self.drinks_allowance

    def _ilri_scan_items(self, event, current=None):
        """The per-item status the scanner shows: entry, meal and drinks in plain words."""
        from .voucher_redemption import drink_nouns
        self.ensure_one()
        Redemption = self.env['ilri.voucher.redemption']
        valid = self.sudo().ilri_redemption_ids.filtered(lambda r: r.state == 'valid')

        def last(kind):
            scan = valid.filtered(lambda r: r._ilri_is(kind))[:1]   # newest first
            return {'time': Redemption._ilri_when(scan.redeemed_at, event), 'station': scan.station_id.name or ''} \
                if scan else {'time': '', 'station': ''}

        options = self._fields['drink_choice']._description_selection(self.env)
        chosen = bool(self.drink_choice_locked and self.drink_choice) or self.drinks_count > 0
        key = self.drink_choice or (self.drink_preference if self.drinks_count else False)
        label = dict(options).get(key, '') if key else ''
        one, many = drink_nouns(key, label) if label else drink_nouns(False)
        per_type = [self._ilri_drinks_allowance_for(k) for k, _label in options] if not chosen else []
        return {
            'current': current or False,
            'entry': dict(last('checkin'), done=self.state == 'done'),
            'mode': event.ilri_dessert_mode or 'none',
            'meal': dict(last('plate'), total=self.meal_allowance, used=self.meal_count),
            'dessert': dict(last('dessert'), total=self.dessert_allowance, used=self.dessert_count,
                            where=self._ilri_dessert_where(event)),
            'drinks': {
                'total': self.drinks_allowance, 'used': self.drinks_count,
                'left': max(0, self.drinks_allowance - self.drinks_count),
                'chosen': chosen, 'one': one, 'many': many, 'label': label,
                'max': max(per_type) if per_type else self.drinks_allowance,
            },
        }

    @api.depends('event_id', 'meal_preference', 'drink_preference')
    def _compute_ilri_option_data(self):
        for registration in self:
            event = registration.event_id
            data = {}
            for kind, current in (('meal', registration.meal_preference), ('drink', registration.drink_preference)):
                options = event._ilri_options(kind) if event else []
                if current and current not in [code for code, _label in options]:
                    options.append((current, registration._ilri_option_label(kind)))
                data[kind] = options
            registration.ilri_option_data = data

    @api.depends('event_id.name', 'event_id.date_begin')
    def _compute_ilri_event_caption(self):
        for registration in self:
            registration.ilri_event_caption = registration.event_id._ilri_caption() if registration.event_id else ''

    @api.depends('meal_preference', 'drink_preference')
    def _compute_ilri_preferences_missing(self):
        for registration in self:
            registration.ilri_preferences_missing = not registration.meal_preference or not registration.drink_preference

    @api.depends('email', 'event_id')
    def _compute_ilri_register_checks(self):
        for registration in self:
            registration.ilri_email_error = False
            registration.ilri_duplicate_registration_id = False
            registration.ilri_duplicate_note = False
            email = (registration.email or '').strip()
            if not email:
                continue
            if not email_normalize(email) or not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
                registration.ilri_email_error = _("Enter a valid email, like name@cgiar.org.")
                continue
            duplicate = registration._ilri_find_duplicate()
            if duplicate:
                registration.ilri_duplicate_registration_id = duplicate
                registration.ilri_duplicate_note = registration._ilri_duplicate_html(duplicate)

    def _ilri_find_duplicate(self):
        """Another live registration of this event with the same email."""
        self.ensure_one()
        email = email_normalize(self.email or '')
        if not email or not self.event_id:
            return self.browse()
        candidates = self.sudo().search([
            ('event_id', '=', self.event_id.id), ('state', '!=', 'cancel'),
            ('email', '=ilike', (self.email or '').strip()),
            ('id', '!=', self._origin.id or 0),
        ], limit=5)
        return candidates.filtered(lambda r: email_normalize(r.email or '') == email)[:1]

    def _ilri_duplicate_html(self, duplicate):
        from markupsafe import Markup
        date = format_date(self.env, duplicate.create_date, date_format='d MMM y') if duplicate.create_date else ''
        return Markup(
            '<span class="ilri-inline-error"><i class="fa fa-times" aria-hidden="true"></i> {text} '
            '<a href="/odoo/action-ilri_event_voucher.action_ilri_attendees/{id}">{link}</a></span>'
        ).format(text=_("Already registered on %s.", date), id=duplicate.id, link=_("Open registration?"))

    @api.depends('meal_allowance', 'drinks_allowance', 'dessert_allowance')
    def _compute_ilri_register_note(self):
        for registration in self:
            meals, drinks = registration.meal_allowance, registration.drinks_allowance
            if registration.dessert_allowance:
                registration.ilri_register_note = _(
                    "Gets %(meals)s %(meal_word)s & dessert and %(drinks)s %(drink_word)s vouchers.",
                    meals=meals, meal_word=_('meal') if meals == 1 else _('meals'),
                    drinks=drinks, drink_word=_('drink') if drinks == 1 else _('drinks'))
                continue
            registration.ilri_register_note = _(
                "Gets %(meals)s %(meal_word)s and %(drinks)s %(drink_word)s vouchers.",
                meals=meals, meal_word=_('meal') if meals == 1 else _('meals'),
                drinks=drinks, drink_word=_('drink') if drinks == 1 else _('drinks'))

    @api.constrains('email', 'event_id', 'state')
    def _check_ilri_unique_email(self):
        for registration in self:
            if registration.state == 'cancel' or not registration.email \
                    or registration.event_id.ilri_duplicate_email_policy == 'warn':
                continue
            duplicate = registration._ilri_find_duplicate()
            if duplicate:
                raise ValidationError(_(
                    "%(email)s is already registered for %(event)s (%(name)s, %(date)s).",
                    email=registration.email, event=registration.event_id.name, name=duplicate.name,
                    date=format_date(self.env, duplicate.create_date, date_format='d MMM y')))

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        if self.env.context.get('ilri_register'):
            values.setdefault('ilri_source', 'dialog')
            if not values.get('event_id'):
                values['event_id'] = self.env['event.event'].ilri_dashboard_events()['default_id']
            event = self.env['event.event'].browse(values.get('event_id') or [])
            if event and 'event_ticket_id' in fields_list and not values.get('event_ticket_id'):
                values['event_ticket_id'] = event.event_ticket_ids[:1].id or False
            values.setdefault('state', 'open')
        return values

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            # earlier free-text values (or an import that still sends them) feed the selections
            if vals.get('dietary_preference') and not vals.get('meal_preference'):
                vals['meal_preference'] = ilri_parse_meal(vals['dietary_preference'])
            if vals.get('beverage_preference') and not vals.get('drink_preference'):
                vals['drink_preference'] = ilri_parse_drink(vals['beverage_preference'])
        registrations = super().create(vals_list)
        registrations._ilri_ensure_tokens()
        return registrations

    # ------------------------------------------------------------
    # QR tokens: every QR encodes <base url>/v/<token>
    # ------------------------------------------------------------

    def _ilri_ensure_tokens(self):
        """Admission, meal and drinks tokens for each attendee that lacks one."""
        Token = self.env['ilri.voucher.token'].sudo()
        existing = Token.search_read([('registration_id', 'in', self.ids), ('number', '=', 0)],
                                     ['registration_id', 'kind'])
        have = {(row['registration_id'][0], row['kind']) for row in existing}
        Token.create([{'registration_id': reg.id, 'kind': kind}
                      for reg in self for kind in ('admit', 'meal', 'drinks') if (reg.id, kind) not in have])

    def _compute_ilri_qr(self):
        for reg in self:
            token = reg._ilri_token('admit') if reg.id else False
            reg.ilri_qr_token = token.short_code if token else ''
            reg.ilri_qr_src = '/report/barcode/?barcode_type=QR&value=%s&width=240&height=240&quiet=0&barLevel=M' % \
                url_quote(token._ilri_url(), safe='') if token else ''

    @api.model
    def _ilri_patch_ticket_emails(self):
        """Point the QR image of the event emails at the /v/ link and print the short code under it.
        Idempotent: run on every module update."""
        templates = self.env['mail.template'].sudo().search([('model', '=', 'event.registration')])
        langs = [code for code, _name in self.env['res.lang'].get_installed()]
        pattern = re.compile(r'(<img[^>]*?t-attf-src=")/report/barcode/QR/\{\{\s*object\.barcode\s*\}\}[^"]*("[^>]*?/>)')
        short = ('<div style="font-family: monospace; font-size: 11px; letter-spacing: 1px; color: #6B6B6B; '
                 'text-align: center;"><t t-out="object.ilri_qr_token"/></div>')
        patched = self.env['mail.template']
        for template in templates:
            for lang in langs:
                body = template.with_context(lang=lang).body_html or ''
                new = pattern.sub(lambda m: m.group(1) + '{{ object.ilri_qr_src }}' + m.group(2) + short, str(body))
                if new != str(body):
                    template.with_context(lang=lang).write({'body_html': new})
                    patched |= template
        return patched

    def _ilri_token(self, kind, number=0):
        """The active token of this attendee for a voucher kind (made on first use for -ALL / per-drink)."""
        self.ensure_one()
        token = self.env['ilri.voucher.token'].sudo().search(
            [('registration_id', '=', self.id), ('kind', '=', kind), ('number', '=', number)], limit=1)
        if not token:
            token = token.create({'registration_id': self.id, 'kind': kind, 'number': number})
        return token

    def action_ilri_regenerate_tokens(self):
        """Revoke the attendee's QR codes and make new ones. Printed or emailed tickets stop working."""
        if not self.env.user.has_group('event.group_event_user'):
            raise UserError(_("Only event users can regenerate QR codes."))
        tokens = self.env['ilri.voucher.token'].sudo().search([('registration_id', 'in', self.ids)])
        kinds = [(t.registration_id.id, t.kind, t.number) for t in tokens]
        tokens.write({'active': False, 'revoked_at': fields.Datetime.now()})
        self.env['ilri.voucher.token'].sudo().create(
            [{'registration_id': reg_id, 'kind': kind, 'number': number} for reg_id, kind, number in set(kinds)])
        self._ilri_ensure_tokens()
        self.sudo().write({'ilri_qr_ticket_sent': False})
        for reg in self:
            reg.message_post(body=_("QR codes regenerated by %s. Earlier tickets no longer scan.", self.env.user.name))
        return True

    def write(self, vals):
        if vals.get('dietary_preference') and 'meal_preference' not in vals:
            vals = dict(vals, meal_preference=ilri_parse_meal(vals['dietary_preference']))
        if vals.get('beverage_preference') and 'drink_preference' not in vals:
            vals = dict(vals, drink_preference=ilri_parse_drink(vals['beverage_preference']))
        if vals.get('state') == 'cancel':
            vals = dict(vals, ilri_cancelled_at=fields.Datetime.now(), ilri_cancelled_by=self.env.uid)
        elif vals.get('state') in ('open', 'done', 'draft'):
            vals = dict(vals, ilri_cancelled_at=False, ilri_cancelled_by=False)
        return super().write(vals)

    # ------------------------------------------------------------
    # Register attendee dialog
    # ------------------------------------------------------------

    def _ilri_check_register(self):
        problems = []
        for registration in self:
            if not (registration.name or '').strip():
                problems.append(_("Full name is required."))
            event = registration.event_id
            if not (registration.email or '').strip():
                if event.ilri_require_email:
                    problems.append(_("Email is required: the ticket is sent there."))
            elif registration.ilri_email_error:
                problems.append(registration.ilri_email_error)
            if not registration.meal_preference and event.ilri_require_meal:
                problems.append(_("Choose a dietary preference."))
            if not registration.drink_preference and event.ilri_require_drink:
                problems.append(_("Choose a beverage preference."))
        if problems:
            raise ValidationError('\n'.join(problems))

    def _ilri_send_ticket(self):
        """Confirm and email the ticket + vouchers. Events with an 'after each registration' email
        send it on confirmation; others get the standard registration email here."""
        for registration in self:
            if registration.state == 'draft':
                registration.action_confirm()
            event = registration.event_id
            if not event.event_mail_ids.filtered(lambda m: m.interval_type == 'after_sub') and registration.email:
                template = self.env.ref('event.event_subscription', raise_if_not_found=False)
                if template:
                    template.sudo().send_mail(registration.id)

    def action_ilri_register_email(self):
        self._ilri_check_register()
        self._ilri_send_ticket()
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {
                'message': _("%(name)s registered. Ticket sent to %(email)s.", name=self.name, email=self.email),
                'type': 'info', 'sticky': False,
                'next': {'type': 'ir.actions.act_window_close'},
            },
        }

    def action_ilri_register_another(self):
        self._ilri_check_register()
        self._ilri_send_ticket()
        action = self.env['ir.actions.act_window']._for_xml_id('ilri_event_voucher.action_ilri_register_attendee')
        action['context'] = {'ilri_register': True, 'default_event_id': self.event_id.id,
                             'dialog_size': 'medium'}
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'message': _("%s registered", self.name), 'type': 'info', 'sticky': False, 'next': action},
        }

    @api.depends('is_comp', 'comp_extra_meals', 'comp_extra_drinks', 'drink_preference',
                 'drink_choice', 'drink_choice_locked', 'ilri_allowance_fixed', 'ilri_fixed_meals', 'ilri_fixed_drinks',
                 'event_id.ilri_meal_allowance', 'event_id.ilri_drinks_allowance', 'event_id.ilri_dessert_mode',
                 'event_id.ilri_drink_allowance_ids.beverage', 'event_id.ilri_drink_allowance_ids.drinks',
                 'event_id.ilri_drink_allowance_ids.sequence',
                 'event_ticket_id.ilri_meal_allowance', 'event_ticket_id.ilri_drink_allowance')
    def _compute_allowances(self):
        for registration in self:
            if registration.ilri_allowance_fixed:   # manual override: kept whatever the event says
                registration.meal_allowance = registration.ilri_fixed_meals
                registration.drinks_allowance = registration.ilri_fixed_drinks
                registration._ilri_set_dessert_allowance()
                continue
            event = registration.event_id
            ticket = registration.event_ticket_id
            # complimentary guests are served like everyone else: the event's meal(s) and drinks
            base_meals = event.ilri_meal_allowance
            # a ticket type with its own allowance (different from the event's) wins
            if ticket and ticket.ilri_meal_allowance != event.ilri_meal_allowance:
                base_meals = ticket.ilri_meal_allowance
            registration.meal_allowance = base_meals + registration.comp_extra_meals
            # the drink chosen at the bar counts once locked: "Wine: 1" holds for a guest registered for beer
            registration.drinks_allowance = registration._ilri_drinks_allowance_for(
                registration.drink_choice if registration.drink_choice_locked else registration.drink_preference)
            registration._ilri_set_dessert_allowance()

    def _ilri_drinks_allowance_for(self, beverage):
        """Drinks this attendee may have when drinking `beverage` (the event's per-beverage lines)."""
        self.ensure_one()
        if self.ilri_allowance_fixed:
            return self.ilri_fixed_drinks
        event, ticket = self.event_id, self.event_ticket_id
        base = event._ilri_drinks_for(beverage)   # comps too: same drinks as everyone
        if ticket and ticket.ilri_drink_allowance != event.ilri_drinks_allowance:
            base = ticket.ilri_drink_allowance
        return base + self.comp_extra_drinks

    def _ilri_set_dessert_allowance(self):
        """One dessert with each meal (comps and manual overrides too), none in the 'No dessert' mode."""
        for registration in self:
            registration.dessert_allowance = registration.meal_allowance \
                if registration.event_id.ilri_dessert_mode in ('separate', 'with_plate') else 0

    def _ilri_dessert_where(self, event):
        """'the dessert table' when a station serves dessert only, else 'the food counter'."""
        stations = self.env['ilri.voucher.station'].sudo().search(
            [('station_type', '=', 'food'), ('serves', '=', 'dessert'), ('active', '=', True),
             ('event_id', 'in', [False, event.id])], limit=1)
        return _("the dessert table") if stations else _("the food counter")

    @api.depends('ilri_redemption_ids.kind', 'ilri_redemption_ids.part', 'ilri_redemption_ids.state',
                 'ilri_redemption_ids.redeemed_at',
                 'ilri_redemption_ids.quantity',
                 'meal_allowance', 'drinks_allowance', 'dessert_allowance', 'state', 'date_closed', 'ticket_sent_at',
                 'ilri_cancelled_at', 'create_date')
    def _compute_redemptions(self):
        for registration in self:
            valid = registration.ilri_redemption_ids.filtered(lambda r: r.state == 'valid')
            checkins = valid.filtered(lambda r: r.kind == 'checkin').sorted('redeemed_at')
            first = checkins[:1]
            registration.checkin_datetime = first.redeemed_at or (
                registration.date_closed if registration.state == 'done' else False)
            registration.checkin_station_id = first.station_id
            registration.checkin_by = first.user_id
            meals = valid.filtered(lambda r: r._ilri_is('plate'))      # plates (and plate + dessert)
            desserts = valid.filtered(lambda r: r._ilri_is('dessert'))  # desserts (and plate + dessert)
            drinks = valid.filtered(lambda r: r.kind == 'drinks')
            registration.dessert_count = len(desserts)
            registration.plate_used = bool(meals) and len(meals) >= registration.meal_allowance
            registration.plate_used_at = max(meals.mapped('redeemed_at')) if meals else False
            registration.dessert_used = bool(desserts) and len(desserts) >= registration.dessert_allowance
            registration.dessert_used_at = max(desserts.mapped('redeemed_at')) if desserts else False
            served = sum(scan.quantity or 1 for scan in drinks)   # one scan can serve several drinks
            registration.meal_count = len(meals)
            registration.drinks_count = served
            registration.drinks_remaining = max(0, registration.drinks_allowance - served)
            registration.meal_redeemed = bool(meals)
            registration.meal_redeemed_at = min(meals.mapped('redeemed_at')) if meals else False
            registration.drinks_redeemed = bool(drinks)
            registration.drinks_redeemed_at = max(drinks.mapped('redeemed_at')) if drinks else False
            registration.meals_left = max(0, registration.meal_allowance - len(meals))
            used_up = len(meals) >= registration.meal_allowance and len(drinks) >= registration.drinks_allowance \
                and len(desserts) >= registration.dessert_allowance
            if not meals and not drinks and not desserts:
                registration.redemption_status = 'none'
            elif used_up:
                registration.redemption_status = 'done'
            else:
                registration.redemption_status = 'partial'

            if registration.state == 'cancel':
                status = 'cancelled'
            elif (meals or drinks or desserts) and used_up:
                status = 'all_used'
            elif meals or drinks or desserts:
                status = 'partly_used'
            elif registration.state == 'done' or checkins:
                status = 'checked_in'
            else:
                status = 'not_arrived'
            registration.attendee_status = status

            # last activity: the newest of registration, ticket email, scans, cancellation
            events = [(registration.create_date, 'registered'), (registration.ticket_sent_at, 'sent'),
                      (registration.ilri_cancelled_at, 'cancelled')]
            scans = registration.ilri_redemption_ids.filtered('redeemed_at')
            if scans:
                events.append((max(scans.mapped('redeemed_at')), 'scan'))
            events = [event for event in events if event[0]]
            when, what = max(events) if events else (False, '')
            registration.last_activity_datetime = when
            registration.last_activity_label = registration._ilri_activity_label(when, what) if when else ''

    def _ilri_activity_label(self, when, what):
        tz = self.event_id._ilri_tz()
        day = format_datetime(self.env, when, tz=tz, dt_format='d MMM')
        return {
            'registered': _("Registered %s", day),
            'sent': _("Ticket sent %s", day),
            'cancelled': _("Cancelled %s", day),
            'scan': _("Scanned %s", format_datetime(self.env, when, tz=tz, dt_format='d MMM, HH:mm')),
        }[what]

    @api.depends('meal_count', 'meal_allowance', 'drinks_count', 'drinks_allowance', 'dessert_count',
                 'dessert_allowance')
    def _compute_progress(self):
        for registration in self:
            registration.desserts_progress = '%s / %s' % (registration.dessert_count, registration.dessert_allowance)
            registration.meals_progress = '%s / %s' % (registration.meal_count, registration.meal_allowance)
            registration.drinks_progress = '%s / %s' % (registration.drinks_count, registration.drinks_allowance)

    def _update_mail_schedulers(self):
        # The attendee import and the comp voucher wizard handle "after each registration"
        # emails themselves (see ilri.event.attendee.import._handle_confirmation_emails).
        if self.env.context.get('ilri_skip_mail_schedulers'):
            return
        return super()._update_mail_schedulers()

    # ------------------------------------------------------------
    # Check-in desk (Odoo's barcode screen): log each scan like a voucher scan
    # ------------------------------------------------------------

    @api.model
    def register_attendee(self, barcode, event_id):
        """Odoo's Registration Desk (and the scan button of the attendee list): besides the plain barcode,
        accept what our tickets carry, the QR link (/v/<token>), the bare token and the 5-digit short code
        under the QR. Every desk scan is logged like a gate scan."""
        from .voucher_token import parse_token
        raw = (barcode or '').strip()
        Token = self.env['ilri.voucher.token']
        value = parse_token(raw)
        token = Token._ilri_find(value) if value else Token._ilri_find_short_code(raw)
        extra = {'scan_source': 'backoffice'}
        if token:
            extra.update(token_id=token.id, token_kind=token.kind)
        if token and token.active:
            attendee = token.registration_id.with_env(self.env)
            result = super().register_attendee(attendee.barcode, event_id)
        elif token:   # replaced by a newer ticket
            attendee, result = self.browse(), {'error': 'invalid_ticket'}
        else:
            result = super().register_attendee(raw, event_id)
            attendee = self.search([('barcode', '=', raw)], limit=1) if raw else self
        barcode = token.token if token else raw
        Redemption = self.env['ilri.voucher.redemption']
        status = result.get('status') or result.get('error')
        reason = {
            'invalid_ticket': 'invalid_code',
            'canceled_registration': 'cancelled',
            'unconfirmed_registration': 'cancelled',
            'need_manual_confirmation': 'wrong_event',
            'already_registered': 'already_redeemed',
        }.get(status)
        if status == 'confirmed_registration' or reason:
            station = self.env.user.ilri_station_id
            Redemption._ilri_log(
                attendee, 'checkin', barcode, station if station.station_type in ('gate', 'roaming') else False,
                reason=reason, event=attendee.event_id or self.env['event.event'].browse(event_id or []).exists(),
                **extra)
        return result

    # ------------------------------------------------------------
    # Ticket report helpers
    # ------------------------------------------------------------

    def _ilri_ticket_code(self):
        self.ensure_one()
        begin = self.event_id.date_begin
        year = begin.strftime('%y') if begin else '00'
        prefix = self.event_id.ilri_ticket_prefix or 'ILRI-SP%s-' % year
        return '%s%04d' % (prefix, self.id)

    def _ilri_qr_data_uri(self, value, size=400):
        """QR code as an inline PNG data URI, drawn by Odoo's own barcode generator (the one behind
        /report/barcode). Embedding avoids wkhtmltopdf fetching 3 images per ticket over HTTP, which
        exhausts its threads and the server's request slots when printing many tickets at once."""
        png = self.env['ir.actions.report'].barcode('QR', value or '', width=size, height=size, quiet=0, barLevel='M')
        return image_data_uri(base64.b64encode(png))

    def _ilri_barcode_data_uri(self, value, ink=None):
        """Code128 barcode as an inline PNG: the registration desk's handheld (1D) scanner cannot read QR
        codes; it reads this and types the 5-digit short code, which the Registration Desk accepts.
        Drawn by the generator behind /report/barcode (Code128, no human-readable text), then embedded
        like the QR codes. ink: bar colour ('#RRGGBB'); Odoo's generator only draws black."""
        # a 5-digit Code128 is 79 modules: 8 px each keeps every bar the same width when the PDF is scaled;
        # the white quiet zone comes from the image's padding in the ticket CSS
        png = self.env['ir.actions.report'].barcode('Code128', value or '', width=79 * 8, height=140,
                                                    humanreadable=0, quiet=0)
        if ink:
            import io
            from PIL import Image, ImageOps
            grey = Image.open(io.BytesIO(png)).convert('L')
            out = io.BytesIO()
            ImageOps.colorize(grey, black=ink, white='#FFFFFF').save(out, format='PNG')
            png = out.getvalue()
        return image_data_uri(base64.b64encode(png))

    def _ilri_qr_ink_data_uri(self, value, size=840, ink='#211B18'):
        """The premium ticket's QR: error correction M in the ticket's dark ink, no quiet zone (the white
        box around it is the quiet zone). Every module is a whole number of pixels, so no anti-aliased
        seams appear between modules (Odoo's barcode() has no colour option)."""
        import io
        import qrcode
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0, box_size=1)
        qr.add_data(value or '')
        qr.make(fit=True)
        qr.box_size = max(1, size // qr.modules_count)
        image = qr.make_image(fill_color=ink, back_color='white')
        out = io.BytesIO()
        image.save(out, format='PNG')
        return image_data_uri(base64.b64encode(out.getvalue()))

    def _ilri_premium_values(self, begin, tz, address, own):
        """Values only the premium (one QR) ticket uses."""
        event = self.event_id
        venue = ''
        if address:
            parts = (address.street, address.city) if own else (address.name, address.city)
            venue = ', '.join(p.strip() for p in parts if p and p.strip())
        options = dict(self._fields['drink_choice']._description_selection(self.env))
        meal_label = self._ilri_meal_label()
        drink_label = self._ilri_drink_label()
        ask = _('Ask at the counter')
        meals, drinks = self.meal_allowance, self.drinks_allowance
        if self.drink_choice_locked:
            drink_lines = [_('Choice: %s', options.get(self.drink_choice, self.drink_choice or ask))]
        else:
            drink_lines = [_('Preference: %s', drink_label or ask), _('Confirm at your first drink.')]
        name = (self.name or '').strip()
        mode = event.ilri_dessert_mode or 'none'
        meal_lines = [_('Serve: %s', meal_label or ask)]
        if mode == 'separate':
            meal_word = _('MEAL & DESSERT') if meals == 1 else _('MEALS & DESSERTS')
            meal_lines.append(_('Plate at the food counter, dessert at the dessert table'))
        elif mode == 'with_plate':
            meal_word = _('MEAL & DESSERT') if meals == 1 else _('MEALS & DESSERTS')
            meal_lines.append(_('Dessert included'))
        else:
            meal_word = _('MEAL') if meals == 1 else _('MEALS')
        return {
            'includes_title': _('Entry, dinner, dessert & drinks') if mode != 'none' and meals
            else _('Entry, dinner & drinks'),
            'includes_long': mode != 'none' and bool(meals),
            'date_short': format_datetime(self.env, begin, tz=tz, dt_format='EEE, d MMM') if begin else '',
            'time_short': format_datetime(self.env, begin, tz=tz, dt_format='h:mm a') if begin else '',
            'venue_text': venue,
            'number': '%04d' % self.id,
            'name_long': len(name) > 22,
            'qr_ink': self._ilri_qr_ink_data_uri(self._ilri_token('admit')._ilri_url()),
            'barcode_ink': self._ilri_barcode_data_uri(self._ilri_token('admit').short_code, ink='#211B18'),
            'includes': [
                {'number': 1, 'label': _('ENTRY'), 'lines': [_('Scan at the gate on arrival.')]},
                {'number': meals, 'label': meal_word, 'lines': meal_lines if meals else [_('Not included')]},
                {'number': drinks, 'label': _('DRINK') if drinks == 1 else _('DRINKS'),
                 'lines': drink_lines if drinks else [_('Not included')]},
            ],
        }

    def _ilri_ticket_values(self):
        """Values for the ILRI ticket template, computed here rather than in QWeb so the
        date/time formatting (event time zone, Babel patterns) stays testable."""
        self.ensure_one()
        event = self.event_id
        tz = event._ilri_tz()
        begin = event.date_begin

        words = (event.name or '').split(None, 1)
        address = event.address_id
        company = (event.company_id or self.env.company).partner_id
        # the event's address, never the company's name (a venue set to the company prints its street)
        own = address and (address == company or address.commercial_partner_id == company
                           or (address.name or '').strip().lower() == (company.name or '').strip().lower())
        venue_lines = [line for line in ((not own and address.name), address.street,
                                         own and ', '.join(p for p in (address.street2, address.city) if p))
                       if line] if address else []
        admit = self._ilri_token('admit')
        return {
            'headline_solid': words[0] if words else '',
            'headline_outline': words[1] if len(words) > 1 else '',
            'year': format_datetime(self.env, begin, tz=tz, dt_format='y') if begin else '',
            'date_str': format_datetime(self.env, begin, tz=tz, dt_format='EEEE, d MMMM y') if begin else '',
            'time_str': (format_datetime(self.env, begin, tz=tz, dt_format='h:mm a') + ' till late') if begin else '',
            'venue_lines': venue_lines or [_('To be announced')],
            'ticket_type': self.event_ticket_id.name or _('Registration'),
            'is_comp': self.is_comp,
            'badge': _('COMP') if self.is_comp else _('STAFF'),
            'dress_code': event.ilri_dress_code or '',
            'ticket_code': self._ilri_ticket_code(),
            'qr_main_value': admit._ilri_url(),
            'qr_main_token': admit.short_code,
            # the premium (one QR) ticket has no 1D barcode
            'barcode_main': self._ilri_barcode_data_uri(admit.short_code) if event.ilri_voucher_layout != 'one_qr' else False,
            'qr_main': self._ilri_qr_data_uri(admit._ilri_url()),
            'one_qr': event.ilri_voucher_layout == 'one_qr',
            **self._ilri_voucher_layout(),
            # the premium design: one QR for entry, meal and drinks (no voucher QRs to fit on the page)
            'premium': event.ilri_voucher_layout == 'one_qr',
            **(self._ilri_premium_values(begin, tz, address, own) if event.ilri_voucher_layout == 'one_qr' else {}),
        }

    def _ilri_vouchers(self):
        """The tear-off vouchers printed for this attendee, following the event's voucher settings.
        Each item: code (QR value), kind, number, title, desc and colour (maroon/green/gold)."""
        self.ensure_one()
        event = self.event_id
        barcode = self.barcode or ''
        meals, drinks = self.meal_allowance, self.drinks_allowance
        beverage = self._ilri_drink_label() or ''
        meal_label = self._ilri_meal_label() or ''
        drink_word = _('drink') if drinks == 1 else _('drinks')
        what = '%s %s' % (drinks, drink_word) + (' (%s)' % beverage if beverage else '')
        serve_meal = _('Serve: %s plate', meal_label) if meal_label else _('Serve: preference not specified')
        drink_pref = _('Preference: %s (choose at first drink)', beverage) if beverage \
            else _('Preference: not specified (choose at first drink)')

        if event.ilri_voucher_layout == 'one_qr':
            return []   # the ticket QR is scanned everywhere: no meal or drinks part on the ticket

        if event.ilri_voucher_layout == 'combined':
            parts = []
            if meals:
                parts.append(_('1 meal') if meals == 1 else _('%s meals', meals))
            if drinks:
                parts.append(what)
            return [{
                'code': barcode + '-ALL', 'kind': 'all', 'title': _('MEAL + DRINKS'), 'colour': 'gold',
                'served': meals + drinks,
                'desc': _('Good for %s. Scan at the food table and once per drink at the bar.',
                          _(' and ').join(parts) or _('nothing')),
            }]

        vouchers = []
        if meals:
            vouchers.append({
                'code': barcode + '-MEAL', 'kind': 'meal', 'title': _('MEAL × %s', meals), 'colour': 'maroon',
                'desc': serve_meal, 'served': meals,
            })
        if drinks and event.ilri_drinks_voucher_mode == 'per_drink':
            for number in range(1, drinks + 1):
                vouchers.append({
                    'code': '%s-D%s' % (barcode, number), 'kind': 'drinks', 'colour': 'green',
                    'title': _('DRINK %s', number), 'served': 1,
                    'desc': _('One %s at the bar.', beverage.lower()) if beverage else _('One drink at the bar.'),
                })
        elif drinks:
            vouchers.append({
                'code': barcode + '-DRINKS', 'kind': 'drinks', 'title': _('DRINKS × %s', drinks), 'colour': 'green',
                'desc': drink_pref, 'served': drinks,
            })
        return vouchers

    def _ilri_voucher_layout(self):
        """Vouchers arranged for the A4 page: up to 2 sit in one row of tall cards; 3-4 make a 2x2 grid
        and 5-9 a 3-column grid of smaller cards, in the same space under the main ticket."""
        vouchers = self._ilri_vouchers()[:MAX_VOUCHER_CARDS]
        for number, voucher in enumerate(vouchers, 1):
            voucher['number'] = '%02d' % number
            code = voucher['code']
            suffix = code.rpartition('-')[2]
            token = self._ilri_token('all') if suffix == 'ALL' else self._ilri_token('meal') if suffix == 'MEAL' \
                else self._ilri_token('drinks', int(suffix[1:])) if suffix[:1] == 'D' and suffix[1:].isdigit() \
                else self._ilri_token('drinks')
            voucher['legacy_code'] = code
            voucher['code'] = token._ilri_url()
            voucher['token'] = token.short_code
            voucher['qr'] = self._ilri_qr_data_uri(voucher['code'], 400)
        count = len(vouchers)
        cols = 1 if count == 1 else 2 if count <= 4 else 3
        rows = [vouchers[i:i + cols] for i in range(0, count, cols)]
        if rows:
            rows[-1] += [None] * (cols - len(rows[-1]))   # keep column widths on a short last row
        return {
            'vouchers': vouchers,
            'voucher_rows': rows,
            'voucher_size': 'normal' if len(rows) <= 1 else 'medium' if cols <= 2
            else 'compact' if len(rows) <= 2 else 'small',
        }

    # ------------------------------------------------------------
    # Voucher redemption
    # ------------------------------------------------------------

    @api.model
    def action_ilri_redemption_board(self, event_id=None):
        """Redemptions by Attendee, filtered on the dashboard's event (or the given one)."""
        action = self.env['ir.actions.act_window']._for_xml_id('ilri_event_voucher.action_ilri_redemption_board')
        event_id = event_id or self.env['event.event'].ilri_dashboard_events()['default_id']
        if event_id:
            action['context'] = {'search_default_event_id': event_id, 'default_event_id': event_id}
            action['name'] = '%s: %s' % (action['name'], self.env['event.event'].browse(event_id).name)
        return action

    @api.model
    def action_ilri_attendees(self, event_id=None):
        """Attendees of the dashboard's event (or the given one)."""
        action = self.env['ir.actions.act_window']._for_xml_id('ilri_event_voucher.action_ilri_attendees')
        event_id = event_id or self.env['event.event'].ilri_dashboard_events()['default_id']
        if event_id:
            action['domain'] = [('event_id', '=', event_id), ('state', '!=', 'draft')]
            action['context'] = {'default_event_id': event_id}
        return action

    @api.model
    def _ilri_redeem_voucher(self, code, station=None):
        """Redeem a scanned voucher code, raising instead of returning a result.

        :param station: voucher type to redeem, 'meal' or 'drinks' (what a food table or bar redeems)
        :return: (registration, voucher type)
        :raise IlriStationRequired: a combined voucher was scanned without saying what to redeem
        :raise UserError: the scan was rejected; it is logged with its reason all the same
        """
        result = self.env['ilri.voucher.redemption'].redeem(code, station, beverage='registered')
        registration = self.browse(result['registration_id'] or [])
        if result['state'] == 'choose':
            raise IlriStationRequired(result['message'], registration)
        if result['state'] != 'valid':
            raise UserError(result['message'])
        return registration, result['voucher_type']

    def _ilri_redemption_message(self, voucher, number=None):
        """Confirmation shown after a successful scan."""
        self.ensure_one()
        if number and voucher == 'drinks' and self.drinks_allowance > 1:
            return _("Drink %(n)s of %(total)s redeemed for %(name)s.",
                     n=number, total=self.drinks_allowance, name=self.name)
        if voucher == 'checkin':
            return _("%(name)s is checked in.", name=self.name)
        if voucher == 'meal':
            if self.meal_allowance > 1:
                return _("Meal %(n)s of %(total)s redeemed for %(name)s.",
                         n=self.meal_count, total=self.meal_allowance, name=self.name)
            return _("Meal voucher redeemed for %(name)s.", name=self.name)
        if voucher == 'dessert':
            if self.dessert_allowance > 1 and number:
                return _("Dessert %(n)s of %(total)s redeemed for %(name)s.",
                         n=number, total=self.dessert_allowance, name=self.name)
            return _("Dessert redeemed for %(name)s.", name=self.name)
        if voucher == 'plate':
            if self.meal_allowance > 1 and number:
                return _("Plate %(n)s of %(total)s served to %(name)s.",
                         n=number, total=self.meal_allowance, name=self.name)
            return _("Plate served to %(name)s.", name=self.name)
        if self.drinks_allowance > 1:
            return _("Drink %(n)s of %(total)s redeemed for %(name)s.",
                     n=self.drinks_count, total=self.drinks_allowance, name=self.name)
        return _("Drinks voucher redeemed for %(name)s.", name=self.name)

    # ------------------------------------------------------------
    # Attendee actions (list row menu, bulk actions, detail view)
    # ------------------------------------------------------------

    def _ilri_require(self, group, what):
        if not self.env.user.has_group(group):
            from odoo.exceptions import AccessError
            raise AccessError(_("Only %(who)s can %(what)s.", who=_('event managers') if 'manager' in group
                                else _('event users'), what=what))

    def action_ilri_resend_ticket(self):
        self._ilri_require('event.group_event_user', _('resend tickets'))
        sendable = self.filtered(lambda r: r.state in ('open', 'done') and r.email)
        template = self.env.ref('event.event_subscription', raise_if_not_found=False)
        for registration in sendable:
            scheduler = registration.event_id.event_mail_ids.filtered(
                lambda m: m.interval_type == 'after_sub' and m.template_ref)[:1]
            (scheduler.template_ref or template).sudo().send_mail(registration.id)
            registration.message_post(body=_("Ticket resent to %(email)s by %(user)s.",
                                             email=registration.email, user=self.env.user.name))
        sendable.filtered(lambda r: not r.ilri_qr_ticket_sent).sudo().write({'ilri_qr_ticket_sent': True})
        if sendable:
            self.env.ref('mail.ir_cron_mail_scheduler_action')._trigger()
        skipped = len(self) - len(sendable)
        message = _("Ticket sent to %s guest(s).", len(sendable)) if len(sendable) != 1 else \
            _("Ticket sent to %s.", sendable.email)
        if skipped:
            message += ' ' + _("%s skipped (cancelled or no email).", skipped)
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'message': message, 'type': 'info', 'sticky': False}}

    def action_ilri_preference_reminder(self):
        """Bulk action: the preference reminder, only to attendees whose preferences are 'Not specified'."""
        self._ilri_require('event.group_event_user', _('send reminders'))
        missing = self.filtered(lambda r: r.state in ('open', 'done') and r.ilri_preferences_missing and r.email)
        template = self.env.ref('ilri_event_voucher.mail_template_ilri_preference_reminder')
        for registration in missing:
            template.send_mail(registration.id)
            registration.message_post(body=_("Preference reminder sent by %s.", self.env.user.name))
        if missing:
            self.env.ref('mail.ir_cron_mail_scheduler_action')._trigger()
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'message': _("Reminder sent to %(n)s guest(s); %(skip)s already chose or have no email.",
                         n=len(missing), skip=len(self) - len(missing)),
            'type': 'info', 'sticky': False}}

    def action_ilri_print_ticket(self):
        self._ilri_require('event.group_event_user', _('print tickets'))
        return self.env.ref('event.action_report_event_registration_full_page_ticket').report_action(
            self.filtered(lambda r: r.state in ('open', 'done')) or self, config=False)

    def action_ilri_cancel(self):
        self._ilri_require('event.group_event_manager', _('cancel registrations'))
        for registration in self.filtered(lambda r: r.state != 'cancel'):
            registration.action_cancel()
            registration.message_post(body=_("Registration cancelled by %s.", self.env.user.name))
        batches = self.mapped('comp_batch_id').filtered(lambda b: b.state != 'cancelled')
        batches.filtered(lambda b: all(r.state == 'cancel' for r in b.registration_ids)).sudo().write(
            {'state': 'cancelled'})
        return True

    def action_ilri_add_comp(self):
        self.ensure_one()
        self._ilri_require('event.group_event_manager', _('add comp allowances'))
        action = self.env['ir.actions.act_window']._for_xml_id('ilri_event_voucher.action_ilri_comp_vouchers')
        action['context'] = {'default_event_id': self.event_id.id, 'default_issue_mode': 'existing',
                             'default_registration_id': self.id}
        return action

    def _ilri_removable_comp_batch(self):
        """The latest comp allowance added to this (regular) attendee: what Remove comp takes back."""
        self.ensure_one()
        if self.is_comp:
            return self.env['ilri.voucher.comp.batch']
        return self.env['ilri.voucher.comp.batch'].sudo().search(
            [('registration_ids', 'in', self.id), ('issue_mode', '=', 'existing')], limit=1, order='id desc')

    def _ilri_removable_comp_label(self):
        batch = self._ilri_removable_comp_batch()
        if not batch:
            return ''
        parts = []
        if batch.meals_per_person:
            parts.append(_("+%s meal", batch.meals_per_person) if batch.meals_per_person == 1
                         else _("+%s meals", batch.meals_per_person))
        if batch.drinks_per_person:
            parts.append(_("+%s drink", batch.drinks_per_person) if batch.drinks_per_person == 1
                         else _("+%s drinks", batch.drinks_per_person))
        return ', '.join(parts) or batch.name

    def action_ilri_remove_comp(self):
        """Take back the latest comp allowance added to an existing attendee (one added by mistake).
        The ticket and its QR codes stay the same; scans already made stay on record."""
        self.ensure_one()
        self._ilri_require('event.group_event_manager', _('remove comp allowances'))
        if self.is_comp:
            raise UserError(_("This is a complimentary guest: cancel the registration instead."))
        batch = self._ilri_removable_comp_batch()
        if not batch:
            raise UserError(_("%s has no comp allowance to remove.", self.name))
        label = self._ilri_removable_comp_label()
        meals, drinks = batch.meals_per_person, batch.drinks_per_person
        reg = self.sudo()
        previous = self.env['ilri.voucher.comp.batch'].sudo().search(
            [('registration_ids', 'in', reg.id), ('id', '!=', batch.id)], limit=1, order='id desc')
        reg.write({
            'comp_extra_meals': max(0, reg.comp_extra_meals - meals),
            'comp_extra_drinks': max(0, reg.comp_extra_drinks - drinks),
            'comp_batch_id': previous.id or False,
            'comp_category': previous.category or False,
            'comp_approved_by': previous.approved_by.id or False,
            'comp_note': previous.note or False,
        })
        batch.unlink()
        reg.message_post(body=_("Comp allowance removed by %(user)s: %(what)s.", user=self.env.user.name, what=label))
        return True

    def action_ilri_manual_redeem(self):
        self.ensure_one()
        self._ilri_require('event.group_event_manager', _('redeem by hand'))
        return {
            'type': 'ir.actions.act_window', 'res_model': 'ilri.voucher.manual.redeem', 'view_mode': 'form',
            'target': 'new', 'name': _('Manual redeem'),
            'context': {'default_registration_id': self.id},
        }

    def action_ilri_edit_details(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window', 'res_model': 'event.registration', 'res_id': self.id,
            'view_mode': 'form', 'target': 'new', 'name': _('Edit details'),
            'views': [(self.env.ref('ilri_event_voucher.view_ilri_register_attendee_form').id, 'form')],
            'context': {'ilri_edit': True, 'dialog_size': 'medium'},
        }

    def action_ilri_save_details(self):
        self._ilri_check_register()
        self.message_post(body=_("Details edited by %s.", self.env.user.name))
        return {'type': 'ir.actions.act_window_close'}

    def action_ilri_full_log(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('ilri_event_voucher.action_ilri_voucher_redemption_log')
        action.update({'domain': [('registration_id', '=', self.id)], 'context': {},
                       'name': _('Scans: %s', self.name)})
        return action

    @api.model
    def ilri_status_counts(self, domain):
        """Counts per attendee status (and comps) for the list's filter chips."""
        domain = domain or []
        counts = dict(self._read_group(domain, ['attendee_status'], ['__count']))
        return {
            'all': sum(counts.values()),
            'not_arrived': counts.get('not_arrived', 0),
            'checked_in': counts.get('checked_in', 0),
            'partly_used': counts.get('partly_used', 0),
            'all_used': counts.get('all_used', 0),
            'cancelled': counts.get('cancelled', 0),
            'comps': self.search_count(domain + [('is_comp', '=', True)]),
        }

    def ilri_attendee_detail(self):
        """Everything the attendee detail view shows (ticket header, voucher tiles, activity)."""
        self.ensure_one()
        reg = self.sudo()
        event = reg.event_id
        tz = event._ilri_tz()
        Scan = self.env['ilri.voucher.redemption']

        def when(dt, pattern='HH:mm'):
            return format_datetime(self.env, dt, tz=tz, dt_format=pattern) if dt else ''

        scans = reg.ilri_redemption_ids.sorted(lambda r: (r.redeemed_at, r.id))
        valid = scans.filtered(lambda r: r.state == 'valid')
        meals = valid.filtered(lambda r: r._ilri_is('plate'))
        desserts = valid.filtered(lambda r: r._ilri_is('dessert'))
        drinks = valid.filtered(lambda r: r.kind == 'drinks')
        checkin = valid.filtered(lambda r: r.kind == 'checkin')[:1]

        def where(scan):
            return ' · '.join(part for part in (when(scan.redeemed_at), scan.station_id.name, scan.staff_name)
                              if part) if scan else ''

        latest = max([(s.redeemed_at, 'dessert' if s.part == 'dessert' else s.kind) for s in valid] or [(False, '')], key=lambda x: x[0] or reg.create_date)
        base_meals = event.ilri_meal_allowance
        base_drinks = reg.drinks_allowance - reg.comp_extra_drinks
        allowance = _("%(m)s %(mw)s · %(d)s %(dw)s", m=reg.meal_allowance,
                      mw=_('meal') if reg.meal_allowance == 1 else _('meals'), d=reg.drinks_allowance,
                      dw=_('drink') if reg.drinks_allowance == 1 else _('drinks'))
        if reg.dessert_allowance:
            allowance += ' · ' + _("%(n)s %(w)s", n=reg.dessert_allowance,
                                   w=_('dessert') if reg.dessert_allowance == 1 else _('desserts'))
        extras = []
        if reg.comp_extra_meals and not reg.is_comp:
            extras.append(_("+%s meal comp", reg.comp_extra_meals))
        if reg.comp_extra_drinks and not reg.is_comp:
            extras.append(_("+%(n)s %(w)s comp", n=reg.comp_extra_drinks,
                            w=_('drink') if reg.comp_extra_drinks == 1 else _('drinks')))
        if reg.is_comp:
            allowance += ' ' + _("(complimentary)")
        elif extras:
            allowance += ' (' + ', '.join(extras) + ')'
        else:
            allowance += ' ' + _("(event default)")

        # activity, newest first
        activity = []
        source = dict(self._fields['ilri_source'].selection).get(reg.ilri_source) or _('the backend')
        activity.append({'dt': reg.create_date, 'kind': 'admin', 'title': _("Registered"),
                         'detail': ' · '.join(p for p in (when(reg.create_date, 'd MMM, HH:mm'),
                                                          _("via %s", source.lower()), reg.create_uid.name) if p)})
        if reg.ticket_sent_at or reg.ticket_email_state != 'not_sent':
            label = dict(self._fields['ticket_email_state'].selection)[reg.ticket_email_state]
            activity.append({'dt': reg.ticket_sent_at or reg.create_date, 'kind': 'admin', 'title': label,
                             'detail': ' · '.join(p for p in (when(reg.ticket_sent_at, 'd MMM, HH:mm'), reg.email) if p)})
        for batch in reg.comp_batch_id:
            activity.append({'dt': batch.create_date, 'kind': 'admin',
                             'title': _("Comp allowance added (%s)", batch.name),
                             'detail': ' · '.join(p for p in (when(batch.create_date, 'd MMM, HH:mm'),
                                                              _("approved by %s", batch.approved_by.name),
                                                              batch.note or '') if p)})
        drink_no = 0
        for scan in scans:
            line = scan._ilri_scan_line(event)
            detail = ' · '.join(p for p in (when(scan.redeemed_at, 'd MMM, HH:mm'), scan.station_id.name,
                                            scan.staff_name) if p)
            if scan.state == 'valid':
                if scan.kind == 'checkin':
                    title = _("Checked in")
                elif scan.kind == 'meal':
                    title = {'plate': _("Plate served"), 'dessert': _("Dessert served"),
                             'plate_and_dessert': _("Meal served (plate + dessert)")}.get(scan.part, _("Meal redeemed"))
                else:
                    qty = scan.quantity or 1
                    first = scan.drink_from or scan.sequence or drink_no + 1
                    drink_no = first + qty - 1
                    beverage = dict(scan._fields['beverage']._description_selection(self.env)).get(scan.beverage)
                    title = _("Drinks %(a)s–%(b)s of %(t)s served", a=first, b=drink_no, t=reg.drinks_allowance) \
                        if qty > 1 else _("Drink %(n)s of %(t)s served", n=first, t=reg.drinks_allowance)
                    if beverage:
                        title += ' · ' + ('%s × %s' % (qty, beverage) if qty > 1 else beverage)
                    if drink_no >= reg.drinks_allowance:
                        title += ' · ' + _("last drink")
                if scan.is_override:
                    title += ' · ' + _("override")
                    detail += ' · ' + (scan.override_reason or '')
                kind = 'scan'
            elif scan.state == 'reversed':
                title, kind = _("%s (undone)", line['type_label']), 'scan'
            elif scan.state == 'undo':
                title, kind = _("Undo: %s", line['type_label']), 'admin'
            else:
                title = _("Rejected: %s", line['type_label']) if scan.kind else _("Rejected scan")
                detail += ' · ' + (STATUS_LABEL(scan) or '')
                kind = 'rejected'
            activity.append({'dt': scan.redeemed_at, 'kind': kind, 'title': title, 'detail': detail,
                             'struck': scan.state in ('rejected', 'reversed')})
        if reg.state == 'cancel' and reg.ilri_cancelled_at:
            activity.append({'dt': reg.ilri_cancelled_at, 'kind': 'admin', 'title': _("Cancelled"),
                             'detail': ' · '.join(p for p in (when(reg.ilri_cancelled_at, 'd MMM, HH:mm'),
                                                              reg.ilri_cancelled_by.name) if p)})
        activity.sort(key=lambda a: a['dt'] or reg.create_date, reverse=True)
        for item in activity:
            item.pop('dt')

        status_labels = {'not_arrived': '○ ' + _('NOT ARRIVED'), 'checked_in': '● ' + _('CHECKED IN'),
                         'partly_used': '◐ ' + _('PARTLY USED'), 'all_used': '✓ ' + _('ALL USED'),
                         'cancelled': _('CANCELLED')}
        email_labels = {'sent': _('TICKET EMAILED'), 'opened': _('OPENED'), 'bounced': _('BOUNCED')}
        name = reg.name or ''
        return {
            'id': reg.id,
            'name': name,
            'initials': ''.join(part[0] for part in name.split()[:2]).upper() or '?',
            'email': reg.email or '',
            'caption': ' · '.join(p for p in (reg._ilri_ticket_code(), reg.event_ticket_id.name or _('Registration'),
                                              _("Registered %s", when(reg.create_date, 'd MMM y'))) if p),
            'event': event.name or '',
            'status': reg.attendee_status,
            'status_label': status_labels.get(reg.attendee_status, ''),
            'checkin_label': _("CHECKED IN %s", when(reg.checkin_datetime)) if reg.checkin_datetime else '',
            'email_label': email_labels.get(reg.ticket_email_state, ''),
            'is_comp': reg.is_comp,
            'qr': reg._ilri_qr_data_uri(reg._ilri_token('admit')._ilri_url(), 240),
            'qr_token': reg._ilri_token('admit').short_code,
            'dessert_mode': event.ilri_dessert_mode or 'none',
            'latest_tile': {'checkin': 'checkin', 'meal': 'meal', 'dessert': 'dessert', 'drinks': 'drinks'}.get(latest[1], ''),
            'checkin': {'done': bool(reg.checkin_datetime),
                        'detail': where(checkin) or when(reg.checkin_datetime)},
            'meal': {'total': reg.meal_allowance, 'used': reg.meal_count,
                     'left': max(0, reg.meal_allowance - reg.meal_count), 'detail': where(meals[-1:])},
            'dessert': {'total': reg.dessert_allowance, 'used': reg.dessert_count,
                        'left': max(0, reg.dessert_allowance - reg.dessert_count), 'detail': where(desserts[-1:])},
            'drinks': {'total': reg.drinks_allowance, 'used': reg.drinks_count, 'left': reg.drinks_remaining,
                       'detail': where(drinks[-1:])},
            'rows': [
                [_('DIETARY'), reg._ilri_meal_label() or _('Not specified')],
                [_('BEVERAGE'), (dict(reg._fields['drink_choice']._description_selection(self.env)).get(reg.drink_choice)
                                 if reg.drink_choice_locked else reg._ilri_drink_label()) or _('Not specified'),
                 {'locked': True, 'registered': _("Registered: %s", reg._ilri_drink_label() or _('Not specified')),
                  'changed': reg.drink_choice_changed} if reg.drink_choice_locked else False],
                [_('EMAIL'), reg.email or '—'],
                [_('TICKET NO.'), reg._ilri_ticket_code()],
                [_('ALLOWANCE'), allowance],
            ],
            'activity': activity,
            'can_manage': self.env.user.has_group('event.group_event_manager'),
            'can_user': self.env.user.has_group('event.group_event_user'),
            'cancelled': reg.state == 'cancel',
            'removable_comp': reg._ilri_removable_comp_label(),
        }


def STATUS_LABEL(scan):
    from .voucher_redemption import STATUS_LABELS
    return STATUS_LABELS.get(scan.status, '') or dict(scan._fields['reject_reason'].selection).get(scan.reject_reason, '')


class EventEventTicket(models.Model):
    _inherit = 'event.event.ticket'

    ilri_meal_allowance = fields.Integer(
        'Meals per Attendee', compute='_compute_ilri_allowances', store=True, readonly=False, precompute=True,
        help="Defaults to the event's meals. A different value applies to attendees of this ticket type.")
    ilri_drink_allowance = fields.Integer(
        'Drinks per Attendee', compute='_compute_ilri_allowances', store=True, readonly=False, precompute=True,
        help="Defaults to the event's drinks. A different value applies to attendees of this ticket type.")

    @api.depends('event_id')
    def _compute_ilri_allowances(self):
        for ticket in self:
            if not ticket.ilri_meal_allowance and not ticket.ilri_drink_allowance:
                ticket.ilri_meal_allowance = ticket.event_id.ilri_meal_allowance
                ticket.ilri_drink_allowance = ticket.event_id.ilri_drinks_allowance

    @api.constrains('ilri_meal_allowance', 'ilri_drink_allowance')
    def _check_ilri_allowances(self):
        for ticket in self:
            if ticket.ilri_meal_allowance < 0 or ticket.ilri_drink_allowance < 0:
                raise ValidationError(_("Allowances cannot be negative."))
