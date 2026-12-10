import base64

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import email_normalize, email_split

from ..models.event_registration import COMP_CATEGORIES

MAX_BATCH = 500


class IlriCompVoucherWizard(models.TransientModel):
    _name = 'ilri.voucher.comp.wizard'
    _description = 'Issue Complimentary Vouchers'

    event_id = fields.Many2one('event.event', 'Event', required=True, ondelete='cascade',
                               default=lambda self: self.env['event.event'].ilri_dashboard_events()['default_id'])
    issue_mode = fields.Selection([
        ('named', 'Named guests'),
        ('batch', 'Unnamed batch'),
        ('existing', 'Existing attendee'),
    ], 'Issue to', required=True, default='named')
    line_ids = fields.One2many('ilri.voucher.comp.wizard.line', 'wizard_id', 'Guests')
    batch_label = fields.Char('Batch label', help="Tickets are named \"<label> #1\", \"<label> #2\", ...")
    batch_count = fields.Integer('Recipients', default=5)
    registration_id = fields.Many2one(
        'event.registration', 'Attendee',
        domain="[('event_id', '=', event_id), ('state', 'in', ('open', 'done'))]")
    category = fields.Selection(COMP_CATEGORIES, 'Category', required=True, default='guest_vip')
    approved_by = fields.Many2one(
        'res.users', 'Approved by', required=True,
        domain=lambda self: [('groups_id', 'in', self.env.ref('event.group_event_manager').id), ('share', '=', False)],
        default=lambda self: self.env.user if self.env.user.has_group('event.group_event_manager') else False)
    send_to = fields.Char('Send PDFs to', help="Optional. Leave empty to email each guest at their own address.")
    meals_per_person = fields.Integer('Meals per person', default=1)
    drinks_per_person = fields.Integer('Drinks per person', default=2)
    include_meal = fields.Boolean('Meal', default=True)
    include_drinks = fields.Boolean('Drinks', default=True)
    note = fields.Text('Reason / note')
    summary = fields.Char(compute='_compute_summary')
    summary_html = fields.Html(compute='_compute_summary', sanitize=False)
    event_caption = fields.Char(compute='_compute_event_caption')

    @api.depends('event_id')
    def _compute_event_caption(self):
        for wizard in self:
            event = wizard.event_id
            year = event.date_begin.strftime('%Y') if event.date_begin else ''
            name = event.name or ''
            wizard.event_caption = (name if not year or year in name else '%s %s' % (name, year)).upper()

    @api.onchange('event_id')
    def _onchange_event_id(self):
        if self.event_id:
            self.meals_per_person = self.event_id.ilri_comp_meals
            self.drinks_per_person = self.event_id.ilri_comp_drinks

    def _meals(self):
        """Meals per person: new comp guests get the event's (like everyone); an existing attendee gets extras."""
        if self.issue_mode != 'existing':
            return self.event_id.ilri_meal_allowance
        return max(0, self.meals_per_person) if self.include_meal else 0

    def _drinks(self):
        """Drinks per person: the event's (the most for any drink type) for new comp guests; extras otherwise."""
        if self.issue_mode != 'existing':
            event = self.event_id
            per_type = event.ilri_drink_allowance_ids.mapped('drinks')
            return max(per_type + [event.ilri_drinks_allowance]) if event else 0
        return max(0, self.drinks_per_person) if self.include_drinks else 0

    @api.depends('issue_mode', 'line_ids.name', 'batch_count', 'registration_id', 'meals_per_person',
                 'drinks_per_person', 'include_meal', 'include_drinks', 'event_id.ilri_meal_allowance',
                 'event_id.ilri_drinks_allowance', 'event_id.ilri_drink_allowance_ids.drinks')
    def _compute_summary(self):
        for wizard in self:
            meals, drinks = wizard._meals(), wizard._drinks()
            count = wizard._recipient_count()
            total_m, total_d = count * meals, count * drinks
            figures = _("%(m)s %(mw)s · %(d)s %(dw)s", m=total_m, mw=_('MEAL') if total_m == 1 else _('MEALS'),
                        d=total_d, dw=_('DRINK') if total_d == 1 else _('DRINKS'))
            if wizard.issue_mode == 'existing':
                text = Markup(_("Adds to <b>%s</b>'s allowance")) % (wizard.registration_id.name or _('the attendee'))
            else:
                text = Markup(_("Generates <b>%(n)s comp %(word)s</b> marked <b>COMP</b>, each with its own QR codes")) % {
                    'n': count, 'word': _('ticket') if count == 1 else _('tickets')}
            wizard.summary_html = Markup('<span class="ilri-summary-text">%s</span>'
                                         '<span class="ilri-summary-figures">%s</span>') % (text, figures)
            if wizard.issue_mode == 'existing':
                wizard.summary = _("Adds %(meals)s meal(s) · %(drinks)s drink(s) to %(name)s",
                                   meals=meals, drinks=drinks, name=wizard.registration_id.name or _('the attendee'))
                continue
            wizard.summary = _("Generates %(n)s comp ticket(s) · served like everyone: %(meals)s meal(s) and up to "
                               "%(drinks)s drinks each", n=count, meals=meals, drinks=drinks)

    def _recipient_count(self):
        if self.issue_mode == 'named':
            return len(self.line_ids.filtered(lambda l: (l.name or '').strip()))
        if self.issue_mode == 'batch':
            return max(0, self.batch_count)
        return 1 if self.registration_id else 0

    # ------------------------------------------------------------
    # Generation
    # ------------------------------------------------------------

    def _check(self):
        self.ensure_one()
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can issue complimentary vouchers."))
        if self.meals_per_person < 0 or self.drinks_per_person < 0:
            raise UserError(_("Meals and drinks per person cannot be negative."))
        if not self._meals() and not self._drinks():
            raise UserError(_("Give at least one meal or one drink per person."))
        event = self.event_id
        if event.ilri_comp_approver_ids and self.approved_by not in event.ilri_comp_approver_ids:
            raise UserError(_("%(user)s is not an approver for %(event)s comps.",
                              user=self.approved_by.name, event=event.name))
        allowed = [c.strip() for c in (event.ilri_comp_categories or '').split(',') if c.strip()]
        if allowed and self.category not in allowed:
            raise UserError(_("The %s category is not allowed for this event.", dict(COMP_CATEGORIES)[self.category]))
        if event.ilri_comp_max_per_batch and self._recipient_count() > event.ilri_comp_max_per_batch:
            raise UserError(_("At most %s comps per batch for this event.", event.ilri_comp_max_per_batch))
        if self.issue_mode == 'named' and not self._recipient_count():
            raise UserError(_("Add at least one guest name."))
        if self.issue_mode == 'batch':
            if not (self.batch_label or '').strip():
                raise UserError(_("Enter a batch label, e.g. \"DJ crew\"."))
            if not 1 <= self.batch_count <= MAX_BATCH:
                raise UserError(_("A batch has between 1 and %s recipients.", MAX_BATCH))
        if self.issue_mode == 'existing' and not self.registration_id:
            raise UserError(_("Choose the attendee to give extra vouchers to."))
        if self.send_to and not email_split(self.send_to):
            raise UserError(_("'%s' is not a valid email address.", self.send_to))
        bad = [l.email for l in self.line_ids if l.email and not email_normalize(l.email)]
        if self.issue_mode == 'named' and bad:
            raise UserError(_("Invalid email address(es): %s", ', '.join(bad)))

    def _generate(self):
        """Create the batch and its registrations (or top up an existing attendee)."""
        self._check()
        label = {
            'named': lambda: _("%(category)s guests", category=dict(COMP_CATEGORIES)[self.category]),
            'batch': lambda: self.batch_label.strip(),
            'existing': lambda: _("Extra for %s", self.registration_id.name),
        }[self.issue_mode]()
        batch = self.env['ilri.voucher.comp.batch'].sudo().create({
            'name': label,
            'event_id': self.event_id.id,
            'issue_mode': self.issue_mode,
            'category': self.category,
            'approved_by': self.approved_by.id,
            'note': self.note,
            'meals_per_person': self._meals(),
            'drinks_per_person': self._drinks(),
        })
        comp = {
            'comp_category': self.category,
            'comp_batch_id': batch.id,
            'comp_approved_by': self.approved_by.id,
            'comp_note': self.note or False,
        }
        Registration = self.env['event.registration'].sudo().with_context(ilri_skip_mail_schedulers=True)
        if self.issue_mode == 'existing':
            registrations = self.registration_id.sudo()
            registrations.write(dict(
                comp,
                comp_extra_meals=registrations.comp_extra_meals + self._meals(),
                comp_extra_drinks=registrations.comp_extra_drinks + self._drinks(),
            ))
            registrations.message_post(body=_(
                "Comp allowance added by %(user)s: +%(m)s meal(s), +%(d)s drink(s). %(note)s",
                user=self.env.user.name, m=self._meals(), d=self._drinks(), note=self.note or ''))
        else:
            if self.issue_mode == 'named':
                people = [(l.name.strip(), email_normalize(l.email) if l.email else False)
                          for l in self.line_ids if (l.name or '').strip()]
            else:
                people = [('%s #%s' % (label, n), False) for n in range(1, self.batch_count + 1)]
            registrations = Registration.create([dict(
                comp,
                event_id=self.event_id.id,
                name=name,
                email=email,
                state='open',
                is_comp=True,
                ilri_source='comp',
                # served like everyone: the event's meal(s) and drinks, nothing extra
                comp_extra_meals=0,
                comp_extra_drinks=0,
            ) for name, email in people])
        batch.registration_ids = [(4, r.id) for r in registrations]
        return batch, registrations.with_env(self.env)

    def action_generate_print(self):
        batch, registrations = self._generate()
        return batch.event_id._ilri_sheet_report().report_action(registrations, config=False)

    def action_generate_email(self):
        if not self.send_to and self.issue_mode != 'named' and not self.registration_id.email:
            raise UserError(_("Enter the address to send the PDFs to: these guests have no email."))
        batch, registrations = self._generate()
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        sent, skipped = 0, registrations.browse()
        if self.send_to:
            attachments = self.env['ir.attachment']
            for registration in registrations:
                pdf, _fmt = report._render_qweb_pdf(report.id, registration.ids)
                attachments |= self.env['ir.attachment'].sudo().create({
                    'name': 'Comp voucher - %s.pdf' % registration.name.replace('/', '-'),
                    'datas': base64.b64encode(pdf),
                    'res_model': batch._name,
                    'res_id': batch.id,
                    'mimetype': 'application/pdf',
                })
            names = ''.join('<li>%s</li>' % registration.name for registration in registrations)
            self.env['mail.mail'].sudo().create({
                'subject': _("Complimentary vouchers: %(event)s (%(batch)s)", event=self.event_id.name, batch=batch.name),
                'email_from': self.env.user.email_formatted or self.env.company.email_formatted,
                'email_to': self.send_to,
                'body_html': _("<p>Attached are %(n)s complimentary ticket(s) with meal and drink vouchers "
                               "for %(event)s:</p><ul>%(names)s</ul><p>Approved by %(approver)s.</p>",
                               n=len(registrations), event=self.event_id.name, names=names,
                               approver=self.approved_by.name),
                'attachment_ids': [(6, 0, attachments.ids)],
            })
            sent = 1
        else:
            template = self.env.ref('ilri_event_voucher.mail_template_ilri_comp_voucher')
            for registration in registrations:
                if registration.email:
                    template.sudo().send_mail(registration.id)
                    sent += 1
                else:
                    skipped |= registration
        self.env.ref('mail.ir_cron_mail_scheduler_action').sudo()._trigger()
        if sent:
            batch.sudo().write({'state': 'sent'})
        message = _("%(n)s comp ticket(s) created; %(sent)s email(s) queued.", n=len(registrations), sent=sent)
        if skipped:
            message += ' ' + _("No email for: %s. Print theirs instead.", ', '.join(skipped.mapped('name')))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'message': message, 'type': 'warning' if skipped else 'success', 'sticky': bool(skipped),
                       'next': {'type': 'ir.actions.act_window_close'}},
        }


class IlriCompVoucherWizardLine(models.TransientModel):
    _name = 'ilri.voucher.comp.wizard.line'
    _description = 'Complimentary Voucher Guest'

    wizard_id = fields.Many2one('ilri.voucher.comp.wizard', required=True, ondelete='cascade')
    name = fields.Char('Name')
    email = fields.Char('Email (optional)')


class IlriManualRedeem(models.TransientModel):
    """Event managers redeem a voucher by hand (lost phone, unreadable QR...): logged as an override."""
    _name = 'ilri.voucher.manual.redeem'
    _description = 'Manual Voucher Redemption'

    registration_id = fields.Many2one('event.registration', 'Attendee', required=True, readonly=True)
    kind = fields.Selection([('meal', 'Meal'), ('dessert', 'Dessert'), ('drinks', 'Drink'),
                             ('checkin', 'Check-in')], 'Redeem',
                            required=True, default='drinks')
    reason = fields.Char('Reason', required=True, help="Logged with the scan and on the attendee.")
    ask_drink = fields.Boolean(compute='_compute_ask_drink')
    beverage = fields.Selection(selection=lambda self: self.env['event.registration']._fields['drink_choice'].selection,
                                string='Which Drink', help="The first drink fixes the beverage for all drinks.")

    @api.depends('registration_id', 'kind')
    def _compute_ask_drink(self):
        for wizard in self:
            reg = wizard.registration_id
            wizard.ask_drink = wizard.kind == 'drinks' and not reg.drink_choice_locked and not reg.drinks_count

    @api.onchange('registration_id')
    def _onchange_ilri_beverage(self):
        if not self.beverage:
            self.beverage = self.registration_id.drink_preference

    def action_redeem(self):
        self.ensure_one()
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can redeem by hand."))
        reg = self.registration_id
        code = reg.barcode or ''
        if self.kind in ('meal', 'dessert'):   # the dessert is part of the meal voucher
            code += '-MEAL'
        elif self.kind == 'drinks':
            code += '-D%s' % (reg.drinks_count + 1) if reg.event_id.ilri_drinks_voucher_mode == 'per_drink' \
                and reg.event_id.ilri_voucher_layout == 'separate' else '-DRINKS'
        result = self.env['ilri.voucher.redemption'].redeem(
            code, self.kind, None, reg.event_id.id, check_in=True, override_reason=_("Manual: %s", self.reason),
            beverage=self.beverage if self.ask_drink and self.beverage else 'registered', source='backoffice')
        if result['severity'] != 'success':
            raise UserError('%s. %s' % (result['title'].capitalize(), result['message']))
        reg.message_post(body=_("%(what)s redeemed by hand by %(user)s. Reason: %(reason)s",
                                what=result['voucher_label'], user=self.env.user.name, reason=self.reason))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'message': result['message'], 'type': 'info', 'sticky': False,
                       'next': {'type': 'ir.actions.act_window_close'}},
        }
