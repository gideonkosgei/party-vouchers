"""'One QR for entry, meal and drinks': the admission QR (or its 5-digit code) checks the guest in at
the gate, serves a meal at the food counter and drinks at the bar; the ticket prints no voucher QRs."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import Form, TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestOneQr(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=5),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 3, 'ilri_voucher_layout': 'one_qr',
        })
        cls.reg = cls.env['event.registration'].create({
            'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'state': 'open', 'drink_preference': 'beer'})
        cls.desk = new_test_user(cls.env, login='ilri_oneqr_desk', groups='base.group_user,event.group_event_registration_desk')
        Station = cls.env['ilri.voucher.station']
        cls.gate = Station.create({'name': 'Gate', 'station_type': 'gate'})
        cls.bar = Station.create({'name': 'Bar 1', 'station_type': 'bar'})
        cls.food = Station.create({'name': 'Food A', 'station_type': 'food'})
        cls.Scan = cls.env['ilri.voucher.redemption'].with_user(cls.desk)

    def scan(self, station, code=None, **kw):
        return self.Scan.redeem(code or self.reg._ilri_token('admit').short_code, None, station.id,
                                event_id=self.event.id, **kw)

    def test_one_code_everywhere(self):
        self.assertEqual(self.scan(self.gate)['status'], 'checked_in')
        r = self.scan(self.food)
        self.assertEqual((r['status'], r['allowance']['checked_in']), ('meal_redeemed', True), "Entry tile: checked in")
        self.assertEqual(self.scan(self.food)['status'], 'already_redeemed')
        self.assertEqual(self.scan(self.bar)['status'], 'choose_drink', "the bar asks which drink first")
        r = self.scan(self.bar, beverage='beer', quantity=2)
        self.assertEqual((r['severity'], r['status']), ('success', 'drink_redeemed'))
        # the QR link works the same as the 5-digit code
        r = self.scan(self.bar, code=self.reg._ilri_token('admit')._ilri_url(), quantity=1)
        self.assertEqual(r['status'], 'drink_final')
        self.reg.invalidate_recordset()
        self.assertEqual((self.reg.state, self.reg.meal_count, self.reg.drinks_count), ('done', 1, 3))
        self.assertEqual(self.scan(self.gate)['status'], 'already_checked_in')

    def test_no_station_means_check_in(self):
        self.assertEqual(self.Scan.redeem(self.reg._ilri_token('admit').short_code, None, None,
                                          event_id=self.event.id)['status'], 'checked_in')
        r = self.Scan.redeem(self.reg._ilri_token('admit').short_code, 'meal', None, event_id=self.event.id)
        self.assertEqual(r['status'], 'meal_redeemed', "a scanner set to Meal serves a meal")

    def test_separate_vouchers_still_refuse_the_admission_qr_at_the_bar(self):
        self.event.ilri_voucher_layout = 'separate'
        r = self.scan(self.bar)
        self.assertEqual((r['status'], r['title']), ('wrong_station', 'ADMISSION TICKET, NOT A VOUCHER'))

    def test_ticket_has_no_meal_and_drinks_part(self):
        values = self.reg._ilri_ticket_values()
        self.assertTrue(values['one_qr'])
        self.assertEqual((values['vouchers'], values['voucher_rows']), ([], []))
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        html = report._render_qweb_html(report.report_name, self.reg.ids)[0].decode()
        self.assertIn('o_ilri_premium', html, "one QR events print the premium ticket")
        self.assertIn('One code for everything.', html)
        for gone in ('o_ilri_cut', 'o_ilri_voucher_inner', 'o_ilri_served_box', 'TEAR ALONG', 'o_ilri_barcode_main'):
            self.assertNotIn(gone, html)

    # ------------------------------------------------------------ meals and drinks before check-in
    def test_before_checkin_allowed(self):
        self.event.ilri_before_checkin = 'allow'
        self.assertEqual(self.scan(self.food)['status'], 'meal_redeemed')
        self.assertEqual(self.reg.state, 'open', "served without a check-in")

    def test_before_checkin_check_in_here(self):
        self.event.ilri_before_checkin = 'check_in_here'
        r = self.scan(self.food)
        self.assertEqual((r['status'], r['actions'][0]), ('not_checked_in', 'check_in_and_serve'))
        self.assertEqual(self.scan(self.food, check_in=True)['status'], 'meal_redeemed')
        self.assertEqual(self.reg.state, 'done')

    def test_before_checkin_refused(self):
        self.event.ilri_before_checkin = 'refuse'
        r = self.scan(self.food, check_in=True)
        self.assertEqual((r['status'], r['severity'], r['title']),
                         ('checkin_required', 'rejected', 'CHECK IN AT THE GATE FIRST'))
        self.assertEqual(self.reg.meal_count, 0)
        self.assertEqual(self.scan(self.gate)['status'], 'checked_in')
        self.assertEqual(self.scan(self.food)['status'], 'meal_redeemed')

    def test_old_switch_still_works(self):
        self.event.ilri_require_checkin = True
        self.assertEqual(self.event.ilri_before_checkin, 'check_in_here')
        self.event.ilri_require_checkin = False
        self.assertEqual(self.event.ilri_before_checkin, 'allow')

    def test_print_wizard_sets_the_vouchers(self):
        wizard = self.env['ilri.event.ticket.print'].create({'event_id': self.event.id, 'voucher_layout': 'separate'})
        self.assertEqual(self.event.ilri_voucher_layout, 'separate')
        wizard.voucher_layout = 'one_qr'
        self.assertEqual(self.event.ilri_voucher_layout, 'one_qr')

    def test_defaults_one_qr_and_six_per_page(self):
        event = self.env['event.event'].create({'name': 'New party', 'date_begin': self.event.date_begin,
                                                'date_end': self.event.date_end})
        self.assertEqual(event.ilri_voucher_layout, 'one_qr', "new events: one QR for entry, meal and drinks")
        Wizard = self.env['ilri.event.ticket.print'].with_context(default_event_id=event.id)
        wizard = Wizard.create({})
        self.assertEqual(wizard.per_page, '6')
        event.ilri_voucher_layout = 'separate'
        self.assertEqual(Wizard.create({}).per_page, '1', "vouchers need the full A4 ticket")
        self.assertEqual(self.env['ilri.event.ticket.print'].create({'event_id': self.event.id}).per_page, '6',
                         "follows the chosen event, not the dashboard's")
        self.assertEqual(self.env['ilri.event.ticket.print'].create({'event_id': event.id}).per_page, '1')
        with Form(Wizard) as form:
            form.per_page = '6'
            form.voucher_layout = 'combined'
            self.assertEqual(form.per_page, '1')
            form.voucher_layout = 'one_qr'
            self.assertEqual(form.per_page, '6')

    def test_comp_tickets_print_six_per_page(self):
        wizard = self.env['ilri.voucher.comp.wizard'].create({
            'event_id': self.event.id, 'issue_mode': 'batch', 'batch_label': 'DJ crew', 'batch_count': 3, 'category': 'performer',
            'approved_by': self.env.user.id})
        action = wizard.action_generate_print()
        self.assertEqual(action['report_name'], 'ilri_event_voucher.ilri_tickets_6up')
        batch = self.env['ilri.voucher.comp.batch'].search([('event_id', '=', self.event.id)], limit=1)
        self.assertEqual(batch.action_print()['report_name'], 'ilri_event_voucher.ilri_tickets_6up')
        self.event.ilri_voucher_layout = 'separate'
        self.assertEqual(batch.action_print()['report_name'],
                         'event.event_registration_report_template_full_page_ticket')

    def test_six_eight_ten_per_page(self):
        regs = self.reg | self.env['event.registration'].create([
            {'event_id': self.event.id, 'name': 'Guest %s' % i, 'state': 'open'} for i in range(10)])
        wizard = self.env['ilri.event.ticket.print'].create({'event_id': self.event.id, 'per_page': '8'})
        action = wizard.action_print()
        self.assertEqual(action['report_name'], 'ilri_event_voucher.ilri_tickets_8up')
        report = self.env.ref('ilri_event_voucher.action_report_ilri_tickets_10up')
        html = report._render_qweb_html(report.report_name, regs.ids)[0].decode()
        self.assertEqual(html.count('class="o_ilri_page o_ilri_premium"'), 11)
        self.assertEqual(html.count('o_ilri_sheet o_ilri_sheet_10'), 2, "11 tickets: two sheets of 10")
        self.assertEqual(html.count('o_ilri_sheet_cut_h o_ilri_sheet_cut_h'), 2 * 4, "4 cut lines between 5 rows")
        self.event.ilri_voucher_layout = 'separate'
        with self.assertRaisesRegex(UserError, 'no room for meal and drinks vouchers'):
            wizard.action_print()
