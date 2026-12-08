import json
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.ilri_event_voucher.controllers import scanner_pin
from odoo.addons.ilri_event_voucher.models.voucher_scanner import pin_is_weak


class PinSetup:

    @classmethod
    def setup_event(cls):
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=5),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 2,
            'ilri_voucher_layout': 'separate',   # these tests use the tear-off vouchers
        })
        cls.reg = cls.env['event.registration'].create({
            'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'email': 'amina@example.org', 'state': 'open',
            'meal_preference': 'veg', 'drink_preference': 'beer'})
        Station = cls.env['ilri.voucher.station']
        cls.bar = Station.create({'name': 'Bar 1', 'station_type': 'bar', 'event_id': cls.event.id})
        cls.food = Station.create({'name': 'Food A', 'station_type': 'food', 'event_id': cls.event.id})
        cls.manager = new_test_user(cls.env, login='ilri_pin_mgr', name='Manager',
                                    groups='base.group_user,event.group_event_manager')
        Scanner = cls.env['ilri.voucher.scanner'].with_user(cls.manager)
        cls.ann = Scanner.create({'name': 'Ann Bar', 'event_id': cls.event.id, 'station_ids': [(6, 0, cls.bar.ids)]})
        cls.bo = Scanner.create({'name': 'Bo Food', 'event_id': cls.event.id,
                                 'station_ids': [(6, 0, (cls.bar | cls.food).ids)]})
        cls.ann_pin = cls.ann.ilri_set_pin('5823')['pin']
        cls.bo_pin = cls.bo.ilri_set_pin()['pin']


@tagged('post_install', '-at_install')
class TestScannerPin(PinSetup, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.setup_event()
        cls.Scanner = cls.env['ilri.voucher.scanner'].sudo()

    def sign_in(self, pin, ip='10.0.0.1', browser='browser-key-0001'):
        return self.Scanner._ilri_sign_in(self.event, pin, ip, 'Mozilla/5.0 (Linux; Android 14) Chrome/120', browser)

    def test_pin_stored_hashed_only(self):
        self.assertTrue(self.ann.has_pin)
        stored = self.ann.sudo().pin_hash
        self.assertNotIn('5823', stored)
        self.assertTrue(stored.startswith('$pbkdf2-sha512$'))
        self.assertEqual(self.ann.status, 'active')
        self.assertTrue(pin_is_weak(self.bo_pin) is False)
        # the hash is not readable without the technical group
        with self.assertRaises(AccessError):
            self.ann.with_user(self.manager).read(['pin_hash'])

    def test_weak_and_duplicate_pins_rejected(self):
        for weak in ('0000', '1234', '9876', '2468', '1212', '1991', '12a4', '123'):
            with self.assertRaises(ValidationError, msg=weak):
                self.bo.with_user(self.manager).ilri_set_pin(weak)
        with self.assertRaisesRegex(ValidationError, 'already uses this PIN'):
            self.bo.with_user(self.manager).ilri_set_pin('5823')
        # the same PIN is fine at another event
        other = self.event.copy({'name': 'Other Party'})
        elsewhere = self.env['ilri.voucher.scanner'].with_user(self.manager).create({'name': 'X', 'event_id': other.id})
        self.assertEqual(elsewhere.ilri_set_pin('5823')['pin'], '5823')

    def test_only_managers_manage(self):
        desk = new_test_user(self.env, login='ilri_pin_desk', groups='base.group_user,event.group_event_registration_desk')
        with self.assertRaises(AccessError):
            self.ann.with_user(desk).ilri_set_pin('7351')
        with self.assertRaises(AccessError):
            self.env['ilri.voucher.scanner'].with_user(desk).create({'name': 'Y', 'event_id': self.event.id})

    def test_sign_in_and_wrong_pin_lockout(self):
        scanner, error, _left = self.sign_in(self.ann_pin)
        self.assertEqual((scanner, error), (self.ann, None))
        lefts = []
        for _i in range(5):
            scanner, error, left = self.sign_in('7351', ip='10.0.0.9', browser='browser-key-0009')
            lefts.append((error, left))
        self.assertEqual(lefts, [('wrong', 4), ('wrong', 3), ('wrong', 2), ('wrong', 1), ('wrong', 0)])
        # locked: even the right PIN is refused from this browser / IP for 5 minutes
        self.assertEqual(self.sign_in(self.ann_pin, ip='10.0.0.9', browser='browser-key-0009')[1], 'locked')
        self.assertEqual(self.sign_in(self.ann_pin, ip='10.0.0.2', browser='browser-key-0009')[1], 'locked')
        # another device still signs in
        self.assertEqual(self.sign_in(self.ann_pin, ip='10.0.0.3', browser='browser-key-0003')[0], self.ann)
        # after the lock time it works again
        later = fields.Datetime.now() + timedelta(minutes=6)
        with patch.object(fields.Datetime, 'now', return_value=later):
            self.assertEqual(self.sign_in(self.ann_pin, ip='10.0.0.9', browser='browser-key-0009')[0], self.ann)

    def test_per_scanner_lock(self):
        for _i in range(5):
            self.ann._ilri_register_wrong_pin()
        self.assertEqual(self.ann.status, 'locked')
        self.assertEqual(self.sign_in(self.ann_pin)[1], 'locked')
        self.ann.with_user(self.manager).ilri_unlock()
        self.assertEqual(self.ann.status, 'active')
        self.assertEqual(self.sign_in(self.ann_pin)[0], self.ann)

    def test_expired_pin(self):
        self.assertEqual(self.ann.pin_expires_at, self.event.date_end + timedelta(days=1))
        self.ann.sudo().pin_expires_at = fields.Datetime.now() - timedelta(minutes=1)
        self.assertEqual(self.ann.status, 'expired')
        self.assertEqual(self.sign_in(self.ann_pin)[1], 'expired')

    def test_sessions_end_on_disable_idle_and_twelve_hours(self):
        Session = self.env['ilri.voucher.scanner.session'].sudo()
        token = Session._ilri_open(self.ann, self.bar, '10.0.0.1', 'UA')
        self.assertTrue(Session._ilri_current(token))
        self.assertFalse(Session._ilri_current('not-a-token'))
        with patch.object(fields.Datetime, 'now', return_value=fields.Datetime.now() + timedelta(minutes=3)):
            self.assertFalse(Session._ilri_current(token), "idle for longer than 2 minutes")
        token = Session._ilri_open(self.ann, self.bar, '10.0.0.1', 'UA')
        self.ann.with_user(self.manager).active = False
        self.assertFalse(Session._ilri_current(token), "disabling a scanner ends its sessions")
        self.assertEqual(self.ann.status, 'disabled')
        self.ann.with_user(self.manager).active = True
        token = Session._ilri_open(self.ann, self.bar, '10.0.0.1', 'UA')
        session = Session._ilri_current(token)
        session.started_at = fields.Datetime.now() - timedelta(hours=12, minutes=1)
        self.assertFalse(Session._ilri_current(token), "at most 12 hours")
        self.assertEqual(session.end_reason, 'expired')

    def test_redemption_records_scanner(self):
        Scan = self.env['ilri.voucher.redemption'].with_user(self.env.ref('base.public_user')).sudo().with_context(
            ilri_scanner_id=self.ann.id, ilri_client_ip='10.0.0.7', ilri_user_agent='Phone UA')
        r = Scan.redeem(self.reg.barcode + '-DRINKS', None, self.bar.id, event_id=self.event.id,
                        beverage='beer', quantity=1)
        self.assertEqual(r['status'], 'drink_redeemed')
        scan = self.env['ilri.voucher.redemption'].browse(r['redemption_id'])
        self.assertEqual((scan.scanner_id, scan.client_ip, scan.user_agent, scan.staff_name, scan.user_id.id),
                         (self.ann, '10.0.0.7', 'Phone UA', 'Ann Bar', False))
        # undo: only the scanner who scanned it
        with self.assertRaises(AccessError):
            Scan.with_context(ilri_scanner_id=self.bo.id).undo(scan.id)
        self.assertEqual(Scan.undo(scan.id)['status'], 'undone')


@tagged('post_install', '-at_install')
class TestScannerPinHttp(PinSetup, HttpCase):
    """The public page and its JSON routes, as a phone would use them."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.setup_event()
        cls.base = '/voucher/scan/' + cls.event._ilri_scan_slug()

    def setUp(self):
        super().setUp()
        self.patch(scanner_pin, 'LOGIN_DELAY', 0)
        scanner_pin._calls.clear()

    def call(self, route, **params):
        response = self.url_open(self.base + route, data=json.dumps({'params': params}),
                                 headers={'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertNotIn('error', body, body.get('error'))
        return body['result']

    def test_page_and_flow(self):
        page = self.url_open(self.base)
        self.assertEqual(page.status_code, 200)
        self.assertIn('ilri_event_voucher.pin_scanner_boot', page.text)
        self.assertEqual(self.url_open('/voucher/scan/staff-party-999999').status_code, 404)

        # nothing works before signing in
        self.assertEqual(self.call('/redeem', code=self.reg.barcode + '-DRINKS')['refused'], 'locked')
        self.assertEqual(self.call('/login', pin='7351')['message'], 'Wrong PIN · 4 tries left')

        state = self.call('/login', pin=self.ann_pin)
        self.assertTrue(state['ok'])
        self.assertEqual((state['scanner']['name'], state['station_id']), ('Ann Bar', self.bar.id))
        cookie = self.opener.cookies.get(scanner_pin.SESSION_COOKIE)
        self.assertTrue(cookie)
        self.assertFalse(self.env['ilri.voucher.scanner.session'].sudo().search([]).filtered(
            lambda s: s.token_hash == cookie), "only the token's hash is stored")

        r = self.call('/redeem', code=self.reg.barcode + '-DRINKS', device_time='2030-01-01T10:00:00')
        self.assertEqual((r['status'], r['actions']), ('choose_drink', ['serve']), "the question passes the filter")
        r = self.call('/redeem', code=self.reg.barcode + '-DRINKS', device_time='2030-01-01T10:00:00',
                      beverage='beer', quantity=1)
        self.assertEqual(r['status'], 'drink_redeemed')
        self.assertNotIn('view_history', r['actions'])
        scan = self.env['ilri.voucher.redemption'].browse(r['redemption_id'])
        self.assertEqual((scan.scanner_id, scan.client_ip), (self.ann, '127.0.0.1'))

        # a station that is not hers is refused
        self.assertEqual(self.call('/station', station_id=self.food.id)['refused'], 'station')

        self.call('/lock')
        self.assertEqual(self.call('/redeem', code=self.reg.barcode + '-DRINKS')['refused'], 'locked')

    def test_several_stations_need_a_pick(self):
        state = self.call('/login', pin=self.bo_pin)
        self.assertFalse(state['station_id'])
        self.assertEqual(len(state['stations']), 2)
        self.assertEqual(self.call('/redeem', code=self.reg.barcode + '-MEAL')['refused'], 'station')
        self.assertEqual(self.call('/station', station_id=self.food.id)['station_id'], self.food.id)
        self.assertEqual(self.call('/redeem', code=self.reg.barcode + '-MEAL')['status'], 'meal_redeemed')

    def test_closed_after_pins_expire(self):
        end = fields.Datetime.now() - timedelta(days=2)
        self.event.write({'date_begin': end - timedelta(hours=5), 'date_end': end})
        self.assertEqual(self.call('/login', pin=self.ann_pin)['refused'], 'closed')
        self.assertIn('Scanning for this event has closed', self.url_open(self.base).text)


@tagged('post_install', '-at_install')
class TestScannerExpiry(PinSetup, TransactionCase):
    """Expired scanners can be brought back; PINs follow the event's dates; managers choose the PIN."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.setup_event()
        cls.Event = cls.event.with_user(cls.manager)

    def expire(self, scanner):
        scanner.sudo().pin_expires_at = fields.Datetime.now() - timedelta(minutes=5)
        self.assertEqual(scanner.status, 'expired')

    def test_reactivate_expired(self):
        self.expire(self.ann)
        data = self.Event.ilri_config_scanner_action(self.ann.id, 'reactivate')
        self.ann.invalidate_recordset()
        self.assertEqual(self.ann.status, 'active')
        self.assertEqual(self.ann.pin_expires_at, self.event._ilri_pin_expiry())
        self.assertEqual(next(s for s in data['scanners'] if s['id'] == self.ann.id)['status'], 'active')
        # the PIN works again
        scanner, error, _left = self.env['ilri.voucher.scanner'].sudo()._ilri_sign_in(
            self.event, self.ann_pin, '10.0.0.1', 'Mozilla/5.0', 'browser-key-0001')
        self.assertEqual((scanner, error), (self.ann, None))

    def test_reactivate_after_the_event_ended(self):
        self.event.sudo().write({'date_begin': fields.Datetime.now() - timedelta(days=3),
                                 'date_end': fields.Datetime.now() - timedelta(days=2)})
        self.expire(self.ann)
        self.ann.with_user(self.manager).ilri_reactivate()
        self.assertGreater(self.ann.pin_expires_at, fields.Datetime.now() + timedelta(hours=23))

    def test_reset_pin_on_expired_scanner(self):
        self.expire(self.ann)
        data = self.Event.ilri_config_scanner_action(self.ann.id, 'set_pin', '7391')
        self.assertEqual(data['new_pin']['pin'], '7391', "the manager's own PIN")
        self.assertEqual(self.ann.status, 'active', "a new PIN brings an expired scanner back")

    def test_custom_pin_rules(self):
        with self.assertRaisesRegex(ValidationError, 'too easy'):
            self.Event.ilri_config_scanner_action(self.ann.id, 'set_pin', '1234')
        with self.assertRaisesRegex(ValidationError, 'already uses this PIN'):
            self.Event.ilri_config_scanner_action(self.bo.id, 'set_pin', '5823')
        self.assertTrue(len(self.Event.ilri_config_scanner_action(self.ann.id, 'set_pin', False)['new_pin']['pin']) == 4,
                        "empty: a random PIN")

    def test_expiry_follows_the_event(self):
        manual = fields.Datetime.now() + timedelta(days=30)
        self.bo.sudo().pin_expires_at = manual
        self.event.with_user(self.manager).date_end = self.event.date_end + timedelta(days=1)
        self.assertEqual(self.ann.pin_expires_at, self.event._ilri_pin_expiry(), "default expiry moves with the event")
        self.assertEqual(self.bo.pin_expires_at, manual, "an expiry set by hand stays")
