"""Staff-only sign-in: the ILRI sign-in page, no sign-up, no portal pages, portal users refused."""
import re

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestLoginPage(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.portal_user = cls.env['res.users'].create({
            'name': 'Guest', 'login': 'guest@example.com', 'password': 'guest-pass-123',
            'groups_id': [(6, 0, [cls.env.ref('base.group_portal').id])]})

    def _login(self, login, password):
        html = self.url_open('/web/login').text
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)
        return self.url_open('/web/login', data={'login': login, 'password': password, 'csrf_token': csrf},
                             allow_redirects=False)

    def test_page(self):
        html = self.url_open('/web/login').text
        self.assertIn('o_ilri_login_card', html)
        self.assertIn('placeholder="name@cgiar.org"', html)
        self.assertIn('href="/voucher/scan"', html)
        self.assertNotIn('/web/signup', html)
        self.assertNotIn('Powered by', html)
        self.assertNotIn('superuser', html.lower())

    def test_no_signup(self):
        response = self.url_open('/web/signup', allow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        self.assertTrue(response.headers['Location'].endswith('/web/login'))

    def test_wrong_password(self):
        response = self._login('admin', 'not-the-password')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Email or password is incorrect.', response.text)

    def test_portal_user_refused(self):
        response = self._login('guest@example.com', 'guest-pass-123')
        self.assertEqual(response.status_code, 200)
        self.assertIn('This sign-in is for event staff only.', response.text)
        # a wrong password for the same login gives the generic message: no hint the account exists
        response = self._login('guest@example.com', 'wrong')
        self.assertIn('Email or password is incorrect.', response.text)

    def test_staff_login_and_no_portal(self):
        response = self._login('admin', 'admin')
        self.assertIn(response.status_code, (302, 303))
        response = self.url_open('/my', allow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        self.assertTrue(response.headers['Location'].endswith('/odoo'))

    def test_setup(self):
        website = self.env['website'].search([], limit=1)
        website.write({'auth_signup_uninvited': 'b2c', 'logo': website._default_logo()})
        self.env['website']._ilri_staff_only_setup()
        self.assertEqual(website.auth_signup_uninvited, 'b2b')
        self.assertEqual(self.env['ir.config_parameter'].sudo().get_param('auth_signup.invitation_scope'), 'b2b')
        self.assertNotEqual(website.logo, website._default_logo())
