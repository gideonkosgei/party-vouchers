from odoo import _, api, fields, models
from odoo.exceptions import UserError

LARGE_BATCH = 100


class EventTicketPrint(models.TransientModel):
    _name = 'ilri.event.ticket.print'
    _description = 'Print Event Tickets'

    event_id = fields.Many2one('event.event', 'Event', required=True, ondelete='cascade',
                               default=lambda self: self._default_event())
    scope = fields.Selection([
        ('all', 'All confirmed attendees'),
        ('not_checked_in', 'Not checked in yet'),
        ('attendees', 'Selected attendees'),
    ], string='Who', default='all', required=True)
    registration_ids = fields.Many2many(
        'event.registration', string='Attendees',
        domain="[('event_id', '=', event_id), ('state', 'in', ('open', 'done'))]",
        help="Search by name; add one attendee or several.")
    per_page = fields.Selection([
        ('1', '1 per page (A4)'),
        ('2', '2 per page (A5 size)'),
        ('4', '4 per page (A6 size)'),
        ('6', '6 per page (one QR only)'),
        ('8', '8 per page (one QR only)'),
        ('10', '10 per page (one QR only)'),
    ], string='Tickets per page', default=lambda self: self._default_per_page(), required=True,
        help="2 or 4 per page shrinks the same ticket (smaller QR codes) and saves paper: cut along the dashed lines. "
             "6, 8 and 10 per page print rows of two tickets without vouchers: for events with one QR for entry, "
             "meal and drinks.")
    # the event's own setting (the scanners follow it too): changing it here changes it for the event
    voucher_layout = fields.Selection(related='event_id.ilri_voucher_layout', readonly=False,
                                      string='Meal & drink vouchers')
    range_from = fields.Integer('From #', default=1)
    range_to = fields.Integer('To #')
    match_count = fields.Integer('Matching attendees', compute='_compute_match_count')
    print_count = fields.Integer('Tickets to print', compute='_compute_match_count')

    @api.model
    def _default_event(self):
        """The event the dashboard shows first (ongoing, else next, else latest)."""
        return self.env['event.event'].ilri_dashboard_events()['default_id']

    @api.model
    def _default_per_page(self):
        """6 per page for one-QR events (the usual case), else the full A4 ticket with its vouchers."""
        event = self.env['event.event'].browse(self.env.context.get('default_event_id') or self._default_event())
        return '6' if not event.exists() or event.ilri_voucher_layout == 'one_qr' else '1'

    @api.model_create_multi
    def create(self, vals_list):
        # the default above follows the dashboard's event: follow the event actually chosen
        for vals in vals_list:
            if 'per_page' not in vals and vals.get('event_id') and 'default_per_page' not in self.env.context:
                event = self.env['event.event'].browse(vals['event_id'])
                vals['per_page'] = '6' if event.ilri_voucher_layout == 'one_qr' else '1'
        return super().create(vals_list)

    @api.onchange('event_id', 'voucher_layout')
    def _onchange_layout_per_page(self):
        """6, 8 and 10 per page have no room for vouchers: back to 1 per page for other layouts, and 6 per
        page again when the event switches to one QR."""
        if self.voucher_layout != 'one_qr' and self.per_page in ('6', '8', '10'):
            self.per_page = '1'
        elif self.voucher_layout == 'one_qr' and self.per_page == '1':
            self.per_page = '6'

    def _domain(self):
        self.ensure_one()
        domain = [('event_id', '=', self.event_id.id), ('state', 'in', ('open', 'done'))]
        if self.scope == 'attendees':
            domain.append(('id', 'in', self.registration_ids.ids))
        elif self.scope == 'not_checked_in':
            domain.append(('state', '=', 'open'))
        return domain

    def _sort_order(self):
        return 'name, id'

    @api.depends('event_id', 'scope', 'registration_ids', 'range_from', 'range_to')
    def _compute_match_count(self):
        for wizard in self:
            total = self.env['event.registration'].search_count(wizard._domain()) if wizard.event_id else 0
            wizard.match_count = total
            start, end = wizard._bounds(total)
            wizard.print_count = max(0, end - start + 1)

    @api.onchange('event_id')
    def _onchange_event_drop_attendees(self):
        self.registration_ids = self.registration_ids.filtered(lambda r: r.event_id == self.event_id)

    @api.onchange('event_id', 'scope', 'registration_ids')
    def _onchange_reset_range(self):
        total = self.env['event.registration'].search_count(self._domain()) if self.event_id else 0
        self.range_from = 1
        self.range_to = min(total, LARGE_BATCH)

    def _bounds(self, total):
        start = max(1, self.range_from or 1)
        end = min(total, self.range_to or total)
        return start, end

    def action_print(self):
        self.ensure_one()
        if self.scope == 'attendees' and not self.registration_ids:
            raise UserError(_("Choose the attendee(s) to print."))
        registrations = self.env['event.registration'].search(self._domain(), order=self._sort_order())
        if self.scope == 'attendees':
            return self._report_action(registrations)
        start, end = self._bounds(len(registrations))
        selection = registrations[start - 1:end]
        if not selection:
            raise UserError(_("No attendees match. Check the filters and the From/To numbers."))
        return self._report_action(selection)

    def _report_action(self, registrations):
        if self.per_page in ('6', '8', '10') and self.event_id.ilri_voucher_layout != 'one_qr':
            raise UserError(_(
                "%s tickets per page leave no room for meal and drinks vouchers. Choose 1, 2 or 4 per page, "
                "or set Meal & drink vouchers to 'One QR for entry, meal and drinks'.", self.per_page))
        report = self.env.ref({
            '2': 'ilri_event_voucher.action_report_ilri_tickets_2up',
            '4': 'ilri_event_voucher.action_report_ilri_tickets_4up',
            '6': 'ilri_event_voucher.action_report_ilri_tickets_6up',
            '8': 'ilri_event_voucher.action_report_ilri_tickets_8up',
            '10': 'ilri_event_voucher.action_report_ilri_tickets_10up',
        }.get(self.per_page, 'event.action_report_event_registration_full_page_ticket'))
        return report.report_action(registrations, config=False)

    def action_next_batch(self):
        """Move the From/To window to the next batch of the same size."""
        self.ensure_one()
        size = max(1, (self.range_to or 0) - (self.range_from or 1) + 1)
        self.range_from = (self.range_to or 0) + 1
        self.range_to = min(self.match_count, self.range_from + size - 1)
        return {
            'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id,
            'view_mode': 'form', 'target': 'new', 'name': _('Print Tickets'),
        }
