import base64

from odoo import api, models
from odoo.tools import file_open

ILRI_LOGO = 'ilri_event_voucher/static/src/img/ilri_cgiar_logo.png'


class Website(models.Model):
    _inherit = 'website'

    @api.model
    def _ilri_staff_only_setup(self):
        """Run on every install/upgrade: customer accounts on invitation only (no free sign-up), the ILRI
        logo instead of Odoo's 'YourLogo' placeholder (a logo uploaded on the website is kept), and no
        sample phone number or email in the website header."""
        websites = self.sudo().search([])
        websites.filtered(lambda w: w.auth_signup_uninvited != 'b2b').write({'auth_signup_uninvited': 'b2b'})
        params = self.env['ir.config_parameter'].sudo()
        params.set_param('auth_signup.invitation_scope', 'b2b')
        params.set_param('auth_signup.allow_uninvited', 'False')
        placeholder = self._default_logo()
        with file_open(ILRI_LOGO, 'rb') as logo:
            ilri_logo = base64.b64encode(logo.read())
        websites.filtered(lambda w: not w.logo or w.logo == placeholder).write({'logo': ilri_logo})
        # Odoo's sample phone and email in the website header (+1 555-555-5556, info@yourcompany...):
        # switched off like the website editor does, while it still shows the sample text
        for view in self.env['ir.ui.view'].sudo().with_context(active_test=False).search(
                [('key', '=', 'website.header_text_element'), ('active', '=', True)]):
            if '555-555-5556' in (view.arch_db or ''):
                view.active = False
