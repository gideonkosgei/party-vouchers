from datetime import datetime, timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestScanStatuses(TransactionCase):
    """One test per status of the scan result catalogue."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=5),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 2,
        })
        cls.other_event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': datetime(2024, 12, 13, 13), 'date_end': datetime(2024, 12, 13, 20),
        })
        Reg = cls.env['event.registration']
        cls.reg = Reg.create({'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'email': 'amina@example.org',
                              'state': 'open', 'meal_preference': 'veg', 'drink_preference': 'juice_soda'})
        cls.old = Reg.create({'event_id': cls.other_event.id, 'name': 'Old Timer', 'state': 'open'})
        cls.desk = new_test_user(cls.env, login='ilri_st_desk', name='Desk Staff',
                                 groups='base.group_user,event.group_event_registration_desk')
        cls.manager = new_test_user(cls.env, login='ilri_st_mgr', name='Manager',
                                    groups='base.group_user,event.group_event_manager')
        Station = cls.env['ilri.voucher.station']
        cls.bar = Station.create({'name': 'Bar 1', 'station_type': 'bar'})
        cls.food = Station.create({'name': 'Food counter A', 'station_type': 'food'})
        cls.gate = Station.create({'name': 'Gate', 'station_type': 'gate'})
        cls.Scan = cls.env['ilri.voucher.redemption']

    def scan(self, suffix, station=None, user=None, **kw):
        code = self.reg.barcode + suffix if suffix is not None else kw.pop('code')
        kw.setdefault('event_id', self.event.id)
        if suffix == '-DRINKS' and 'quantity' not in kw:   # answer WHICH DRINK? / SERVE HOW MANY? (test_drink_serving)
            kw.update(quantity=1, beverage=self.reg.drink_preference)
        return self.Scan.with_user(user or self.desk).redeem(code, kw.pop('voucher_type', None),
                                                            station.id if station else None, **kw)

    def test_success_statuses(self):
        self.event.ilri_dessert_mode = 'none'   # meal and drinks only (dessert: test_dessert)
        r = self.scan('', self.gate)
        self.assertEqual((r['status'], r['severity'], r['title']), ('checked_in', 'success', 'WELCOME, AMINA'))
        r = self.scan('-MEAL', self.food)
        self.assertEqual((r['status'], r['title'], r['subtitle']), ('meal_redeemed', 'MEAL SERVED', 'Serve: Vegetarian plate'))
        r = self.scan('-DRINKS', self.bar)
        self.assertEqual((r['status'], r['title'], r['subtitle']),
                         ('drink_redeemed', 'DRINK 1 OF 2 SERVED', 'Serve: Juice / Soda · 1 drink left'))
        self.assertEqual(r['info'], 'Serve: Juice / Soda')
        r = self.scan('-DRINKS', self.bar)
        self.assertEqual((r['status'], r['title'], r['subtitle']), ('drink_final', 'LAST DRINK SERVED',
                                                                     'Serve: Juice / Soda · drinks allowance fully used'))
        self.assertTrue(r['all_used'])
        self.assertEqual(r['allowance'], {'meal_total': 1, 'meal_left': 0, 'dessert_total': 0, 'dessert_left': 0,
                                          'drink_total': 2, 'drink_left': 0,
                                          'checked_in': True})
        self.assertIn('undo', r['actions'])
        self.assertEqual(self.reg.attendee_status, 'all_used')

    def test_already_redeemed_and_exhausted(self):
        self.event.ilri_dessert_mode = 'none'   # meal wording without the plate/dessert parts (test_dessert)
        self.scan('-MEAL', self.food)
        r = self.scan('-MEAL', self.food)
        self.assertEqual((r['status'], r['severity'], r['title'], r['subtitle']),
                         ('already_redeemed', 'rejected', 'MEAL ALREADY SERVED', r['subtitle']))
        self.assertRegex(r['subtitle'], r"^Served at \d\d:\d\d · Food counter A\. Don't serve another meal\.$")
        self.assertIn('Food counter A · Desk S.', r['voucher_history'][0])
        self.assertEqual(r['last_redemption']['station'], 'Food counter A')
        self.scan('-DRINKS', self.bar)
        self.scan('-DRINKS', self.bar)
        r = self.scan('-DRINKS', self.bar)
        self.assertEqual((r['status'], r['title'], r['subtitle']),
                         ('allowance_exhausted', 'NO DRINKS LEFT', "All 2 juices / sodas already served. Don't serve a drink."))
        self.assertEqual(len(r['voucher_history']), 2)
        self.assertEqual(len([h for h in r['history'] if h['type'] == 'drinks']), 2)
        self.assertEqual((self.reg.meal_count, self.reg.drinks_count), (1, 2))

    def test_already_checked_in(self):
        self.scan('', self.gate)
        r = self.scan('', self.gate)
        self.assertEqual((r['status'], r['title']), ('already_checked_in', 'ALREADY CHECKED IN'))
        self.assertIn('Gate · Desk S.', r['voucher_history'][0])
        self.assertRegex(r['subtitle'], r'^Arrived at \d\d:\d\d · Gate\.$')

    def test_invalid_code(self):
        r = self.scan(None, self.bar, code='HELLO-123')
        self.assertEqual((r['status'], r['severity'], r['title']), ('invalid_code', 'rejected', 'NOT A VALID VOUCHER'))
        self.assertEqual(r['scanned'], 'HELLO-123')
        self.assertEqual(r['code'], 'HELLO-123')
        self.assertTrue(self.Scan.search([('scanned_code', '=', 'HELLO-123'), ('status', '=', 'invalid_code')]))

    def test_wrong_event(self):
        r = self.Scan.with_user(self.desk).redeem(self.old.barcode, 'checkin', self.gate.id, event_id=self.event.id)
        self.assertEqual((r['status'], r['title'], r['subtitle']),
                         ('wrong_event', 'NOT A VALID VOUCHER', 'Ticket for Staff Party 2024'))
        self.event.ilri_accept_other_events = True
        self.other_event.ilri_enforce_hours = False      # that 2024 event is over
        r = self.Scan.with_user(self.desk).redeem(self.old.barcode, 'checkin', self.gate.id, event_id=self.event.id)
        self.assertEqual(r['status'], 'checked_in')

    def test_cancelled(self):
        self.reg.with_user(self.manager).action_ilri_cancel()
        r = self.scan('-MEAL', self.food)
        self.assertEqual((r['status'], r['title']), ('cancelled', 'TICKET CANCELLED'))
        self.assertIn('by Manager', r['subtitle'])
        self.assertEqual(self.reg.attendee_status, 'cancelled')

    def test_comps_served_like_everyone(self):
        comp = self.env['event.registration'].create({
            'event_id': self.event.id, 'name': 'Band', 'state': 'open', 'is_comp': True})
        regular = self.reg
        self.assertEqual((comp.meal_allowance, comp.drinks_allowance),
                         (regular.meal_allowance, regular.drinks_allowance))
        r = self.Scan.with_user(self.desk).redeem(comp.barcode + '-DRINKS', None, self.bar.id, event_id=self.event.id)
        self.assertNotEqual(r['status'], 'not_eligible')

    def test_not_eligible(self):
        comp = self.env['event.registration'].create({
            'event_id': self.event.id, 'name': 'Band', 'state': 'open', 'is_comp': True,
            'ilri_allowance_fixed': True, 'ilri_fixed_meals': 1, 'ilri_fixed_drinks': 0})
        r = self.Scan.with_user(self.desk).redeem(comp.barcode + '-DRINKS', None, self.bar.id, event_id=self.event.id)
        self.assertEqual((r['status'], r['severity'], r['title']), ('not_eligible', 'rejected', 'NO DRINKS IN THIS ALLOWANCE'))

    def test_not_checked_in_then_check_in_and_serve(self):
        self.event.ilri_require_checkin = True
        r = self.scan('-MEAL', self.food)
        self.assertEqual((r['status'], r['severity'], r['actions'][0]), ('not_checked_in', 'attention', 'check_in_and_serve'))
        self.assertEqual(self.reg.meal_count, 0)
        r = self.scan('-MEAL', self.food, check_in=True)
        self.assertEqual(r['status'], 'meal_redeemed')
        self.assertEqual((self.reg.state, self.reg.attendee_status), ('done', 'partly_used'))

    def test_wrong_station_and_manager_override(self):
        r = self.scan('-DRINKS', self.food)
        self.assertEqual((r['status'], r['severity'], r['title']), ('wrong_station', 'attention', 'DRINK VOUCHER AT FOOD COUNTER'))
        self.assertNotIn('override', r['actions'])          # desk staff cannot
        r = self.scan('-DRINKS', self.food, user=self.manager)
        self.assertIn('override', r['actions'])
        with self.assertRaises(AccessError):
            self.scan('-DRINKS', self.food, override_reason='guest in wheelchair')
        r = self.scan('-DRINKS', self.food, user=self.manager, override_reason='guest in wheelchair')
        self.assertEqual(r['status'], 'drink_redeemed')
        scan = self.Scan.browse(r['redemption_id'])
        self.assertEqual((scan.is_override, scan.override_reason), (True, 'guest in wheelchair'))

    def test_duplicate_scan_not_counted(self):
        self.scan('-DRINKS', self.bar)
        self.patch(type(self.Scan), '_ilri_duplicate_window', lambda self, event=None: 5)
        r = self.Scan.with_user(self.desk).redeem(self.reg.barcode + '-DRINKS', None, self.bar.id, event_id=self.event.id)
        self.assertEqual((r['status'], r['severity'], r['title']), ('duplicate_scan', 'attention', 'ALREADY SERVED JUST NOW'))
        self.assertEqual(r['subtitle'], 'You scanned this a few seconds ago. Nothing new was served.')
        self.assertRegex(r['last_line'], r'^1 juice / soda served · \d\d:\d\d · Bar 1 · by you$')
        self.assertEqual(r['actions'][0], 'serve_more')
        # Serve more: the quantity step opens even though the code was just scanned
        r = self.Scan.with_user(self.desk).redeem(self.reg.barcode + '-DRINKS', None, self.bar.id,
                                                  event_id=self.event.id, serve_more=True)
        self.assertEqual(r['status'], 'choose_quantity')
        self.assertEqual(r['subtitle'], 'Already had 1 of 2. Type is locked: Juice / Soda.')
        self.assertEqual(self.reg.drinks_count, 1)
        self.assertEqual(self.reg.ilri_redemption_ids.sorted('id').mapped('status'), ['drink_redeemed', 'duplicate_scan'])

    def test_outside_hours(self):
        self.event.write({'date_begin': fields.Datetime.now() + timedelta(days=2),
                          'date_end': fields.Datetime.now() + timedelta(days=2, hours=5)})
        r = self.scan('-MEAL', self.food)
        self.assertEqual((r['status'], r['title']), ('outside_hours', 'SERVICE NOT OPEN'))
        self.assertTrue(r['subtitle'].startswith('Opens '))
        self.event.ilri_enforce_hours = False
        self.assertEqual(self.scan('-MEAL', self.food)['status'], 'meal_redeemed')

    def test_station_service_window(self):
        self.bar.write({'service_start': 0.0, 'service_end': 0.01})
        with patch.object(type(self.Scan), '_ilri_closed', lambda *a: 'Bar 1 serves 00:00 to 00:00'):
            r = self.scan('-DRINKS', self.bar)
        self.assertEqual(r['status'], 'outside_hours')

    def test_undo(self):
        r = self.scan('-DRINKS', self.bar)
        with self.assertRaises(AccessError):
            self.Scan.with_user(self.manager).undo(r['redemption_id'])
        answer = self.Scan.with_user(self.desk).undo(r['redemption_id'])
        self.assertEqual(answer['allowance']['drink_left'], 2)
        self.assertEqual(self.reg.drinks_count, 0)
        states = self.reg.ilri_redemption_ids.sorted('id').mapped('state')
        self.assertEqual(states, ['reversed', 'undo'])
        with self.assertRaises(UserError):
            self.Scan.with_user(self.desk).undo(r['redemption_id'])

    def test_undo_window_expired(self):
        r = self.scan('-DRINKS', self.bar)
        later = fields.Datetime.now() + timedelta(minutes=1)
        with patch('odoo.fields.Datetime.now', return_value=later):
            with self.assertRaises(UserError):
                self.Scan.with_user(self.desk).undo(r['redemption_id'])


@tagged('post_install', '-at_install')
class TestFourFieldRegistration(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': datetime(2030, 12, 13, 13), 'date_end': datetime(2030, 12, 13, 20),
            'ilri_drink_allowance_ids': [(0, 0, {'beverage': 'Beer', 'drinks': 4})],
        })
        cls.Reg = cls.env['event.registration'].with_context(ilri_register=True, default_event_id=cls.event.id)

    def test_dialog_creates_open_registration_with_allowance(self):
        reg = self.Reg.create({'name': 'Jane Doe', 'email': 'jane@example.org',
                               'meal_preference': 'non_veg', 'drink_preference': 'beer'})
        self.assertEqual((reg.state, reg.ilri_source, bool(reg.barcode)), ('open', 'dialog', True))
        self.assertEqual(reg.drinks_allowance, 4)
        self.assertEqual(reg.ilri_register_note, 'Gets 1 meal & dessert and 4 drinks vouchers.')
        action = reg.action_ilri_register_another()
        self.assertEqual(action['params']['message'], 'Jane Doe registered')
        self.assertEqual(action['params']['next']['res_model'], 'event.registration')

    def test_email_validation_and_duplicates(self):
        reg = self.Reg.new({'name': 'X', 'email': 'not-an-email', 'event_id': self.event.id})
        self.assertTrue(reg.ilri_email_error)
        self.Reg.create({'name': 'Jane', 'email': 'jane@example.org', 'meal_preference': 'veg',
                         'drink_preference': 'wine'})
        dup = self.Reg.new({'name': 'Jane 2', 'email': 'JANE@example.org', 'event_id': self.event.id})
        self.assertIn('Already registered on', dup.ilri_duplicate_note)
        with self.assertRaises(ValidationError):
            self.Reg.create({'name': 'Jane 2', 'email': 'Jane@Example.org'})
        self.event.ilri_duplicate_email_policy = 'warn'
        self.Reg.create({'name': 'Jane 2', 'email': 'Jane@Example.org'})

    def test_required_preferences(self):
        reg = self.Reg.create({'name': 'No Prefs', 'email': 'np@example.org'})
        self.assertTrue(reg.ilri_preferences_missing)
        with self.assertRaisesRegex(ValidationError, 'dietary preference'):
            reg.action_ilri_register_email()

    def test_parsing_variants(self):
        from odoo.addons.ilri_event_voucher.models.event_registration import ilri_parse_drink, ilri_parse_meal
        self.assertEqual([ilri_parse_meal(v) for v in ('veg', 'Vegetarian', 'non-veg', 'Non vegetarian',
                                                        'Non-vegeterian', 'None', '')],
                         ['veg', 'veg', 'non_veg', 'non_veg', 'non_veg', False, False])
        self.assertEqual([ilri_parse_drink(v) for v in ('soda', 'Juice/Soda', 'WINE', 'beer', 'whisky')],
                         ['juice_soda', 'juice_soda', 'wine', 'beer', False])
