from odoo import fields, models


class MailMail(models.Model):
    _inherit = 'mail.mail'

    def _postprocess_sent_message(self, success_pids, failure_reason=False, failure_type=None):
        """An email to an attendee that carries the ticket PDF is the ticket email: record whether it
        went out. (Opens are not tracked by plain emails; 'opened' stays for a mail tracker.)"""
        tickets = self.filtered(lambda m: m.model == 'event.registration' and m.res_id and m.attachment_ids)
        if tickets:
            registrations = self.env['event.registration'].sudo().browse(tickets.mapped('res_id')).exists()
            if failure_type:
                registrations.write({'ticket_email_state': 'bounced'})
            else:
                registrations.write({'ticket_email_state': 'sent', 'ticket_sent_at': fields.Datetime.now()})
        return super()._postprocess_sent_message(success_pids, failure_reason=failure_reason,
                                                 failure_type=failure_type)
