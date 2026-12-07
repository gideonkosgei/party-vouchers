"""Staff-only sign-in: no sign-up, no portal pages. Scanning staff use the PIN screen (/voucher/scan)."""
from odoo import _, http
from odoo.http import request
from odoo.addons.auth_signup.controllers.main import AuthSignupHome
from odoo.addons.portal.controllers.portal import CustomerPortal
from odoo.addons.web.controllers.home import Home

WRONG_LOGIN = 'Wrong login/password'   # web's message for a wrong email or password


class IlriStaffLogin(Home):

    @http.route()
    def web_login(self, redirect=None, **kw):
        response = super().web_login(redirect=redirect, **kw)
        qcontext = getattr(response, 'qcontext', None)
        if qcontext and qcontext.get('error') in (WRONG_LOGIN, _(WRONG_LOGIN)):
            qcontext['error'] = _("Email or password is incorrect.")
        return response


class IlriNoSignup(AuthSignupHome):

    @http.route()
    def web_auth_signup(self, *args, **kw):
        """No self sign-up: /web/signup only serves invitation links of internal users (to set their
        password). Anything else goes to the sign-in page."""
        if not self._ilri_staff_token(kw.get('token') or request.session.get('auth_signup_token')):
            return request.redirect('/web/login')
        return super().web_auth_signup(*args, **kw)

    def _ilri_staff_token(self, token):
        if not token:
            return False
        try:
            partner = request.env['res.partner'].sudo()._signup_retrieve_partner(token, raise_exception=True)
        except Exception:  # noqa: BLE001 - an invalid or expired token is simply not a staff invitation
            return False
        return bool(partner.user_ids.filtered(lambda user: not user.share))


class IlriNoPortal(CustomerPortal):

    @http.route()
    def home(self, **kw):
        """No customer portal: /my and /my/home lead signed-in staff to the back office."""
        return request.redirect('/odoo')
