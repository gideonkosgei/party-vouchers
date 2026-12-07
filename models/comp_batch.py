from odoo import api, fields, models

from .event_registration import COMP_CATEGORIES


class IlriVoucherCompBatch(models.Model):
    """One issue of complimentary vouchers, as recorded by the comp voucher wizard."""
    _name = 'ilri.voucher.comp.batch'
    _description = 'Complimentary Voucher Batch'
    _order = 'create_date desc, id desc'

    name = fields.Char('Batch', required=True, readonly=True)
    event_id = fields.Many2one('event.event', 'Event', required=True, ondelete='cascade', index=True, readonly=True)
    issue_mode = fields.Selection([
        ('named', 'Named guests'),
        ('batch', 'Unnamed batch'),
        ('existing', 'Existing attendee'),
    ], 'Issued To', required=True, readonly=True)
    category = fields.Selection(COMP_CATEGORIES, 'Category', required=True, readonly=True)
    approved_by = fields.Many2one('res.users', 'Approved By', required=True, readonly=True)
    note = fields.Text('Reason / Note', readonly=True)
    state = fields.Selection([('issued', 'Issued'), ('sent', 'Sent'), ('cancelled', 'Cancelled')], 'Status',
                             default='issued', required=True, readonly=True, index=True,
                             help="Issued: vouchers created. Sent: emailed to the recipients. "
                                  "Cancelled: every recipient's registration was cancelled.")
    meals_per_person = fields.Integer('Meals per Person', readonly=True)
    drinks_per_person = fields.Integer('Drinks per Person', readonly=True)
    registration_ids = fields.Many2many('event.registration', 'ilri_comp_batch_registration_rel', 'batch_id',
                                        'registration_id', 'Attendees', readonly=True)
    recipient_count = fields.Integer('Recipients', compute='_compute_totals', store=True)
    meals_total = fields.Integer('Meals Issued', compute='_compute_totals', store=True)
    drinks_total = fields.Integer('Drinks Issued', compute='_compute_totals', store=True)

    @api.depends('registration_ids', 'meals_per_person', 'drinks_per_person')
    def _compute_totals(self):
        for batch in self:
            batch.recipient_count = len(batch.registration_ids)
            batch.meals_total = batch.recipient_count * batch.meals_per_person
            batch.drinks_total = batch.recipient_count * batch.drinks_per_person

    def action_print(self):
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        return report.report_action(self.registration_ids, config=False)
