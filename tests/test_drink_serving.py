"""Drinks: the first drink fixes the beverage, one scan can serve several drinks, and the
'VOUCHER FULLY USED' and 'NOT A VALID VOUCHER' screens."""
from datetime import datetime, timedelta

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestDrinkServing(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=5),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 5,
        })
        cls.other_event = cls.env['event.event'].create({
            'name': 'Science Week', 'date_begin': datetime(2024, 12, 13, 13), 'date_end': datetime(2024, 12, 13, 20),
        })
        Reg = cls.env['event.registration']
        cls.reg = Reg.create({'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'state': 'open',
                              'meal_preference': 'veg', 'drink_preference': 'beer'})
        cls.plain = Reg.create({'event_id': cls.event.id, 'name': 'No Preference', 'state': 'open'})
        cls.old = Reg.create({'event_id': cls.other_event.id, 'name': 'Old Timer', 'state': 'open'})
        cls.desk = new_test_user(cls.env, login='ilri_ds_desk', name='Faith Mwangi',
                                 groups='base.group_user,event.group_event_registration_desk')
        Station = cls.env['ilri.voucher.station']
        cls.bar = Station.create({'name': 'Bar 1', 'station_type': 'bar'})
        cls.bar2 = Station.create({'name': 'Bar 2', 'station_type': 'bar'})
        cls.food = Station.create({'name': 'Food A', 'station_type': 'food'})
        cls.gate = Station.create({'name': 'Gate', 'station_type': 'gate'})
        cls.Scan = cls.env['ilri.voucher.redemption']

    def scan(self, reg=None, suffix='-DRINKS', station=None, **kw):
        reg = reg or self.reg
        kw.setdefault('event_id', self.event.id)
        station = station or self.bar
        return self.Scan.with_user(self.desk).redeem(reg.barcode + suffix, None, station.id, **kw)

    def valid(self, reg=None):
        return (reg or self.reg).ilri_redemption_ids.filtered(lambda r: r.state == 'valid' and r.kind == 'drinks')

    # ------------------------------------------------------------ first drink: WHICH DRINK?
    def test_first_drink_asks_and_redeems_nothing(self):
        r = self.scan()
        self.assertEqual((r['status'], r['severity'], r['title']), ('choose_drink', 'question', 'PICK A DRINK TYPE'))
        self.assertEqual(r['subtitle'], 'Asked once. All their drinks will be this type.')
        serve = r['serve']
        self.assertTrue(serve['ask_beverage'])
        self.assertEqual([o['key'] for o in serve['options']], ['juice_soda', 'beer', 'wine'])
        self.assertEqual((serve['preselect'], serve['registered']), ('beer', 'beer'))
        self.assertEqual((serve['left'], serve['max'], serve['default']), (5, 5, 1))
        self.assertEqual(serve['chips'], [1, 2, 3, 5])
        self.assertFalse(r['redemption_id'])
        self.assertFalse(self.reg.ilri_redemption_ids, "Cancel = nothing recorded")
        self.assertFalse(self.reg.drink_choice_locked)
        self.assertEqual(self.reg.drinks_count, 0)

    def test_not_specified_preselects_nothing(self):
        r = self.scan(self.plain)
        self.assertEqual(r['status'], 'choose_drink')
        self.assertFalse(r['serve']['preselect'])
        self.assertFalse(r['serve']['registered'])

    def test_confirm_locks_choice_and_flags_change(self):
        r = self.scan(beverage='wine', quantity=1)
        self.assertEqual((r['status'], r['title']), ('drink_redeemed', 'DRINK 1 OF 5 SERVED'))
        self.assertEqual(r['subtitle'], 'Serve: Wine · 4 drinks left')
        self.assertEqual(r['drink_choice']['key'], 'wine')
        self.assertTrue(r['drink_choice']['changed'])
        self.reg.invalidate_recordset()
        self.assertEqual((self.reg.drink_choice, self.reg.drink_preference), ('wine', 'beer'),
                         "the registered preference stays as registered")
        self.assertTrue(self.reg.drink_choice_locked and self.reg.drink_choice_changed)
        self.assertEqual(self.reg.drink_choice_by, 'Faith Mwangi')
        self.assertEqual(self.reg.drink_choice_station_id, self.bar)
        self.assertEqual(self.valid().beverage, 'wine')
        # drinks 2..N: no question, the locked drink
        r = self.scan()
        self.assertEqual(r['status'], 'choose_quantity')
        self.assertFalse(r['serve']['ask_beverage'])
        self.assertTrue(r['serve']['locked'])
        self.assertEqual(r['serve']['choice_label'], 'Wine')
        r = self.scan(beverage='juice_soda', quantity=1)   # a different answer cannot change the lock
        self.assertEqual(r['drink_choice']['key'], 'wine')
        self.assertEqual(self.valid().mapped('beverage'), ['wine', 'wine'])

    def test_same_choice_is_not_a_change(self):
        self.scan(beverage='beer', quantity=1)
        self.assertFalse(self.reg.drink_choice_changed)

    def test_undo_drink_one_clears_the_lock(self):
        r = self.scan(beverage='wine', quantity=2)
        self.assertTrue(self.reg.drink_choice_locked)
        self.Scan.with_user(self.desk).undo(r['redemption_id'])
        self.reg.invalidate_recordset()
        self.assertFalse(self.reg.drink_choice_locked)
        self.assertFalse(self.reg.drink_choice)
        self.assertEqual(self.reg.drinks_count, 0)
        self.assertEqual(self.scan()['status'], 'choose_drink')

    def test_simultaneous_first_scans_serve_the_same_drink(self):
        # both bars showed WHICH DRINK?; the row lock makes the second wait and then see the lock
        first = self.scan(beverage='juice_soda', quantity=1, station=self.bar)
        second = self.scan(beverage='beer', quantity=1, station=self.bar2)
        self.assertEqual((first['status'], second['status']), ('drink_redeemed', 'drink_redeemed'))
        self.assertEqual(self.valid().mapped('beverage'), ['juice_soda', 'juice_soda'])
        self.assertEqual(second['title'], 'DRINK 2 OF 5 SERVED')
        self.assertEqual(self.reg.drinks_count, 2)

    def test_backoffice_uses_the_registered_choice(self):
        r = self.Scan.redeem(self.reg.barcode + '-DRINKS', None, self.bar.id, beverage='registered')
        self.assertEqual(r['status'], 'drink_redeemed')
        self.assertEqual((self.reg.drink_choice, self.valid().quantity), ('beer', 1))

    # ------------------------------------------------------------ several drinks per scan
    def test_serve_three_as_one_record(self):
        self.scan(beverage='beer', quantity=1)
        r = self.scan()
        self.assertEqual((r['status'], r['title'], r['subtitle']),
                         ('choose_quantity', 'HOW MANY BEERS?', 'Already had 1 of 5. Type is locked: Beer.'))
        self.assertEqual(r['serve']['chips'], [1, 2, 3, 4])
        self.assertEqual(self.reg.drinks_count, 1, "nothing is redeemed until Serve")
        r = self.scan(quantity=3)
        self.assertEqual((r['status'], r['title']), ('drink_redeemed', '3 DRINKS SERVED'))
        self.assertEqual(r['subtitle'], 'Serve: 3 × Beer · 1 drink left')
        self.assertEqual(r['info'], 'Recorded as 3 drinks in one scan. Undo reverses all 3.')
        record = self.Scan.browse(r['redemption_id'])
        self.assertEqual((record.quantity, record.drink_from, record.drink_to), (3, 2, 4))
        self.assertEqual(len(self.valid()), 2)
        self.assertEqual(self.reg.drinks_count, 4)
        self.assertEqual(r['allowance']['drink_left'], 1)
        # exactly one left: served straight away
        r = self.scan()
        self.assertEqual((r['status'], r['title']), ('drink_final', 'LAST DRINK SERVED'))

    def test_serve_all(self):
        r = self.scan(beverage='wine', quantity=5)
        self.assertEqual((r['status'], r['title']), ('drink_final', 'LAST DRINKS SERVED'))
        self.assertEqual(r['subtitle'], 'Serve: 5 × Wine · drinks allowance fully used')
        self.assertEqual(self.reg.drinks_remaining, 0)
        self.assertEqual(self.valid().quantity, 5)

    def test_only_n_left(self):
        self.scan(beverage='beer', quantity=3)
        # this phone still showed 2+ left; another bar served one meanwhile
        self.scan(quantity=1, station=self.bar2)
        r = self.scan(quantity=2)
        self.assertEqual((r['status'], r['severity'], r['title']), ('only_left', 'attention', 'ONLY 1 LEFT'))
        self.assertEqual(r['serve']['default'], 1)
        self.assertEqual(self.reg.drinks_count, 4, "never serve part silently")
        r = self.scan(quantity=1)
        self.assertEqual(r['status'], 'drink_final')

    def test_quantity_out_of_range(self):
        self.scan(beverage='beer', quantity=1)
        with self.assertRaises(UserError):
            self.scan(quantity=-1)
        with self.assertRaises(UserError):
            self.scan(quantity=6)

    def test_max_drinks_per_scan_setting(self):
        self.event.ilri_max_drinks_per_scan = 1
        r = self.scan(beverage='beer')
        self.assertEqual(r['status'], 'drink_redeemed', "1 turns the quantity step off")
        r = self.scan()
        self.assertEqual(r['status'], 'drink_redeemed')
        self.event.ilri_max_drinks_per_scan = 2
        r = self.scan()
        self.assertEqual((r['status'], r['serve']['max']), ('choose_quantity', 2))
        with self.assertRaises(UserError):
            self.scan(quantity=3)

    def test_undo_reverses_the_whole_record(self):
        self.scan(beverage='beer', quantity=1)
        r = self.scan(quantity=3)
        answer = self.Scan.with_user(self.desk).undo(r['redemption_id'])
        self.assertEqual(answer['subtitle'], 'Drinks 2–4 were not counted.')
        self.reg.invalidate_recordset()
        self.assertEqual(self.reg.drinks_count, 1)
        self.assertTrue(self.reg.drink_choice_locked, "drink 1 still stands")

    # ------------------------------------------------------------ VOUCHER FULLY USED
    def test_fully_used_history_by_record(self):
        self.scan(beverage='beer', quantity=1)
        self.scan(quantity=4)
        r = self.scan()
        self.assertEqual((r['status'], r['severity'], r['title']),
                         ('allowance_exhausted', 'rejected', 'NO DRINKS LEFT'))
        self.assertEqual(r['subtitle'], "All 5 beers already served. Don't serve a drink.")
        self.assertTrue(r['fully_used'])
        self.assertEqual(len(r['voucher_history']), 2)
        self.assertRegex(r['voucher_history'][0], r'^Beer 1 — \d\d:\d\d · Bar 1 · Faith M\.$')
        self.assertRegex(r['voucher_history'][1], r'^Beers 2–5 — \d\d:\d\d · Bar 1 · Faith M\.$')

    def test_fully_used_meal_and_gate(self):
        self.event.ilri_dessert_mode = 'none'   # meal wording without the plate/dessert parts (test_dessert)
        self.scan(suffix='-MEAL', station=self.food)
        r = self.scan(suffix='-MEAL', station=self.food)
        self.assertEqual(r['title'], 'MEAL ALREADY SERVED')
        self.assertRegex(r['subtitle'], r"^Served at \d\d:\d\d · Food A\. Don't serve another meal\.$")
        self.assertRegex(r['voucher_history'][0], r'^Meal — \d\d:\d\d · Food A · Faith M\.$')
        self.scan(suffix='', station=self.gate)
        r = self.scan(suffix='', station=self.gate)
        self.assertEqual(r['status'], 'already_checked_in')
        self.assertTrue(r['fully_used'])
        self.assertRegex(r['voucher_history'][0], r'^Checked in — \d\d:\d\d · Gate · Faith M\.$')

    # ------------------------------------------------------------ NOT A VALID VOUCHER
    def test_invalid_unknown_code(self):
        raw = 'https://example.com/not-a-ticket/' + 'x' * 120
        r = self.Scan.with_user(self.desk).redeem(raw, None, self.bar.id, event_id=self.event.id, source='camera')
        self.assertEqual((r['status'], r['severity'], r['title']), ('invalid_code', 'rejected', 'NOT A VALID VOUCHER'))
        self.assertEqual(r['subtitle'], "This code isn't a ticket for Staff Party")
        self.assertEqual(r['scanned'], raw[:80])
        self.assertEqual(len(r['what_to_do']), 3)
        self.assertEqual(r['actions'], ['scan_again', 'enter_code'])
        self.assertFalse(r['attendee'])
        log = self.Scan.search([('scanned_code', 'like', 'https://example.com/not-a-ticket/%')])
        self.assertEqual(log.state, 'rejected', "every invalid scan is logged with its raw value")

    def test_invalid_other_event_shows_name_only(self):
        r = self.Scan.with_user(self.desk).redeem(self.old.barcode, None, self.gate.id, event_id=self.event.id)
        self.assertEqual((r['status'], r['title'], r['subtitle']),
                         ('wrong_event', 'NOT A VALID VOUCHER', 'Ticket for Science Week 2024'))
        self.assertEqual(set(r['attendee']), {'name', 'initials'})
        self.assertFalse(r['allowance'])

    def test_invalid_revoked_token(self):
        token = self.reg._ilri_token('drinks')
        self.reg.action_ilri_regenerate_tokens()
        r = self.Scan.with_user(self.desk).redeem(token.token, None, self.bar.id, event_id=self.event.id)
        self.assertEqual((r['status'], r['title']), ('invalid_code', 'NOT A VALID VOUCHER'))
        self.assertEqual(r['subtitle'], 'This QR was replaced. Ask the guest for their latest ticket')
        self.assertFalse(r['attendee'])

    # ------------------------------------------------------------ reports count by quantity
    def test_dashboard_matches_the_log(self):
        self.scan(beverage='wine', quantity=1)
        self.scan(quantity=3)
        self.scan(self.plain, beverage='juice_soda', quantity=2)
        data = self.event._ilri_dashboard()
        log = self.Scan.search([('event_id', '=', self.event.id), ('kind', '=', 'drinks'), ('state', '=', 'valid')])
        self.assertEqual(data['kpi']['drinks_served'], sum(log.mapped('quantity')))
        self.assertEqual(data['kpi']['drinks_served'], 6)
        self.assertEqual(data['redemption_series']['drinks'][-1], 6)
        served = {row['key']: row['count'] for row in data['catering']['drinks_served']}
        self.assertEqual(served, {'juice_soda': 2, 'beer': 0, 'wine': 4})
        self.assertEqual(data['catering']['drink_changed'], 1, "Amina registered beer, chose wine")
        row = next(r for r in data['staff']['rows'] if r['station'] == 'Bar 1')
        self.assertEqual((row['drinks'], row['drink_scans'], row['drinks_per_scan']), (6, 3, 2.0))

    # ------------------------------------------------------------ drinks per beverage (Beer 4, Wine 1)
    def test_allowance_follows_the_drink_chosen(self):
        """Registered for beer (4) but chooses wine (1): one wine, never four."""
        self.event.ilri_drink_allowance_ids = [(0, 0, {'beverage': 'Beer', 'drinks': 4, 'sequence': 1}),
                                               (0, 0, {'beverage': 'Wine', 'drinks': 1, 'sequence': 2})]
        self.assertEqual(self.reg.drinks_allowance, 4, "before the choice: the registered beer")
        r = self.scan()
        self.assertEqual(r['subtitle'], 'Asked once. All their drinks will be this type.')
        options = {o['key']: (o['allowance'], o['max']) for o in r['serve']['options']}
        self.assertEqual(options, {'juice_soda': (5, 5), 'beer': (4, 4), 'wine': (1, 1)})
        with self.assertRaises(UserError):
            self.scan(beverage='wine', quantity=4)
        self.assertFalse(self.valid(), "nothing served when asking for 4 wines")
        r = self.scan(beverage='wine', quantity=1)
        self.assertEqual(r['status'], 'drink_final')
        self.reg.invalidate_recordset()
        self.assertEqual((self.reg.drinks_allowance, self.reg.drinks_remaining), (1, 0))
        r = self.scan(quantity=1)
        self.assertEqual((r['status'], r['severity']), ('already_redeemed', 'rejected'))
        self.assertEqual(sum(self.valid().mapped('quantity')), 1)

    def test_undo_of_the_only_drink_restores_the_registered_allowance(self):
        self.event.ilri_drink_allowance_ids = [(0, 0, {'beverage': 'Wine', 'drinks': 1})]
        r = self.scan(beverage='wine', quantity=1)
        self.reg.invalidate_recordset()
        self.assertEqual(self.reg.drinks_allowance, 1)
        self.Scan.with_user(self.desk).undo(r['redemption_id'])
        self.reg.invalidate_recordset()
        self.assertFalse(self.reg.drink_choice_locked)
        self.assertEqual(self.reg.drinks_allowance, 5, "back to the beer the guest registered for")

    def test_success_stays_on_screen(self):
        """The scanner waits the event's auto-return time after a success; '0' waits for Scan next."""
        r = self.scan(beverage='beer', quantity=1)
        self.assertEqual((r['severity'], r['auto_return']), ('success', 3))
        self.event.ilri_auto_return = '0'
        r = self.scan(quantity=1)
        self.assertEqual((r['severity'], r['auto_return']), ('success', 0))


@tagged('post_install', '-at_install')
class TestScanWording(TestDrinkServing):
    """Messages name the item; the per-item status the scanner shows; singular and plural."""

    def test_items_and_messages(self):
        self.event.ilri_dessert_mode = 'none'   # meal and drinks only (dessert: test_dessert)
        r = self.scan(beverage='beer', quantity=1)
        items = r['items']
        self.assertEqual(items['current'], 'drinks')
        self.assertEqual(items['entry'], {'done': False, 'time': '', 'station': ''})
        self.assertEqual((items['meal']['total'], items['meal']['used']), (1, 0))
        self.assertEqual({k: items['drinks'][k] for k in ('used', 'total', 'left', 'chosen', 'one', 'many')},
                         {'used': 1, 'total': 5, 'left': 4, 'chosen': True, 'one': 'beer', 'many': 'beers'})
        r = self.scan()
        self.assertEqual((r['title'], r['subtitle']), ('HOW MANY BEERS?', 'Already had 1 of 5. Type is locked: Beer.'))
        self.assertEqual((r['serve']['one'], r['serve']['many']), ('beer', 'beers'))
        self.scan(quantity=4)
        r = self.scan()
        self.assertEqual(r['title'], 'NO DRINKS LEFT', "drinks finished, the meal is still available")
        self.scan(suffix='-MEAL', station=self.food)
        r = self.scan(suffix='', station=self.gate)
        self.assertEqual(r['status'], 'checked_in')
        r = self.scan()
        self.assertEqual((r['title'], r['subtitle']),
                         ('TICKET FULLY USED', "Entry, meal and all drinks have been used. Don't serve anything."))
        self.assertTrue(r['items']['entry']['done'])
        self.assertRegex(r['items']['meal']['time'], r'^\d\d:\d\d$')
        self.assertEqual(r['items']['meal']['station'], 'Food A')

    def test_before_a_type_is_chosen(self):
        r = self.scan(self.plain, suffix='-MEAL', station=self.food)
        self.assertEqual(r['title'], 'PLATE SERVED')
        drinks = r['items']['drinks']
        self.assertEqual((drinks['chosen'], drinks['used'], drinks['max']), (False, 0, 5))

    def test_singular_one_drink(self):
        self.event.ilri_drink_allowance_ids = [(5, 0, 0), (0, 0, {'beverage': 'wine', 'drinks': 1}),
                                               (0, 0, {'beverage': 'beer', 'drinks': 5})]
        self.reg.drink_preference = 'wine'
        r = self.scan(beverage='wine')
        self.assertEqual(r['status'], 'drink_final', "1 wine: served directly, no quantity question")
        r = self.scan()
        self.assertEqual((r['title'], r['subtitle']), ('NO DRINKS LEFT', "1 wine already served. Don't serve a drink."))
        self.assertRegex(r['voucher_history'][0], r'^Wine 1 — ')
