"""/v/<token>: an attendee's phone gets their ticket page, a staff phone the scanner (never the reverse)."""
import json
from datetime import timedelta

from odoo import fields
from odoo.tests import HttpCase, tagged

from odoo.addons.ilri_event_voucher.controllers import scanner_pin
from odoo.addons.ilri_event_voucher.tests.test_scanner_pin import PinSetup


@tagged('post_install', '-at_install')
class TestTicketLink(PinSetup, HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)
        cls.setup_event()
        cls.base = '/voucher/scan/' + cls.event._ilri_scan_slug()

    def setUp(self):
        super().setUp()
        self.patch(scanner_pin, 'LOGIN_DELAY', 0)
        scanner_pin._calls.clear()
        self.admit = self.reg._ilri_token('admit')

    def call(self, route, **params):
        response = self.url_open(self.base + route, data=json.dumps({'params': params}),
                                 headers={'Content-Type': 'application/json'})
        self.assertEqual(response.status_code, 200)
        return response.json()['result']

    def open_link(self, token=None):
        return self.url_open('/v/' + (token or self.admit).token).text

    def cookie(self, name):
        return next((c for c in self.opener.cookies if c.name == name and c.value), None)

    def snapshot(self):
        self.env.invalidate_all()
        return (self.env['ilri.voucher.redemption'].sudo().search_count([]), self.reg.state,
                self.env['event.vote'].sudo().search_count([]))

    # ------------------------------------------------------------ who sees what

    def test_fresh_phone_sees_its_ticket_never_the_keypad(self):
        self.opener.cookies.clear()
        page = self.open_link()
        self.assertIn('Hi <em>Amina</em>', page)
        self.assertIn('Not yet', page, "entry: not checked in yet")
        self.assertNotIn('pin_scanner_boot', page)
        self.assertNotIn('ENTER YOUR PIN', page)
        self.assertNotIn('PIN', page)
        # ?staff=1 (old links) changes nothing
        self.assertNotIn('pin_scanner_boot', self.url_open('/v/%s?staff=1' % self.admit.token).text)

    def test_scanner_signed_in_redeems(self):
        self.assertTrue(self.call('/login', pin=self.ann_pin)['ok'])
        marker = self.cookie(scanner_pin.DEVICE_COOKIE)
        self.assertTrue(marker, "a correct PIN marks the phone as a staff device")
        self.assertEqual(marker.path, '/')
        self.assertTrue(marker.has_nonstandard_attr('HttpOnly'))
        self.assertEqual(marker.get_nonstandard_attr('SameSite'), 'Lax')
        self.assertGreater(marker.expires, fields.Datetime.now().timestamp() + 3600, "lives past the session")
        self.assertNotEqual(marker.value, self.cookie(scanner_pin.SESSION_COOKIE).value)
        device = self.env['ilri.scanner.device'].sudo().search([('event_id', '=', self.event.id)])
        self.assertEqual((len(device), device.scanner_id), (1, self.ann))
        self.assertGreaterEqual(device.expires_at, self.event.date_end + timedelta(days=1))
        page = self.open_link(self.reg._ilri_token('drinks'))
        self.assertIn('pin_scanner_boot', page)
        self.assertIn('"signed_in": true', page)
        self.assertIn('"pending": {"token": "%s"' % self.reg._ilri_token('drinks').token, page)
        # the page's JavaScript redeems
        result = self.call('/redeem', code=self.reg._ilri_token('drinks').token, source='phone_link',
                           beverage='beer', quantity=1)
        self.assertEqual(result['status'], 'drink_redeemed')

    def test_locked_scanner_phone_gets_the_keypad_then_redeems(self):
        self.call('/login', pin=self.ann_pin)
        self.call('/lock', reason='idle')
        page = self.open_link(self.reg._ilri_token('drinks'))
        self.assertIn('pin_scanner_boot', page, "a staff phone: the PIN keypad")
        self.assertIn('"signed_in": false', page)
        self.assertIn('"pending": {"token": "%s"' % self.reg._ilri_token('drinks').token, page)
        self.assertTrue(self.call('/login', pin=self.ann_pin)['ok'])
        self.assertEqual(len(self.env['ilri.scanner.device'].sudo().search([('event_id', '=', self.event.id)])), 1,
                         "the same phone keeps one marker")
        self.assertEqual(self.call('/redeem', code=self.reg._ilri_token('drinks').token, source='phone_link',
                                   beverage='beer', quantity=1)['status'], 'drink_redeemed')

    def test_signed_out_device_shows_the_ticket_page(self):
        self.call('/login', pin=self.ann_pin)
        answer = self.call('/forget')
        self.assertTrue(answer['signed_out'])
        self.assertFalse(self.cookie(scanner_pin.DEVICE_COOKIE), "marker removed")
        self.assertFalse(self.cookie(scanner_pin.SESSION_COOKIE), "session cookie removed")
        device = self.env['ilri.scanner.device'].sudo().search([('event_id', '=', self.event.id)])
        self.assertEqual(device.revoke_reason, 'sign_out')
        session = self.env['ilri.voucher.scanner.session'].sudo().search([('scanner_id', '=', self.ann.id)])
        self.assertEqual(session.end_reason, 'sign_out')
        page = self.open_link()
        self.assertIn('Hi <em>Amina</em>', page)
        self.assertNotIn('pin_scanner_boot', page)
        # an old copy of the marker cookie does not count either
        self.opener.cookies.set(scanner_pin.DEVICE_COOKIE, 'x' * 32, path='/')
        self.assertNotIn('pin_scanner_boot', self.open_link())

    def test_disabled_scanner_or_event_over_drops_the_marker(self):
        self.call('/login', pin=self.ann_pin)
        self.call('/lock')
        self.ann.with_user(self.manager).write({'active': False})
        self.assertNotIn('pin_scanner_boot', self.open_link(), "scanner disabled: the attendee page")
        self.assertFalse(self.cookie(scanner_pin.DEVICE_COOKIE), "the stale marker is removed when read")
        # event over: the marker no longer counts
        Device = self.env['ilri.scanner.device'].sudo()
        token, _expires = Device._ilri_issue(self.event, self.bo)
        self.assertTrue(Device._ilri_find(token, self.event))
        self.patch(type(Device), '_ilri_until', lambda self, event: fields.Datetime.now() - timedelta(minutes=1))
        self.assertFalse(Device._ilri_find(token, self.event))

    # ------------------------------------------------------------ the ticket page

    def test_ticket_rows(self):
        self.opener.cookies.clear()
        gate = self.env['ilri.voucher.station'].create({'name': 'Gate', 'station_type': 'gate', 'event_id': self.event.id})
        self.env['ilri.voucher.redemption'].redeem(self.admit.token, 'checkin', gate.id, event_id=self.event.id,
                                                   source='camera')
        self.env['ilri.voucher.redemption'].redeem(self.reg._ilri_token('meal').token, None, self.food.id,
                                                   source='camera')
        page = self.open_link()
        self.assertRegex(page, r'Checked in \d\d:\d\d')
        self.assertIn('Served ', page)
        self.assertIn('Up to 2 · 0 served', page)
        self.assertIn(self.event.name, page)

    def test_vote_now_card(self):
        self.opener.cookies.clear()
        page = self.open_link()
        self.assertNotIn('Vote now', page, "no voting: nothing about it")
        Category = self.env['event.vote.category']
        others = self.env['event.registration'].create([
            {'event_id': self.event.id, 'name': 'Nominee %s' % i, 'state': 'open'} for i in range(2)])
        others.write({'state': 'done'})
        later = Category.create({'event_id': self.event.id, 'name': 'Best dancer', 'nominee_ids': [(6, 0, others.ids)],
                                 'opens_at': fields.Datetime.now() + timedelta(hours=1)})
        self.assertRegex(self.open_link(), r'Voting opens <b class="c-countdown-value">in (59|60) min</b> · at \d\d:\d\d')
        category = Category.create({'event_id': self.event.id, 'name': 'Best dressed',
                                    'nominee_ids': [(6, 0, others.ids)]})
        category.action_open()
        page = self.open_link()
        self.assertIn('Best dressed', page)
        self.assertNotIn('Best dancer', page, "only the open categories")
        self.assertIn('Check in at the gate to vote', page, "must be checked in to vote")
        self.assertIn('c-tk-btn is-disabled', page)
        self.reg.write({'state': 'done'})
        page = self.open_link()
        self.assertIn('href="/vote/%s"' % self.admit.token, page)
        self.assertNotIn('is-disabled', page)
        # the meal voucher's link leads to the same vote (the attendee's admission token)
        self.assertIn('href="/vote/%s"' % self.admit.token, self.open_link(self.reg._ilri_token('meal')))
        self.env['event.vote'].sudo()._ilri_cast(self.reg, category, others[0])
        page = self.open_link()
        self.assertIn('✓ Voted', page)
        self.assertNotIn('href="/vote/', page, "all open categories voted: no button")
        later.unlink()

    def test_get_never_redeems_or_votes(self):
        """Link-preview bots fetch /v/ and /vote/ links without running JavaScript."""
        others = self.env['event.registration'].create([
            {'event_id': self.event.id, 'name': 'Nominee %s' % i, 'state': 'open'} for i in range(2)])
        others.write({'state': 'done'})
        self.reg.write({'state': 'done'})
        category = self.env['event.vote.category'].create({'event_id': self.event.id, 'name': 'Best dressed',
                                                            'nominee_ids': [(6, 0, others.ids)]})
        category.action_open()
        before = self.snapshot()
        self.opener.cookies.clear()
        for url in ('/v/' + self.admit.token, '/v/' + self.reg._ilri_token('meal').token,
                    '/vote/' + self.admit.token, '/vote/%s?c=%s&nominee_id=%s' % (self.admit.token, category.id, others[0].id)):
            self.assertEqual(self.url_open(url).status_code, 200)
        self.call('/login', pin=self.bo_pin)
        for url in ('/v/' + self.admit.token, '/v/' + self.reg._ilri_token('meal').token):
            self.assertIn('pin_scanner_boot', self.url_open(url).text)
        self.assertEqual(self.snapshot(), before)
