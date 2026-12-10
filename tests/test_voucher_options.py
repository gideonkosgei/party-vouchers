from datetime import datetime

from odoo.exceptions import UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.ilri_event_voucher.models.event_registration import IlriStationRequired


@tagged('post_install', '-at_install')
class TestVoucherOptions(TransactionCase):
    """Drinks per beverage, per-drink and combined vouchers, and the per-person figures."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        # scans in a test run share one timestamp (no repeat-scan window), and test events lie in the future
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        cls.event = cls.env['event.event'].create({
            'ilri_voucher_layout': 'separate',   # these tests use the tear-off vouchers
            'name': 'Staff Party', 'date_begin': datetime(2030, 12, 13, 13), 'date_end': datetime(2030, 12, 13, 20),
            'ilri_drinks_allowance': 1,
            'ilri_drink_allowance_ids': [(0, 0, {'beverage': 'Beer', 'drinks': 4}),
                                         (0, 0, {'beverage': 'Juice', 'drinks': 2}),
                                         (0, 0, {'beverage': 'Wine', 'drinks': 1})],
        })
        Registration = cls.env['event.registration']
        cls.beer, cls.juice, cls.other = Registration.create([
            {'event_id': cls.event.id, 'name': 'Mak', 'drink_preference': 'beer'},
            {'event_id': cls.event.id, 'name': 'Jo', 'beverage_preference': 'Juice/Soda'},   # old free text still maps
            {'event_id': cls.event.id, 'name': 'Al'},   # not specified: the event default
        ])

    def _redeem(self, reg, suffix, station=None):
        return self.env['event.registration']._ilri_redeem_voucher(f'{reg.barcode}-{suffix}', station)

    def test_allowance_follows_beverage(self):
        self.assertEqual((self.beer.drinks_allowance, self.juice.drinks_allowance, self.other.drinks_allowance),
                         (4, 2, 1))
        self.event.ilri_drink_allowance_ids.filtered(lambda l: l.beverage == 'Beer').drinks = 3
        self.assertEqual(self.beer.drinks_allowance, 3)
        self.juice.drink_preference = 'wine'
        self.assertEqual(self.juice.drinks_allowance, 1)

    def test_single_drinks_voucher_scanned_per_drink(self):
        self.event.ilri_dessert_mode = 'none'   # meal and drinks only (dessert: test_dessert)
        self._redeem(self.juice, 'MEAL')
        self._redeem(self.juice, 'DRINKS')
        self.assertEqual((self.juice.drinks_progress, self.juice.redemption_status), ('1 / 2', 'partial'))
        self.assertEqual(self.juice._ilri_redemption_message('drinks'), 'Drink 1 of 2 redeemed for Jo.')
        self._redeem(self.juice, 'DRINKS')
        self.assertEqual((self.juice.drinks_remaining, self.juice.redemption_status), (0, 'done'))
        with self.assertRaisesRegex(UserError, 'All 2 drinks for Jo are used'):
            self._redeem(self.juice, 'DRINKS')
        # the refused scan is logged too, as rejected
        self.assertEqual(self.juice.ilri_redemption_ids.sorted('id').mapped('state'),
                         ['valid', 'valid', 'valid', 'rejected'])

    def test_meal_and_one_drink_example(self):
        """The 'redeemed the meal and only one drink' case, as the per-person screen shows it."""
        self._redeem(self.beer, 'MEAL')
        self._redeem(self.beer, 'DRINKS')
        self.assertTrue(self.beer.meal_redeemed)
        self.assertEqual((self.beer.drinks_count, self.beer.drinks_remaining, self.beer.drinks_progress),
                         (1, 3, '1 / 4'))
        board = self.env['event.registration'].action_ilri_redemption_board(self.event.id)
        self.assertEqual(board['context']['search_default_event_id'], self.event.id)

    def test_per_drink_vouchers(self):
        self.event.ilri_drinks_voucher_mode = 'per_drink'
        vouchers = self.beer._ilri_vouchers()
        self.assertEqual([v['code'].split('-')[-1] for v in vouchers], ['MEAL', 'D1', 'D2', 'D3', 'D4'])
        layout = self.beer._ilri_voucher_layout()
        self.assertEqual((len(layout['voucher_rows']), layout['voucher_size']), (2, 'compact'))
        self._redeem(self.beer, 'D2')
        with self.assertRaisesRegex(UserError, 'Drink voucher 2 for Mak was already redeemed'):
            self._redeem(self.beer, 'd2')
        with self.assertRaisesRegex(UserError, 'not valid'):
            self._redeem(self.beer, 'D5')
        self._redeem(self.beer, 'D1')
        self.assertEqual(self.beer.drinks_count, 2)
        # juice drinker: meal + 2 drinks -> 2x2 grid of medium cards; meal + drinks voucher: one row of tall cards
        self.assertEqual(self.juice._ilri_voucher_layout()['voucher_size'], 'medium')
        self.event.ilri_drinks_voucher_mode = 'single'
        self.assertEqual(self.juice._ilri_voucher_layout()['voucher_size'], 'normal')

    def test_per_drink_limit(self):
        with self.assertRaises(ValidationError):
            self.event.write({'ilri_drinks_voucher_mode': 'per_drink',
                              'ilri_drink_allowance_ids': [(0, 0, {'beverage': 'Gin', 'drinks': 9})]})

    def test_combined_voucher_needs_station(self):
        self.event.ilri_voucher_layout = 'combined'
        vouchers = self.beer._ilri_vouchers()
        self.assertEqual(len(vouchers), 1)
        self.assertTrue(vouchers[0]['code'].endswith('-ALL'))
        self.assertIn('1 meal and 4 drinks (Beer)', vouchers[0]['desc'])
        with self.assertRaises(IlriStationRequired):
            self._redeem(self.beer, 'ALL')
        self._redeem(self.beer, 'ALL', 'meal')
        self._redeem(self.beer, 'ALL', 'drinks')
        self.assertEqual((self.beer.meal_count, self.beer.drinks_count), (1, 1))
        with self.assertRaisesRegex(UserError, 'already redeemed'):
            self._redeem(self.beer, 'ALL', 'meal')

    def test_station_mismatch_is_refused(self):
        with self.assertRaisesRegex(UserError, 'This is a MEAL voucher, not drink'):
            self._redeem(self.other, 'MEAL', 'drinks')
        bar = self.env['ilri.voucher.station'].create({'name': 'Bar 9', 'station_type': 'bar'})
        result = self.env['ilri.voucher.redemption'].redeem(self.other.barcode + '-MEAL', None, bar.id)
        self.assertEqual(result['reason'], 'wrong_station')
        self.assertIn('this scanner is set to the bar station', result['message'])

    def test_deleting_a_scan_gives_the_voucher_back(self):
        self._redeem(self.other, 'DRINKS')
        self.assertEqual(self.other.drinks_remaining, 0)
        self.other.ilri_redemption_ids.unlink()
        self.assertEqual((self.other.drinks_remaining, self.other.redemption_status), (1, 'none'))

    def test_load_beverages(self):
        self.event.ilri_drink_allowance_ids.unlink()
        self.event.action_ilri_load_beverages()
        self.assertEqual(sorted(self.event.ilri_drink_allowance_ids.mapped('beverage')),
                         ['Beer', 'Juice / Soda'])   # the options attendees chose (Al chose none)

    def test_ticket_renders_every_layout(self):
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        for layout, mode, expected in (('separate', 'single', 2), ('separate', 'per_drink', 5), ('combined', 'single', 1)):
            self.event.write({'ilri_voucher_layout': layout, 'ilri_drinks_voucher_mode': mode})
            html = report._render_qweb_html(report.report_name, self.beer.ids)[0].decode()
            self.assertEqual(html.count('class="o_ilri_voucher_inner'), expected, (layout, mode))
