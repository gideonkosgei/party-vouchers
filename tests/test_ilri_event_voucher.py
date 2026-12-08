from datetime import datetime

from odoo import http
from odoo.exceptions import UserError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestIlriEventVoucher(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        # scans in a test run share one timestamp (no repeat-scan window), and test events lie in the future
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        venue = cls.env['res.partner'].create({'name': 'ILRI Campus', 'street': 'Old Naivasha Road'})
        cls.event = cls.env['event.event'].create({
            'ilri_voucher_layout': 'separate',   # these tests use the tear-off vouchers
            'name': 'Staff Party',
            'date_begin': datetime(2024, 12, 13, 7, 30),   # 10:30 in Nairobi
            'date_end': datetime(2024, 12, 13, 20, 0),
            'date_tz': 'Africa/Nairobi',
            'address_id': venue.id,
        })
        cls.registration = cls.env['event.registration'].create({
            'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'email': 'amina@example.org',
        })
        cls.desk_user = cls.env['res.users'].create({
            'name': 'Desk', 'login': 'ilri_desk_test',
            'groups_id': [(6, 0, [cls.env.ref('base.group_user').id,
                                  cls.env.ref('event.group_event_registration_desk').id])],
        })

    def _redeem(self, code):
        return self.env['event.registration'].with_user(self.desk_user)._ilri_redeem_voucher(code)

    def test_redeem_meal_then_drinks(self):
        reg, voucher = self._redeem(self.registration.barcode + '-MEAL')
        self.assertEqual((reg, voucher), (self.registration, 'meal'))
        self.assertTrue(self.registration.meal_redeemed)
        self.assertTrue(self.registration.meal_redeemed_at)
        self.assertFalse(self.registration.drinks_redeemed)

        self._redeem(self.registration.barcode + '-drinks')  # suffix is case-insensitive
        self.assertTrue(self.registration.drinks_redeemed)

    def test_redeem_twice_is_refused(self):
        self._redeem(self.registration.barcode + '-MEAL')
        with self.assertRaisesRegex(UserError, 'already redeemed at'):
            self._redeem(self.registration.barcode + '-MEAL')

    def test_invalid_codes(self):
        with self.assertRaisesRegex(UserError, 'not a ticket or voucher code'):
            self._redeem(self.registration.barcode + '-CAKE')
        with self.assertRaisesRegex(UserError, 'not a ticket or voucher code'):
            self._redeem('0000000000-MEAL')
        # the admission ticket checks the attendee in, once
        self.assertEqual(self._redeem(self.registration.barcode), (self.registration, 'checkin'))
        self.assertEqual(self.registration.state, 'done')
        with self.assertRaisesRegex(UserError, 'already checked in'):
            self._redeem(self.registration.barcode)

    def test_cancelled_registration_is_refused(self):
        self.registration.action_cancel()
        with self.assertRaisesRegex(UserError, 'cancelled'):
            self._redeem(self.registration.barcode + '-MEAL')

    def test_ticket_values(self):
        values = self.registration._ilri_ticket_values()
        self.assertEqual(values['headline_solid'], 'Staff')
        self.assertEqual(values['headline_outline'], 'Party')
        self.assertEqual(values['year'], '2024')
        self.assertEqual(values['date_str'], 'Friday, 13 December 2024')
        self.assertEqual(values['time_str'], '10:30 AM till late')
        self.assertEqual(values['venue_lines'], ['ILRI Campus', 'Old Naivasha Road'])
        self.assertEqual(values['ticket_code'], 'ILRI-SP24-%04d' % self.registration.id)
        meal, drinks = values['vouchers']
        # the QR codes carry /v/<token> links; the old plain codes are kept for reference only
        self.assertEqual(meal['code'], self.registration._ilri_token('meal')._ilri_url())
        self.assertEqual(drinks['code'], self.registration._ilri_token('drinks')._ilri_url())
        self.assertEqual(meal['legacy_code'], self.registration.barcode + '-MEAL')
        self.assertTrue(meal['qr'].startswith('data:image/png;base64,'))
        self.assertEqual(values['voucher_size'], 'normal')

    def test_full_page_ticket_report_uses_ilri_design(self):
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        self.assertEqual(report.paperformat_id, self.env.ref('ilri_event_voucher.paperformat_ilri_ticket'))
        html = report._render_qweb_html(report.report_name, self.registration.ids)[0].decode()
        for expected in ('o_ilri_ticket', 'ADMIT ONE', 'AMINA WANJIRU',
                         self.registration._ilri_token('drinks')._ilri_url(), 'Friday, 13 December 2024'):
            self.assertIn(expected, html)
        # No info strip any more; each voucher card carries the name, the ticket code and a SERVED box.
        for gone in ('GEN Z EDITION', 'KNOW BEFORE YOU GO', 'SERVE THE LOOK', '#ILRIStaffParty'):
            self.assertNotIn(gone, html)
        self.assertEqual(html.count('class="o_ilri_served"'), 2)
        self.assertEqual(html.count('ILRI-SP24-%04d' % self.registration.id), 3)   # stub + 2 vouchers


@tagged('post_install', '-at_install')
class TestIlriRedeemPage(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        # scans in a test run share one timestamp (no repeat-scan window), and test events lie in the future
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        cls.event = cls.env['event.event'].create({
            'ilri_voucher_layout': 'separate',   # these tests use the tear-off vouchers
            'name': 'Staff Party', 'date_begin': datetime(2024, 12, 13, 7, 30), 'date_end': datetime(2024, 12, 13, 20, 0),
        })
        cls.registration = cls.env['event.registration'].create({'event_id': cls.event.id, 'name': 'Brian Otieno'})
        new_test_user(cls.env, login='ilri_desk', groups='base.group_user,event.group_event_registration_desk')
        new_test_user(cls.env, login='ilri_plain', groups='base.group_user')

    def _post(self, code):
        return self.url_open('/ilri_voucher/redeem', data={'code': code, 'csrf_token': http.Request.csrf_token(self)})

    def test_page_requires_registration_desk_group(self):
        self.authenticate('ilri_plain', 'ilri_plain')
        self.assertEqual(self.url_open('/ilri_voucher/redeem').status_code, 403)

    def test_redeem_over_http(self):
        self.authenticate('ilri_desk', 'ilri_desk')
        page = self.url_open('/ilri_voucher/redeem')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Redeem Vouchers', page.text)

        response = self._post(self.registration.barcode + '-MEAL')
        self.assertIn('Meal voucher redeemed for Brian Otieno', response.text)
        self.assertTrue(self.registration.meal_redeemed)

        response = self._post(self.registration.barcode + '-MEAL')
        self.assertIn('already redeemed at', response.text)

    def test_combined_voucher_asks_meal_or_drink(self):
        self.event.write({'ilri_voucher_layout': 'combined', 'ilri_drinks_allowance': 2})
        bar = self.env['ilri.voucher.station'].create({'name': 'Test bar', 'station_type': 'bar'})
        self.authenticate('ilri_desk', 'ilri_desk')
        code = self.registration.barcode + '-ALL'
        response = self._post(code)
        self.assertIn('choose what to redeem', response.text)
        self.assertIn('Redeem drink', response.text)
        response = self.url_open('/ilri_voucher/redeem', data={
            'code': code, 'choice': 'drinks', 'csrf_token': http.Request.csrf_token(self)})
        self.assertIn('Drink 1 of 2 redeemed for Brian Otieno', response.text)
        self.assertIn('Drinks 1 / 2', response.text)
        # a bar scanner redeems drinks straight away
        response = self.url_open('/ilri_voucher/redeem', data={
            'code': code, 'station_id': str(bar.id), 'csrf_token': http.Request.csrf_token(self)})
        self.assertIn('Drink 2 of 2 redeemed', response.text)
