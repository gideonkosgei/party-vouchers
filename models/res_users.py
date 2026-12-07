from odoo import api, fields, models


class ResUsers(models.Model):
    _inherit = 'res.users'

    ilri_station_id = fields.Many2one('ilri.voucher.station', 'Scanning Station', ondelete='set null',
                                      help="The station this user last picked on the voucher scanner.")

    @api.model
    def _ilri_set_dashboard_home(self, users=None):
        """Make the event dashboard the page shown after login for internal event staff
        who have no home action yet. Runs on module install/upgrade and for new users."""
        action = self.env.ref('ilri_event_voucher.action_ilri_voucher_dashboard', raise_if_not_found=False)
        desk = self.env.ref('event.group_event_registration_desk', raise_if_not_found=False)
        if not action or not desk:
            return
        domain = [('share', '=', False), ('action_id', '=', False), ('groups_id', 'in', desk.id)]
        if users is not None:
            domain.append(('id', 'in', users.ids))
        self.sudo().with_context(active_test=False).search(domain).write({'action_id': action.id})

    @api.model_create_multi
    def create(self, vals_list):
        users = super().create(vals_list)
        self._ilri_set_dashboard_home(users)
        return users
