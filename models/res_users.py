from odoo import _, api, fields, models
from odoo.exceptions import AccessDenied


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

    # ------------------------------------------------------------ staff-only sign-in (no portal)
    def _check_credentials(self, credential, env):
        """Only internal users sign in. A portal (share) user with the right password is refused with a
        clear message and gets no session; checked after the password so nobody learns who has an account."""
        auth_info = super()._check_credentials(credential, env)
        if self.sudo().share:
            raise AccessDenied(_("This sign-in is for event staff only."))
        return auth_info

    @api.model
    def reset_password(self, login):
        """Forgot password? is for internal users: a portal-only login answers like an unknown one."""
        users = self.sudo().search(self._get_login_domain(login)) or self.sudo().search(self._get_email_domain(login))
        if users and all(user.share for user in users):
            raise Exception(_('No account found for this login'))
        return super().reset_password(login)
