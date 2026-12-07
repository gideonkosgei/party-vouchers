"""The website home page (/): the published event's theme, date, time and venue, Odoo's header and
footer hidden on this page only, and Sign in / My account."""
from datetime import datetime

from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestHomePage(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['event.event'].search([]).website_published = False
        venue = cls.env['res.partner'].create({'name': 'Kibaki Grounds', 'city': 'ILRI Nairobi Campus'})
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'ilri_theme': 'One ILRI, | Many Cultures!', 'date_tz': 'Africa/Nairobi',
            'date_begin': datetime(2030, 12, 13, 9, 0), 'date_end': datetime(2030, 12, 13, 16, 0),
            'address_id': venue.id, 'website_published': True})

    def test_values(self):
        self.assertEqual(self.env['event.event']._ilri_home_event(), self.event)
        self.assertEqual(self.event._ilri_home_values(), {
            'year': '2030', 'theme_lines': ['One ILRI,', 'Many Cultures!'], 'date': 'Friday, 13 December 2030',
            'time': '12:00 noon – 7:00 pm', 'venue': 'Kibaki Grounds, ILRI Nairobi Campus'})
        self.event.ilri_theme = False
        self.assertEqual(self.event._ilri_home_values()['theme_lines'], ['Staff Party'])

    def test_page_signed_out_and_in(self):
        html = self.url_open('/').text
        self.assertIn('o_ilri_home', html)
        self.assertIn('<title>ILRI Staff Celebration 2026</title>', html)
        self.assertIn('Many Cultures!', html)
        self.assertIn('Friday, 13 December 2030', html)
        self.assertIn('href="/web/login"', html)
        self.assertRegex(html, r'id="top"[^>]*d-none', "Odoo's header is hidden on the home page")
        self.assertRegex(html, r'id="bottom"[^>]*d-none', "Odoo's footer (and Powered by Odoo) is hidden")
        self.authenticate('admin', 'admin')
        self.assertIn('My account', self.url_open('/').text)

    def test_other_pages_keep_header_and_footer(self):
        html = self.url_open('/contactus').text
        self.assertNotRegex(html, r'id="top"[^>]*d-none')
        self.assertNotIn('class="o_ilri_home"', html, "the home page layout is not used on other pages")
        self.assertIn('o_ilri_site_footer', html)
        self.assertNotIn('Powered by', html)
