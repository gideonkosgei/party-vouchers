"""The three staff party roles: service provider (dashboard only), committee, ICT; the dashboard as
everyone's home page and only the Events app (plus Settings for ICT) in the menu."""
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestRoles(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)
        cls.event = cls.env['event.event'].create({
            'name': 'Roles Party', 'date_begin': '2030-12-13 09:00:00', 'date_end': '2030-12-13 16:00:00'})
        cls.service = new_test_user(cls.env, login='ilri_role_sp', groups='ilri_event_voucher.group_ilri_service_provider')
        cls.committee = new_test_user(cls.env, login='ilri_role_cm', groups='ilri_event_voucher.group_ilri_committee')
        cls.ict = new_test_user(cls.env, login='ilri_role_ict', groups='ilri_event_voucher.group_ilri_ict')
        cls.dashboard = cls.env.ref('ilri_event_voucher.action_ilri_voucher_dashboard')

    def _apps(self, user):
        menus = self.env['ir.ui.menu'].with_user(user).load_menus(False)
        return {menus[menu_id]['xmlid'] for menu_id in menus['root']['children']}

    def _children(self, user, xmlid):
        menus = self.env['ir.ui.menu'].with_user(user).load_menus(False)
        return {menus[menu_id]['xmlid'] for menu_id in menus[self.env.ref(xmlid).id]['children']}

    def test_role_ladder(self):
        self.assertFalse(self.service.has_group('event.group_event_registration_desk'))
        self.assertTrue(self.committee.has_group('event.group_event_manager'))
        self.assertFalse(self.committee.has_group('base.group_erp_manager'))
        self.assertTrue(self.ict.has_group('ilri_event_voucher.group_ilri_committee'))
        self.assertTrue(self.ict.has_group('base.group_erp_manager'))
        for user in (self.service, self.committee, self.ict):
            self.assertEqual(user.action_id.id, self.dashboard.id, "everyone lands on the dashboard")

    def test_service_provider_dashboard_only(self):
        data = self.env['event.event'].with_user(self.service).get_voucher_dashboard(self.event.id)
        self.assertTrue(data['event'], "service providers see the figures")
        self.assertFalse(data['can_open'])
        self.assertFalse(data['can_act'])
        with self.assertRaises(AccessError):
            self.env['event.registration'].with_user(self.service).search([])
        with self.assertRaises(AccessError):
            self.env['event.event'].with_user(self.service).ilri_config_load(self.event.id)
        self.assertEqual(self._apps(self.service), {'event.event_main_menu'})
        self.assertEqual(self._children(self.service, 'event.event_main_menu'),
                         {'ilri_event_voucher.menu_ilri_voucher_dashboard'})

    def test_only_events_app(self):
        self.assertEqual(self._apps(self.committee), {'event.event_main_menu'})
        self.assertEqual(self._apps(self.ict), {'event.event_main_menu', 'base.menu_administration'})
        self.assertGreater(len(self._apps(self.env.ref('base.user_admin'))), 2, "administrators keep every app")

    def test_committee_runs_event_but_gives_no_roles(self):
        event = self.event.with_user(self.committee)
        data = event.ilri_config_scanner_save(False, {'name': 'Gate PIN', 'pin': '5837'})
        self.assertTrue(any(s['name'] == 'Gate PIN' for s in data['scanners']))
        self.assertFalse(self.env['event.event'].with_user(self.committee).ilri_config_load(self.event.id)['can_roles'])
        with self.assertRaises(AccessError):
            event.ilri_config_role_set(self.service.id, 'committee')
        with self.assertRaises(AccessError):
            event.ilri_config_user_invite('New', 'new@cgiar.org', 'service')

    def test_ict_gives_roles_and_invites(self):
        event = self.event.with_user(self.ict)
        event.ilri_config_role_set(self.service.id, 'committee')
        self.assertTrue(self.service.has_group('event.group_event_manager'))
        event.ilri_config_role_set(self.service.id, 'service')
        self.assertFalse(self.service.has_group('event.group_event_manager'), "a lower role takes rights away")
        self.assertTrue(self.service.has_group('ilri_event_voucher.group_ilri_service_provider'))
        event.ilri_config_role_set(self.committee.id, 'ict')
        self.assertTrue(self.committee.has_group('base.group_erp_manager'))
        event.ilri_config_role_set(self.committee.id, 'committee')
        self.assertFalse(self.committee.has_group('base.group_erp_manager'))
        with self.assertRaises(UserError):
            event.ilri_config_role_set(self.ict.id, 'service')
        data = event.ilri_config_user_invite('Wanjiru Caterer', 'Caterer@Example.com', 'service')
        self.assertEqual(data['invited'], 'caterer@example.com')
        new = self.env['res.users'].search([('login', '=', 'caterer@example.com')])
        self.assertTrue(new.has_group('ilri_event_voucher.group_ilri_service_provider'))
        self.assertFalse(new.has_group('event.group_event_registration_desk'))
        self.assertEqual(new.action_id.id, self.dashboard.id)
        with self.assertRaises(UserError):
            event.ilri_config_user_invite('Again', 'caterer@example.com', 'service')
        roles = {r['key']: [u['id'] for u in r['users']] for r in data['roles']}
        self.assertIn(new.id, roles['service'])

    def test_older_roles_mapped(self):
        manager = new_test_user(self.env, login='ilri_role_old_mgr', groups='base.group_user,event.group_event_manager')
        desk = new_test_user(self.env, login='ilri_role_old_desk', groups='base.group_user,event.group_event_registration_desk')
        self.env['res.users']._ilri_map_roles()
        self.assertTrue(manager.has_group('ilri_event_voucher.group_ilri_committee'))
        self.assertFalse(desk.has_group('ilri_event_voucher.group_ilri_service_provider'))
        data = self.env['event.event'].with_user(self.ict).ilri_config_load(self.event.id)
        older = next(r for r in data['roles'] if r['key'] == 'older')
        self.assertIn(desk.id, [u['id'] for u in older['users']])
