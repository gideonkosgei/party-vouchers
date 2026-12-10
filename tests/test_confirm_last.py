"""Confirm the Last Meal or Drink: a scan that would use a guest's last item asks first
(CONFIRM LAST MEAL / DRINK), records nothing, and serves on redeem(..., confirm=True)."""
from datetime import timedelta

from odoo import fields
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestConfirmLastItem(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=5),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 2, 'ilri_max_drinks_per_scan': 1,
        })
        cls.reg = cls.env['event.registration'].create({
            'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'state': 'open',
            'meal_preference': 'veg', 'drink_preference': 'beer'})
        cls.desk = new_test_user(cls.env, login='ilri_cl_desk', groups='base.group_user,event.group_event_registration_desk')
        Station = cls.env['ilri.voucher.station']
        cls.bar = Station.create({'name': 'Bar', 'station_type': 'bar'})
        cls.food = Station.create({'name': 'Food', 'station_type': 'food'})
        cls.Scan = cls.env['ilri.voucher.redemption']

    def scan(self, suffix, station, **kw):
        return self.Scan.with_user(self.desk).redeem(self.reg.barcode + suffix, None, station.id,
                                                     event_id=self.event.id, **kw)

    def test_on_by_default(self):
        self.assertTrue(self.event.ilri_confirm_last_item)

    def test_last_meal_asks_then_serves_on_confirm(self):
        r = self.scan('-MEAL', self.food)
        self.assertEqual((r['status'], r['severity'], r['title']), ('confirm_last', 'question', 'CONFIRM PLATE'))
        self.assertEqual(r['actions'][:1], ['confirm_redeem'])
        self.assertEqual(r['confirm_label'], 'Confirm & serve plate')
        self.assertFalse(r['redemption_id'])
        self.assertFalse(self.reg.ilri_redemption_ids, "Cancel = nothing recorded")
        self.assertEqual(self.reg.meal_count, 0)

        r = self.scan('-MEAL', self.food, confirm=True)
        self.assertEqual(r['status'], 'meal_redeemed')
        self.assertEqual(self.reg.meal_count, 1)

    def test_only_the_last_of_several_meals_asks(self):
        self.event.ilri_meal_allowance = 2
        self.assertEqual(self.scan('-MEAL', self.food)['status'], 'meal_redeemed')
        r = self.scan('-MEAL', self.food)
        self.assertEqual((r['status'], r['title']), ('confirm_last', 'CONFIRM LAST PLATE'))
        self.assertIn('Plate 2 of 2', r['subtitle'])
        self.assertEqual(self.reg.meal_count, 1)

    def test_last_drink_asks_then_serves_on_confirm(self):
        # first drink: the drink-type question is the confirmation
        r = self.scan('-DRINKS', self.bar, beverage='beer', quantity=1)
        self.assertEqual(r['status'], 'drink_redeemed')
        # last drink, one per scan: would be served on the scan, so it asks
        r = self.scan('-DRINKS', self.bar)
        self.assertEqual((r['status'], r['title']), ('confirm_last', 'CONFIRM LAST DRINK'))
        self.assertIn('Drink 2 of 2 · Beer', r['subtitle'])
        self.assertEqual(self.reg.drinks_count, 1)
        r = self.scan('-DRINKS', self.bar, confirm=True)
        self.assertEqual(r['status'], 'drink_final')
        self.assertEqual(self.reg.drinks_count, 2)

    def test_picked_quantity_is_already_a_confirmation(self):
        self.event.write({'ilri_drinks_allowance': 3, 'ilri_max_drinks_per_scan': 0})
        self.scan('-DRINKS', self.bar, beverage='beer', quantity=1)
        self.assertEqual(self.scan('-DRINKS', self.bar)['status'], 'choose_quantity')
        r = self.scan('-DRINKS', self.bar, quantity=2)
        self.assertEqual(r['status'], 'drink_final', "staff tapped 'Serve all remaining': no second question")
        self.assertEqual(self.reg.drinks_count, 3)

    def test_check_in_and_serve_does_not_ask_again(self):
        self.event.ilri_before_checkin = 'check_in_here'
        r = self.scan('-MEAL', self.food)
        self.assertEqual(r['status'], 'not_checked_in')
        r = self.scan('-MEAL', self.food, check_in=True)
        self.assertEqual(r['status'], 'meal_redeemed')

    def test_off_serves_on_the_scan(self):
        self.event.ilri_confirm_last_item = False
        self.assertEqual(self.scan('-MEAL', self.food)['status'], 'meal_redeemed')
        self.assertEqual(self.reg.meal_count, 1)
