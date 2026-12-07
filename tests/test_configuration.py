from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestConfiguration(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now + timedelta(days=3), 'date_end': now + timedelta(days=3, hours=6),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 2,
        })
        cls.other = cls.env['event.event'].create({
            'name': 'Old Party', 'date_begin': now - timedelta(days=300), 'date_end': now - timedelta(days=300, hours=-6),
            'ilri_meal_allowance': 2, 'ilri_drinks_allowance': 5, 'ilri_hashtag': 'OldParty',
            'ilri_drink_allowance_ids': [(0, 0, {'beverage': 'Beer', 'drinks': 4})],
        })
        Reg = cls.env['event.registration']
        cls.amy, cls.ben = Reg.create([
            {'event_id': cls.event.id, 'name': 'Amy', 'state': 'open', 'drink_preference': 'beer'},
            {'event_id': cls.event.id, 'name': 'Ben', 'state': 'open', 'drink_preference': 'wine'},
        ])
        cls.manager = new_test_user(cls.env, login='ilri_cfg_mgr', name='Cfg Manager',
                                    groups='base.group_user,event.group_event_manager')
        cls.user = new_test_user(cls.env, login='ilri_cfg_user', name='Cfg User',
                                 groups='base.group_user,event.group_event_user')

    def test_load_as_user_is_read_only(self):
        data = self.env['event.event'].with_user(self.user).ilri_config_load(self.event.id)
        self.assertFalse(data['can_edit'])
        self.assertEqual(data['values']['ilri_meal_allowance'], 1)
        self.assertEqual((data['totals']['meals'], data['totals']['drinks']), (2, 4))
        self.assertEqual([r['key'] for r in data['roles']], ['viewer', 'scanner', 'user', 'manager'])
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).ilri_config_save({'ilri_scan_cues': False})

    def test_save_logs_old_and_new(self):
        event = self.event.with_user(self.manager)
        event.ilri_config_save({'ilri_duplicate_window': '10', 'ilri_scan_cues': False, 'ilri_hashtag': 'Party26'})
        self.assertEqual((self.event.ilri_duplicate_window, self.event.ilri_scan_cues, self.event.ilri_hashtag),
                         ('10', False, 'Party26'))
        body = self.event.message_ids[0].body
        self.assertIn('Sound and Vibration Cues: On → Off', body)
        self.assertIn('10 seconds', body)
        self.assertIn('empty → Party26', body)
        with self.assertRaises(Exception):
            event.ilri_config_save({'state': 'done'})   # not a configuration field

    def test_allowance_apply_to_existing_or_not(self):
        event = self.event.with_user(self.manager)
        self.amy.write({'ilri_allowance_fixed': True, 'ilri_fixed_meals': 3, 'ilri_fixed_drinks': 0})
        event.ilri_config_save({'ilri_meal_allowance': 2}, apply_existing=True)
        self.assertEqual((self.amy.meal_allowance, self.ben.meal_allowance), (3, 2), "manual override kept")
        event.ilri_config_save({'ilri_meal_allowance': 4}, apply_existing=False)
        self.assertEqual(self.ben.meal_allowance, 2, "existing attendees keep their allowance")
        new = self.env['event.registration'].create({'event_id': self.event.id, 'name': 'Cy', 'state': 'open'})
        self.assertEqual(new.meal_allowance, 4)
        self.assertIn('kept their allowance', self.event.message_ids[0].body)

    def test_beverage_lines(self):
        event = self.event.with_user(self.manager)
        event.ilri_config_save({'beverages': [{'id': False, 'beverage': 'Beer', 'drinks': 3}]})
        self.assertEqual(self.amy.drinks_allowance, 3)
        self.assertEqual(self.ben.drinks_allowance, 2)
        line = self.event.ilri_drink_allowance_ids
        event.ilri_config_save({'beverages': []})
        self.assertFalse(line.exists())

    def test_copy_settings(self):
        self.event.with_user(self.manager).ilri_config_copy_from(self.other.id)
        self.assertEqual((self.event.ilri_meal_allowance, self.event.ilri_hashtag), (2, 'OldParty'))
        self.assertEqual(self.event.ilri_drink_allowance_ids.mapped('beverage'), ['Beer'])
        self.assertTrue(self.event.date_begin > fields.Datetime.now(), "dates are not copied")

    def test_stations_scanners_and_roles(self):
        event = self.event.with_user(self.manager)
        data = event.ilri_config_station_save(False, {'name': 'Bar 7', 'type': 'bar', 'staff': [self.user.id],
                                                      'service_start': 18.5, 'service_end': 23})
        bar = next(s for s in data['stations'] if s['name'] == 'Bar 7')
        self.assertEqual((bar['service_start'], len(bar['staff'])), (18.5, 1))
        data = event.ilri_config_scanner_save(False, {'name': 'Pat', 'stations': [bar['id']], 'pin': '5837'})
        self.assertEqual(data['new_pin'], {'pin': '5837', 'name': 'Pat'})
        scanner = next(s for s in data['scanners'] if s['name'] == 'Pat')
        self.assertEqual(scanner['status'], 'active')
        data = event.ilri_config_scanner_action(scanner['id'], 'disable')
        self.assertEqual(next(s for s in data['scanners'] if s['id'] == scanner['id'])['status'], 'disabled')
        data = event.ilri_config_scanner_action(scanner['id'], 'enable')
        data = event.ilri_config_scanner_action(scanner['id'], 'set_pin')
        self.assertRegex(data['new_pin']['pin'], r'^\d{4}$')
        # roles: only the event groups change
        event.ilri_config_role_set(self.user.id, 'scanner')
        self.assertTrue(self.user.has_group('event.group_event_registration_desk'))
        self.assertFalse(self.user.has_group('event.group_event_user'))
        self.assertTrue(self.user.has_group('base.group_user'))
        with self.assertRaises(UserError):
            event.ilri_config_role_set(self.manager.id, 'user')

    def test_catering_options(self):
        event = self.event.with_user(self.manager)
        event.ilri_config_option('add', 'drink', name='Mocktail')
        mocktail = self.event.ilri_catering_option_ids.filtered(lambda o: o.code == 'mocktail')
        self.assertEqual(mocktail.name, 'Mocktail')
        event.ilri_config_option('rename', option_id=mocktail.id, name='Virgin mojito')
        self.assertEqual(mocktail.name, 'Virgin mojito')
        beer = self.event.ilri_catering_option_ids.filtered(lambda o: o.kind == 'drink' and o.code == 'beer')
        with self.assertRaises(UserError):
            event.ilri_config_option('delete', option_id=beer.id)   # Amy chose it
        event.ilri_config_option('archive', option_id=beer.id)
        self.assertFalse(beer.active)
        event.ilri_config_option('delete', option_id=mocktail.id)
        self.assertFalse(mocktail.exists())

    def test_reset_test_scans(self):
        self.env['ilri.voucher.redemption'].redeem(self.amy.barcode + '-MEAL', None, None, event_id=self.event.id)
        self.assertEqual(self.amy.meal_count, 1)
        with self.assertRaisesRegex(UserError, 'Type RESET'):
            self.event.with_user(self.manager).ilri_config_reset_test_scans('yes')
        self.event.with_user(self.manager).ilri_config_reset_test_scans('RESET')
        self.assertEqual(self.amy.meal_count, 0)
        self.event.write({'date_begin': fields.Datetime.now() - timedelta(hours=1)})
        with self.assertRaisesRegex(UserError, 'started'):
            self.event.with_user(self.manager).ilri_config_reset_test_scans('RESET')

    def test_archive_cron(self):
        self.other.ilri_archive_after = fields.Date.today()
        self.env['event.event']._cron_ilri_archive_events()
        self.assertFalse(self.other.active)
        self.assertTrue(self.event.active)


@tagged('post_install', '-at_install')
class TestConfigurationExport(HttpCase):

    def test_exports(self):
        event = self.env['event.event'].create({'name': 'Export Party', 'date_begin': fields.Datetime.now(),
                                                'date_end': fields.Datetime.now() + timedelta(hours=3)})
        self.env['event.registration'].create({'event_id': event.id, 'name': 'Amy', 'state': 'open'})
        self.authenticate('admin', 'admin')
        for kind in ('attendees', 'scans', 'comps'):
            response = self.url_open(f'/ilri_voucher/export/{event.id}/{kind}')
            self.assertEqual(response.status_code, 200, kind)
            self.assertTrue(response.content.startswith(b'PK'), kind)
