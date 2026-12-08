from odoo import _, api, fields, models
from odoo.exceptions import AccessDenied


class ResUsers(models.Model):
    _inherit = 'res.users'

    ilri_station_id = fields.Many2one('ilri.voucher.station', 'Scanning Station', ondelete='set null',
                                      help="The station this user last picked on the voucher scanner.")

    @api.model
    def _ilri_set_dashboard_home(self, users=None):
        """The event dashboard is the page every event staff member lands on after signing in (other
        home actions are replaced). Runs on module install/upgrade, for new users and on role changes."""
        action = self.env.ref('ilri_event_voucher.action_ilri_voucher_dashboard', raise_if_not_found=False)
        groups = [self.env.ref(xmlid, raise_if_not_found=False) for xmlid in (
            'ilri_event_voucher.group_ilri_viewer', 'ilri_event_voucher.group_ilri_service_provider')]
        groups = [group.id for group in groups if group]
        if not action or not groups:
            return
        domain = [('share', '=', False), ('action_id', '!=', action.id), ('groups_id', 'in', groups)]
        if users is not None:
            domain.append(('id', 'in', users.ids))
        self.sudo().with_context(active_test=False).search(domain).write({'action_id': action.id})

    @api.model
    def _ilri_map_roles(self):
        """Install/upgrade: internal users without a staff party role get the one matching what they
        could already do: system administrators ICT, event managers Committee. Others keep their
        older event role until ICT gives them one (Configuration > Roles & access)."""
        service, committee, ict = (self.env.ref('ilri_event_voucher.group_ilri_%s' % key)
                                   for key in ('service_provider', 'committee', 'ict'))
        manager = self.env.ref('event.group_event_manager')
        for user in self.sudo().search([('share', '=', False), ('groups_id', 'not in', service.id)]):
            if user._is_system():
                user.write({'groups_id': [(4, ict.id)]})
            elif manager in user.groups_id:
                user.write({'groups_id': [(4, committee.id)]})

    @api.model_create_multi
    def create(self, vals_list):
        users = super().create(vals_list)
        self._ilri_set_dashboard_home(users)
        return users

    def write(self, vals):
        result = super().write(vals)
        # a role given in Settings > Users (groups_id, or the form's in_group_/sel_groups_ fields)
        if any(key == 'groups_id' or key.startswith(('in_group_', 'sel_groups_')) for key in vals):
            self._ilri_set_dashboard_home(self)
        return result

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
