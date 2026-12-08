"""The printed ticket: venue, badge, meal and drink vouchers with one SERVED box per item, one A4 page."""
import re
import shutil
from datetime import datetime
from unittest import skipIf

from odoo.tests import HttpCase, tagged
from odoo.tools import config


@tagged('post_install', '-at_install')
class TestTicket(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://events.ilri.org')
        cls.venue = cls.env['res.partner'].create({'name': 'Tamarind Gardens', 'street': 'Langata Road',
                                                   'city': 'Nairobi'})
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': datetime(2030, 12, 13, 13), 'date_end': datetime(2030, 12, 13, 20),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 4, 'address_id': cls.venue.id,
        })
        Reg = cls.env['event.registration']
        cls.reg = Reg.create({'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'state': 'open',
                              'meal_preference': 'veg', 'drink_preference': 'beer'})
        cls.long = Reg.create({
            'event_id': cls.event.id, 'state': 'open',
            'name': 'Dr. Wanjiku Nyambura-Kamau Ochieng Abdirahman Mwangi-Odhiambo'})
        cls.report = cls.env.ref('event.action_report_event_registration_full_page_ticket')

    def test_venue_is_the_event_address(self):
        self.assertEqual(self.reg._ilri_ticket_values()['venue_lines'], ['Tamarind Gardens', 'Langata Road'])
        company = self.env.company.partner_id
        company.write({'street': 'Old Naivasha Road', 'city': 'Nairobi'})
        self.event.address_id = company
        lines = self.reg._ilri_ticket_values()['venue_lines']
        self.assertNotIn(company.name, lines, "never the company's name")
        self.assertEqual(lines, ['Old Naivasha Road', 'Nairobi'])
        self.assertTrue(self.event.ilri_venue_warning)

    def test_vouchers_and_badges(self):
        values = self.reg._ilri_ticket_values()
        self.assertEqual(values['badge'], 'STAFF')
        meal, drinks = values['vouchers']
        self.assertEqual((meal['title'], meal['desc'], meal['served']), ('MEAL × 1', 'Serve: Vegetarian plate', 1))
        self.assertEqual((drinks['title'], drinks['desc'], drinks['served']),
                         ('DRINKS × 4', 'Preference: Beer (choose at first drink)', 4))
        self.assertTrue(meal['token'] and drinks['token'], "short codes under the QR codes")
        # missing preferences
        meal, drinks = self.long._ilri_ticket_values()['vouchers']
        self.assertEqual(meal['desc'], 'Serve: preference not specified')
        self.assertEqual(drinks['desc'], 'Preference: not specified (choose at first drink)')
        self.long.is_comp = True
        self.assertEqual(self.long._ilri_ticket_values()['badge'], 'COMP')

    def test_html(self):
        html = self.report._render_qweb_html(self.report.report_name, self.reg.ids)[0].decode()
        self.assertEqual(html.count('class="o_ilri_served_box"'), 4, "one box per drink (the meal has its own)")
        self.assertIn('o_ilri_staff_badge', html)
        self.assertIn(self.reg._ilri_token('drinks').token, html)
        self.assertNotIn('text-stroke', html)

    @skipIf(not shutil.which('wkhtmltopdf'), "wkhtmltopdf is not installed")
    def test_one_a4_page(self):
        # wkhtmltopdf loads the stylesheets from this test server, not from the public base URL
        self.env['ir.config_parameter'].sudo().set_param('report.url', 'http://127.0.0.1:%s' % config['http_port'])
        for reg in (self.reg, self.long):
            pdf, _kind = self.report.with_context(force_report_rendering=True)._render_qweb_pdf(
                self.report.report_name, reg.ids)
            pages = len(re.findall(rb'/Type\s*/Page[^s]', pdf))
            self.assertEqual(pages, 1, "%s: the ticket is exactly one A4 page" % reg.name)

    @skipIf(not shutil.which('wkhtmltopdf'), "wkhtmltopdf is not installed")
    def test_several_per_page(self):
        self.env['ir.config_parameter'].sudo().set_param('report.url', 'http://127.0.0.1:%s' % config['http_port'])
        regs = self.reg | self.long | self.reg.copy({'name': 'Third Guest'})
        for xmlid, sheets in (('ilri_event_voucher.action_report_ilri_tickets_2up', 2),
                              ('ilri_event_voucher.action_report_ilri_tickets_4up', 1)):
            report = self.env.ref(xmlid)
            html = report._render_qweb_html(report.report_name, regs.ids)[0].decode()
            self.assertEqual(html.count('class="o_ilri_page"'), 3, "every ticket is on the sheet")
            pdf, _kind = report.with_context(force_report_rendering=True)._render_qweb_pdf(report.report_name, regs.ids)
            self.assertEqual(len(re.findall(rb'/Type\s*/Page[^s]', pdf)), sheets, xmlid)

    def test_print_wizard_per_page(self):
        wizard = self.env['ilri.event.ticket.print'].create({'event_id': self.event.id, 'per_page': '4'})
        action = wizard.action_print()
        self.assertEqual(action['report_name'], 'ilri_event_voucher.ilri_tickets_4up')
        wizard.per_page = '1'
        self.assertEqual(wizard.action_print()['report_name'],
                         'event.event_registration_report_template_full_page_ticket')

    def test_admission_barcode_for_the_desk_scanner(self):
        """The registration desk has a 1D barcode scanner: the stub carries a Code128 of the 5-digit short code."""
        values = self.reg._ilri_ticket_values()
        code = self.reg._ilri_token('admit').short_code
        self.assertTrue(values['barcode_main'].startswith('data:image/png;base64,'))
        html = self.report._render_qweb_html(self.report.report_name, self.reg.ids)[0].decode()
        self.assertIn('data-barcode-value="%s"' % code, html)
        # what the scanner types checks the guest in at Odoo's Registration Desk
        self.assertEqual(self.env['event.registration'].register_attendee(code, self.event.id)['id'], self.reg.id)


@tagged('post_install', '-at_install')
class TestPremiumTicket(HttpCase):
    """The premium ticket of 'One QR for entry, meal and drinks' events."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://events.ilri.org')
        cls.venue = cls.env['res.partner'].create({'name': 'Tamarind Gardens', 'city': 'Nairobi', 'street': 'Langata Road'})
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': datetime(2030, 12, 13, 16), 'date_end': datetime(2030, 12, 13, 21),
            'date_tz': 'Africa/Nairobi', 'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 4,
            'address_id': cls.venue.id, 'ilri_voucher_layout': 'one_qr',
        })
        Reg = cls.env['event.registration']
        cls.reg = Reg.create({'event_id': cls.event.id, 'name': 'Robert Mugambi', 'state': 'open',
                              'meal_preference': 'veg', 'drink_preference': 'wine'})
        cls.long = Reg.create({'event_id': cls.event.id, 'state': 'open', 'name': 'Wanjiku Nyambura-Kamau Ochieng'})
        cls.report = cls.env.ref('event.action_report_event_registration_full_page_ticket')

    def test_values(self):
        # the spec's event: Friday 11 December 2026, 12:00-19:00 in Nairobi (UTC+3)
        self.event.write({'date_begin': datetime(2026, 12, 11, 9), 'date_end': datetime(2026, 12, 11, 16),
                          'ilri_theme': 'One ILRI, | Many Cultures!'})
        v = self.reg._ilri_ticket_values()
        self.assertTrue(v['premium'])
        self.assertEqual((v['year'], v['date_short'], v['time_range']), ('2026', 'Fri, 11 Dec 2026', '12 noon – 7 pm'))
        self.assertEqual((v['headline_size'], v['headline_solid'], v['headline_italic']),
                         (54, ['One ILRI,'], ['Many', 'Cultures!']), "One ILRI, never wraps; Many / Cultures!")
        self.assertEqual(v['venue_lines'], ['Tamarind Gardens', 'Nairobi'])
        self.assertEqual(v['number'], '%04d' % self.reg.id)
        self.assertEqual((v['name_size'], v['name_lines']), (28, ['Robert Mugambi']))
        self.assertEqual(v['meal_text'], '1 meal')
        self.assertFalse(v['barcode_main'], "no voucher barcode; the stub's Code 128 is barcode_ink")
        self.assertTrue(v['qr_ink'].startswith('data:image/png;base64,'))
        # 30 characters: 22pt, two lines at most
        v = self.long._ilri_ticket_values()
        self.assertEqual(v['name_size'], 22)
        self.assertEqual(len(v['name_lines']), 2)
        self.assertEqual(v['name_lines'], ['Wanjiku Nyambura-', 'Kamau Ochieng'], "a break after the hyphen")

    def test_times_theme_and_meals(self):
        from odoo.addons.ilri_event_voucher.models.event_registration import _ilri_text_mm
        for begin, end, text in ((datetime(2026, 12, 11, 15, 30), datetime(2026, 12, 11, 21), '6:30 pm – 12 midnight'),
                                 (datetime(2026, 12, 11, 6), datetime(2026, 12, 11, 6, 45), '9 am – 9:45 am')):
            self.event.write({'date_begin': begin, 'date_end': end})
            self.assertEqual(self.reg._ilri_ticket_values()['time_range'], text)
        # no theme: the event name; a long one shrinks, then takes two lines, never wider than the panel
        self.event.ilri_theme = False
        self.assertEqual(self.reg._ilri_ticket_values()['headline_solid'], ['Staff Party'])
        self.event.name = 'International Livestock Research Institute End of Year Party'
        v = self.reg._ilri_ticket_values()
        self.assertLessEqual(len(v['headline_solid']), 2)
        for line in v['headline_solid']:
            self.assertLessEqual(_ilri_text_mm(line, 'CormorantGaramond-SemiBold.ttf', v['headline_size']), 80)
        self.reg.meal_allowance = 2
        self.assertEqual(self.reg._ilri_ticket_values()['meal_text'], '2 meals')
        self.reg.meal_allowance = 0
        self.assertEqual(self.reg._ilri_ticket_values()['meal_text'], 'No meal')

    def test_missing_venue_comp_and_company_address(self):
        self.event.address_id = False
        self.long.write({'is_comp': True})
        v = self.long._ilri_ticket_values()
        self.assertEqual(v['venue_lines'], [])
        html = self.report._render_qweb_html(self.report.report_name, self.long.ids)[0].decode()
        self.assertNotIn('VENUE', html, "no venue: no label either")
        self.event.address_id = self.env.company.partner_id
        self.assertNotIn(self.env.company.name, self.long._ilri_ticket_values()['venue_lines'], "never the company name")

    def test_html(self):
        html = self.report._render_qweb_html(self.report.report_name, self.reg.ids)[0].decode()
        for text in ('ILRI KENYA', 'END-OF-YEAR STAFF CELEBRATION', 'ADMIT ONE', 'TICKET NO.', 'MANUAL CODE',
                     'GATE', 'FOOD', 'BAR', 'One code for everything · printed or on your phone',
                     self.reg._ilri_token('admit').short_code, self.reg._ilri_ticket_code(), 'ilri_cgiar_logo.png'):
            self.assertIn(text, html)
        for gone in ('o_ilri_barcode_main', 'An evening to celebrate', 'YOUR TICKET INCLUDES', 'ilri_cgiar_logo_white'):
            self.assertNotIn(gone, html)
        # the stub: no STAFF / COMP pill, for staff and comps alike; the short code's barcode under the QR
        self.long.write({'is_comp': True})
        both = self.report._render_qweb_html(self.report.report_name, (self.reg | self.long).ids)[0].decode()
        self.assertNotIn('o_ilri_pt_pill', both)
        self.assertNotIn('COMP', both)
        stub = html[html.index('o_ilri_pt_qrbox'):]
        self.assertLess(stub.index('o_ilri_pt_barcode'), stub.index('o_ilri_pt_code'))
        self.assertLess(stub.index('o_ilri_pt_code'), stub.index('MANUAL CODE'))
        self.assertIn('data-barcode-value="%s"' % self.reg._ilri_token('admit').short_code, html)

    def test_barcode_is_the_short_code(self):
        """Code128 of the 5-digit short code, bars in #2A2320, no human-readable text under the bars."""
        import base64
        import io
        from PIL import Image
        code = self.reg._ilri_token('admit').short_code
        uri = self.reg._ilri_ticket_values()['barcode_ink']
        self.assertTrue(uri.startswith('data:image/png;base64,'))
        image = Image.open(io.BytesIO(base64.b64decode(uri.split(',', 1)[1]))).convert('RGB')
        colours = {c for _n, c in image.getcolors(1 << 16)}
        self.assertIn((0x2A, 0x23, 0x20), colours, "bars in the ticket ink")
        self.assertNotIn((0, 0, 0), colours)
        # the same bars as Odoo's own Code128 of the short code (what /report/barcode draws)
        black = Image.open(io.BytesIO(self.env['ir.actions.report'].barcode(
            'Code128', code, width=79 * 8, height=140, humanreadable=0, quiet=0))).convert('L')
        self.assertEqual(image.size, black.size)
        bars = lambda img, y: [img.getpixel((x, y)) < 128 for x in range(img.width)]
        ink = image.convert('L')
        self.assertEqual(bars(ink, 5), bars(black, 5))
        # no text: every row is the same pattern of bars, top to bottom
        self.assertTrue(all(bars(ink, y) == bars(ink, 5) for y in range(0, image.height, 7)))

    @skipIf(not shutil.which('wkhtmltopdf'), "wkhtmltopdf is not installed")
    def test_one_a4_page_and_fonts(self):
        self.env['ir.config_parameter'].sudo().set_param('report.url', 'http://127.0.0.1:%s' % config['http_port'])
        self.long.write({'is_comp': True})   # 30 characters, a comp, no venue
        self.event.write({'address_id': False, 'ilri_theme': 'One ILRI, | Many Cultures!'})
        for reg in (self.reg, self.long):
            pdf, _kind = self.report.with_context(force_report_rendering=True)._render_qweb_pdf(
                self.report.report_name, reg.ids)
            self.assertEqual(len(re.findall(rb'/Type\s*/Page[^s]', pdf)), 1, "%s: exactly one A4 page" % reg.name)
            for font in (b'ILRI-Cormorant-SemiBold', b'ILRI-Cormorant-Bold', b'ILRI-Cormorant-Italic',
                         b'ILRI-Inter', b'ILRI-Mono-Bold'):
                self.assertIn(font, pdf, "%s is embedded" % font.decode())
