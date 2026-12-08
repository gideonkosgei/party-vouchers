"""Configuration > Data: "Delete event data" (administrators, password and DELETE typed out)."""
from datetime import datetime

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestDeleteEventData(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': datetime(2030, 12, 13, 13), 'date_end': datetime(2030, 12, 13, 20),
            'ilri_drinks_allowance': 2,
        })
        cls.other = cls.env['event.event'].create({
            'name': 'Other Party', 'date_begin': datetime(2030, 12, 20, 13), 'date_end': datetime(2030, 12, 20, 20),
        })
        Reg = cls.env['event.registration']
        cls.reg = Reg.create({'event_id': cls.event.id, 'name': 'Amina', 'state': 'open'})
        cls.comp = Reg.create({'event_id': cls.event.id, 'name': 'Band', 'state': 'open', 'is_comp': True})
        cls.elsewhere = Reg.create({'event_id': cls.other.id, 'name': 'Kim', 'state': 'open'})
        cls.desk = new_test_user(cls.env, login='ilri_del_desk',
                                 groups='base.group_user,event.group_event_registration_desk')
        cls.manager = new_test_user(cls.env, login='ilri_del_mgr', groups='base.group_user,event.group_event_manager')
        cls.admin = new_test_user(cls.env, login='ilri_del_admin',
                                  groups='base.group_user,base.group_system,event.group_event_manager')
        cls.Scan = cls.env['ilri.voucher.redemption']

    def _serve(self, reg):
        self.Scan.with_user(self.desk).redeem(reg.barcode, 'checkin', None)
        self.Scan.with_user(self.desk).redeem(reg.barcode + '-MEAL', None, None)
        self.Scan.with_user(self.desk).redeem(reg.barcode + '-DRINKS', None, None, beverage='beer', quantity=1)

    def _delete(self, user=None, password='ilri_del_admin', confirm='DELETE', attendees=False):
        return self.event.with_user(user or self.admin).ilri_config_delete_data(password, confirm, attendees)

    def test_admins_only_with_password_and_delete(self):
        self._serve(self.reg)
        with self.assertRaises(AccessError):
            self._delete(user=self.manager, password='ilri_del_mgr')
        with self.assertRaisesRegex(UserError, 'Type DELETE'):
            self._delete(confirm='delet')
        with self.assertRaisesRegex(UserError, 'Incorrect password'):
            self._delete(password='wrong')
        with self.assertRaisesRegex(UserError, 'password'):
            self._delete(password='')
        self.assertEqual(self.Scan.search_count([('event_id', '=', self.event.id)]), 3)
        # only administrators see the button
        self.assertFalse(self.env['event.event'].with_user(self.manager).ilri_config_load(self.event.id)['is_admin'])
        data = self.env['event.event'].with_user(self.admin).ilri_config_load(self.event.id)
        self.assertEqual((data['is_admin'], data['registration_count']), (True, 2))

    def test_delete_scans_keep_attendees(self):
        self._serve(self.reg)
        self._serve(self.elsewhere)
        self.assertEqual((self.reg.state, self.reg.meal_count, self.reg.drinks_count), ('done', 1, 1))
        self.assertTrue(self.reg.drink_choice_locked)
        # a raffle draw and a vote of this event go too; the raffle can be drawn again
        raffle = self.env['event.raffle'].with_user(self.manager).create({
            'event_id': self.event.id, 'name': 'Grand raffle', 'state': 'ready', 'prize_ids': [(0, 0, {'name': 'TV'})]})
        raffle.with_user(self.manager).action_draw_next()
        category = self.env['event.vote.category'].sudo().create({
            'event_id': self.event.id, 'name': 'Best dressed', 'nominee_mode': 'any_attendee', 'state': 'open'})
        self.env['event.vote'].sudo().create({'category_id': category.id, 'voter_registration_id': self.reg.id,
                                              'nominee_registration_id': self.comp.id})
        data = self._delete(confirm=' delete ')
        self.assertEqual(data['deleted'], {'scans': 3, 'attendees': 0, 'draws': 1, 'votes': 1})
        self.assertFalse(raffle.draw_ids or category.vote_ids)
        self.assertEqual(raffle.state, 'ready')
        self.assertFalse(self.Scan.search_count([('event_id', '=', self.event.id)]))
        self.assertTrue(self.reg.exists() and self.comp.exists())
        self.assertEqual((self.reg.state, self.reg.meal_count, self.reg.drinks_count, self.reg.attendee_status),
                         ('open', 0, 0, 'not_arrived'))
        self.assertFalse(self.reg.drink_choice_locked)
        # their ticket works again from the start
        r = self.Scan.with_user(self.desk).redeem(self.reg.barcode + '-MEAL', None, None)
        self.assertEqual(r['status'], 'meal_redeemed')
        # the other event is untouched
        self.assertEqual(self.Scan.search_count([('event_id', '=', self.other.id)]), 3)
        self.assertIn('Event data deleted', self.event.message_ids[:1].body)

    def test_delete_attendees_too(self):
        self._serve(self.reg)
        wizard = self.env['ilri.voucher.comp.wizard'].with_user(self.manager).create({
            'event_id': self.event.id, 'category': 'performer', 'approved_by': self.manager.id,
            'issue_mode': 'named', 'line_ids': [(0, 0, {'name': 'DJ Kim'})]})
        wizard.action_generate_print()
        self.assertEqual(self.env['event.registration'].search_count([('event_id', '=', self.event.id)]), 3)
        data = self._delete(attendees=True)
        self.assertEqual(data['deleted'], {'scans': 3, 'attendees': 3, 'draws': 0, 'votes': 0})
        self.assertFalse(self.env['event.registration'].search_count([('event_id', '=', self.event.id)]))
        self.assertFalse(self.env['ilri.voucher.comp.batch'].search_count([('event_id', '=', self.event.id)]))
        self.assertFalse(self.env['ilri.voucher.token'].search_count([('event_id', '=', self.event.id)]))
        self.assertTrue(self.elsewhere.exists())
        self.assertTrue(self.event.exists())
