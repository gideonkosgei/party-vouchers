"""QR codes carry <base url>/v/<token>: signed links that phones' camera apps open, and the in-app reader."""
import base64
import ctypes
import ctypes.util
import io
import json
import re
from datetime import timedelta

from odoo import fields
from odoo.tests import HttpCase, TransactionCase, tagged

from odoo.addons.ilri_event_voucher.controllers import scanner_pin
from odoo.addons.ilri_event_voucher.models.voucher_token import TOKEN_RE, parse_token

from .test_scanner_pin import PinSetup


def zbar_decode(png_bytes):
    """The texts of the QR codes in a PNG, read with the system's libzbar (None if it is missing)."""
    path = ctypes.util.find_library('zbar')
    if not path:
        return None
    from PIL import Image
    zbar = ctypes.CDLL(path)
    zbar.zbar_image_scanner_create.restype = ctypes.c_void_p
    zbar.zbar_image_create.restype = ctypes.c_void_p
    zbar.zbar_image_first_symbol.restype = ctypes.c_void_p
    zbar.zbar_symbol_next.restype = ctypes.c_void_p
    zbar.zbar_symbol_get_data.restype = ctypes.c_char_p
    for name in ('zbar_image_scanner_set_config', 'zbar_image_set_format', 'zbar_image_set_size',
                 'zbar_image_set_data', 'zbar_scan_image', 'zbar_image_first_symbol', 'zbar_symbol_next',
                 'zbar_symbol_get_data', 'zbar_image_destroy', 'zbar_image_scanner_destroy'):
        getattr(zbar, name).argtypes = None
    # pure black and white: the generator anti-aliases module edges when the size is not a multiple
    image = Image.open(io.BytesIO(png_bytes)).convert('L').point(lambda v: 255 if v > 127 else 0)
    # a white margin: the ticket QR codes are drawn without a quiet zone
    framed = Image.new('L', (image.width + 80, image.height + 80), 255)
    framed.paste(image, (40, 40))
    data = framed.tobytes()
    scanner = ctypes.c_void_p(zbar.zbar_image_scanner_create())
    zbar.zbar_image_scanner_set_config(scanner, 0, 0, 0)    # all symbologies off (ZBAR_CFG_ENABLE)
    zbar.zbar_image_scanner_set_config(scanner, 64, 0, 1)   # ZBAR_QRCODE on
    img = ctypes.c_void_p(zbar.zbar_image_create())
    zbar.zbar_image_set_format(img, ctypes.c_ulong(0x30303859))   # 'Y800' (8-bit grey)
    zbar.zbar_image_set_size(img, ctypes.c_uint(framed.width), ctypes.c_uint(framed.height))
    buffer = ctypes.create_string_buffer(data, len(data))
    zbar.zbar_image_set_data(img, buffer, ctypes.c_ulong(len(data)), None)
    zbar.zbar_scan_image(scanner, img)
    texts = []
    symbol = zbar.zbar_image_first_symbol(img)
    while symbol:
        texts.append(zbar.zbar_symbol_get_data(ctypes.c_void_p(symbol)).decode())
        symbol = zbar.zbar_symbol_next(ctypes.c_void_p(symbol))
    zbar.zbar_image_scanner_destroy(scanner)
    return texts


@tagged('post_install', '-at_install')
class TestQrTokens(PinSetup, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.setup_event()
        cls.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://events.ilri.org')
        cls.Redemption = cls.env['ilri.voucher.redemption']

    def token(self, kind, reg=None):
        return (reg or self.reg)._ilri_token(kind)

    def test_tokens_made_for_each_registration(self):
        kinds = sorted(self.reg.ilri_token_ids.mapped('kind'))
        self.assertEqual(kinds, ['admit', 'drinks', 'meal'])
        for token in self.reg.ilri_token_ids:
            self.assertRegex(token.token, r'^[A-Za-z0-9]{10}$')
            self.assertFalse(token.token.isdigit())
            self.assertNotIn(str(self.reg.id), token._ilri_url().rsplit('/', 1)[0])
        url = self.token('admit')._ilri_url()
        self.assertEqual(url, 'https://events.ilri.org/v/' + self.token('admit').token)
        self.assertEqual(parse_token(url), self.token('admit').token)
        self.assertEqual(parse_token(self.token('meal').token), self.token('meal').token)
        self.assertIsNone(parse_token(self.reg.barcode + '-MEAL'))

    def test_five_digit_short_codes(self):
        tokens = self.reg.ilri_token_ids
        codes = tokens.mapped('short_code')
        self.assertTrue(all(re.fullmatch(r'[1-9]\d{4}', code) for code in codes), codes)
        self.assertEqual(len(set(codes)), len(codes))
        # typed at the bar: the drinks voucher's 5 digits
        result = self.Redemption.redeem(self.token('drinks').short_code, None, self.bar.id, source='manual',
                                        beverage='beer', quantity=1)
        self.assertEqual(result['status'], 'drink_redeemed')
        scan = self.Redemption.browse(result['redemption_id'])
        self.assertEqual((scan.token_id, scan.scanned_code), (self.token('drinks'), self.token('drinks').token))
        # the meal code at the bar is the meal voucher, not a drink
        self.assertEqual(self.Redemption.redeem(self.token('meal').short_code, None, self.bar.id)['status'],
                         'wrong_station')
        # unknown and replaced codes
        unused = next(str(n) for n in range(10000, 99999) if str(n) not in codes)
        self.assertEqual(self.Redemption.redeem(unused, None, self.bar.id)['status'], 'invalid_code')
        old = self.token('meal').short_code
        self.reg.action_ilri_regenerate_tokens()
        result = self.Redemption.redeem(old, None, self.food.id)
        self.assertEqual(result['subtitle'], 'This QR was replaced. Ask the guest for their latest ticket')
        self.assertNotEqual(self.token('meal').short_code, old, "codes are never reused")
        # printed under the QR codes; the QR links keep the long token
        values = self.reg._ilri_ticket_values()
        self.assertEqual(values['qr_main_token'], self.token('admit').short_code)
        self.assertEqual({v['token'] for v in values['vouchers']}, {self.token('meal').short_code,
                                                                    self.token('drinks').short_code})
        self.assertIn('/v/' + self.token('admit').token, values['qr_main_value'])
        # tokens made before short codes get one
        self.env.cr.execute("UPDATE ilri_voucher_token SET short_code = NULL WHERE id = %s", [self.token('admit').id])
        self.assertGreaterEqual(self.env['ilri.voucher.token']._ilri_fill_short_codes(), 1)
        self.assertRegex(self.token('admit').short_code, r'^\d{5}$')

    def test_link_and_bare_token_redeem(self):
        url = self.token('drinks')._ilri_url()
        result = self.Redemption.redeem(url, None, self.bar.id, source='camera', beverage='beer', quantity=1)
        self.assertEqual(result['status'], 'drink_redeemed')
        scan = self.Redemption.browse(result['redemption_id'])
        self.assertEqual((scan.scan_source, scan.token_kind, scan.token_id), ('camera', 'drinks', self.token('drinks')))
        self.assertEqual(scan.scanned_code, self.token('drinks').token)
        # typed by hand in the wrong case: still found (only one token matches)
        result = self.Redemption.redeem(self.token('drinks').token.swapcase(), None, self.bar.id, source='manual')
        self.assertEqual(result['status'], 'drink_final')

    def test_meal_token_at_the_bar_is_wrong_station(self):
        result = self.Redemption.redeem(self.token('meal')._ilri_url(), None, self.bar.id, source='phone_link')
        self.assertEqual((result['status'], result['severity']), ('wrong_station', 'attention'))
        self.assertEqual(self.reg.meal_count, 0)

    def test_revoked_token_is_not_valid(self):
        old = self.token('meal')
        self.reg.action_ilri_regenerate_tokens()
        self.assertFalse(old.active)
        new = self.token('meal')
        self.assertNotEqual(old.token, new.token)
        self.assertFalse(self.reg.ilri_qr_ticket_sent, "the ticket must be resent")
        result = self.Redemption.redeem(old._ilri_url(), None, self.food.id, source='camera')
        self.assertEqual(result['status'], 'invalid_code')
        self.assertEqual(self.reg.meal_count, 0)
        self.assertEqual(self.Redemption.redeem(new.token, None, self.food.id, source='camera')['status'],
                         'meal_redeemed')

    def test_old_codes_until_the_cut_off(self):
        self.event.ilri_legacy_codes_until = fields.Datetime.now() + timedelta(days=1)
        result = self.Redemption.redeem(self.reg.barcode + '-DRINKS', None, self.bar.id, source='keyboard',
                                        beverage='beer', quantity=1)
        self.assertEqual(result['status'], 'drink_redeemed')
        self.assertEqual(self.Redemption.browse(result['redemption_id']).token_kind, 'legacy')
        self.event.ilri_legacy_codes_until = fields.Datetime.now() - timedelta(minutes=1)
        result = self.Redemption.redeem(self.reg.barcode + '-DRINKS', None, self.bar.id, source='camera')
        self.assertEqual((result['status'], result['title']), ('invalid_code', 'NOT A VALID VOUCHER'))
        self.assertEqual(result['subtitle'], 'Old ticket code. Ask the guest for their latest ticket')
        self.assertEqual(self.reg.drinks_count, 1)
        # the new link QR codes are not affected
        self.assertEqual(self.Redemption.redeem(self.token('drinks').token, None, self.bar.id,
                                                source='camera')['status'], 'drink_final')

    def test_base_url_warning(self):
        self.assertFalse(self.event._ilri_base_url_problem())
        for url in ('http://localhost:8069', 'http://10.0.0.5:8069', 'http://odoo', 'http://events.ilri.org'):
            self.env['ir.config_parameter'].sudo().set_param('web.base.url', url)
            self.assertTrue(self.event._ilri_base_url_problem(), url)

    def test_ticket_qr_codes_decode_to_the_links(self):
        html = self.env['ir.actions.report']._render_qweb_html(
            'event.action_report_event_registration_full_page_ticket', self.reg.ids)[0].decode()
        images = []
        for tag in re.findall(r'<img[^>]*>', html):
            src = re.search(r'src="data:image/png;base64,([^"]+)"', tag)
            value = re.search(r'data-qr-value="([^"]+)"', tag)
            if src and value:
                images.append((src.group(1), value.group(1)))
        vouchers = self.reg._ilri_ticket_values()['vouchers']
        expected = {self.token('admit')._ilri_url()} | {v['code'] for v in vouchers}
        self.assertEqual(len(expected), 1 + len(vouchers))
        self.reg.invalidate_recordset(['ilri_token_ids'])
        active = self.reg.ilri_token_ids
        for url in expected:
            self.assertIn(parse_token(url), active.mapped('token'), url)
            self.assertIn(parse_token(url), html, "short code printed under the QR")
        self.assertEqual({value for _b64, value in images}, expected)
        self.assertNotIn(self.reg.barcode + '-MEAL', html)
        decoded = [zbar_decode(base64.b64decode(b64)) for b64, _value in images]
        if decoded and decoded[0] is None:
            self.skipTest("libzbar is not installed: QR images not decoded")
        self.assertEqual({texts[0] for texts in decoded if texts}, expected)
        self.assertTrue(all(len(texts) == 1 for texts in decoded))

    def test_email_template_uses_the_link(self):
        template = self.env.ref('event.event_subscription')
        self.env['event.registration']._ilri_patch_ticket_emails()
        self.assertIn('object.ilri_qr_src', template.body_html)
        self.assertNotIn('{{object.barcode}}', template.body_html)
        body = template._render_field('body_html', self.reg.ids)[self.reg.id]
        self.assertIn(self.reg.ilri_qr_token, body)
        self.assertIn('barLevel=M', self.reg.ilri_qr_src)


@tagged('post_install', '-at_install')
class TestQrLinkHttp(PinSetup, HttpCase):
    """/v/<token> as a phone, a guest and a link-preview bot open it."""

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
        return response.json()['result']

    def snapshot(self):
        self.env.invalidate_all()
        return (self.env['ilri.voucher.redemption'].sudo().search_count([]), self.reg.state,
                self.reg.meal_count, self.reg.drinks_count)

    def test_get_changes_nothing(self):
        token = self.reg._ilri_token('drinks')
        before = self.snapshot()
        for url in ('/v/' + token.token, '/v/' + token.token + '?staff=1'):
            response = self.url_open(url)
            self.assertEqual(response.status_code, 200)
            self.assertIn('noindex', response.headers.get('X-Robots-Tag', ''))
        # even a browser with a scanner signed in: the GET only loads the page
        self.call('/login', pin=self.ann_pin)
        response = self.url_open('/v/' + token.token)
        self.assertIn('ilri_event_voucher.pin_scanner_boot', response.text)
        self.assertIn(token.token, response.text)
        self.assertEqual(self.snapshot(), before)
        token.invalidate_recordset()
        self.assertEqual(token.view_count, 1, "only the guest's view is counted")

    def test_guest_sees_status_only(self):
        token = self.reg._ilri_token('drinks')
        page = self.url_open('/v/' + token.token).text
        self.assertIn('Amina W.', page)
        self.assertIn('Valid · 2 drinks left', page)
        self.assertIn('Show this to a staff member to redeem', page)
        self.assertIn('Staff? Sign in with PIN', page)
        self.assertNotIn('amina@example.org', page)
        self.assertNotIn('Wanjiru', page)
        self.assertNotIn('pin_scanner_boot', page)
        meal = self.reg._ilri_token('meal')
        self.env['ilri.voucher.redemption'].redeem(meal.token, None, self.food.id, source='camera')
        self.assertIn('Meal already used at', self.url_open('/v/' + meal.token).text)
        self.reg.action_cancel()
        self.assertIn('Cancelled', self.url_open('/v/' + token.token).text)
        self.assertIn('Not valid', self.url_open('/v/AAAAAAAAAA').text)

    def test_revoked_link_not_valid(self):
        old = self.reg._ilri_token('drinks')
        self.reg.action_ilri_regenerate_tokens()
        page = self.url_open('/v/' + old.token).text
        self.assertIn('Not valid', page)
        self.assertIn('replaced', page)

    def test_scanner_phone_redeems_once(self):
        self.patch(type(self.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 5)
        token = self.reg._ilri_token('drinks')
        self.assertTrue(self.call('/login', pin=self.ann_pin)['ok'])
        self.assertIn('"pending": {"token": "%s"' % token.token, self.url_open('/v/' + token.token).text)
        # the page's JavaScript posts the redemption
        first = self.call('/redeem', code=token.token, source='phone_link', beverage='beer', quantity=1)
        self.assertEqual(first['status'], 'drink_redeemed')
        scan = self.env['ilri.voucher.redemption'].browse(first['redemption_id'])
        self.assertEqual((scan.scan_source, scan.scanner_id, scan.token_kind), ('phone_link', self.ann, 'drinks'))
        # a reload within 5 seconds: the page posts again, nothing is counted
        self.url_open('/v/' + token.token)
        again = self.call('/redeem', code=token.token, source='phone_link')
        self.assertEqual(again['status'], 'duplicate_scan')
        self.env.invalidate_all()
        self.assertEqual(self.reg.drinks_count, 1)

    def test_meal_link_at_the_bar(self):
        self.call('/login', pin=self.ann_pin)
        result = self.call('/redeem', code=self.reg._ilri_token('meal').token, source='phone_link')
        self.assertEqual(result['status'], 'wrong_station')

    def test_locked_phone_shows_keypad_then_redeems(self):
        token = self.reg._ilri_token('drinks')
        self.call('/login', pin=self.ann_pin)
        self.call('/lock', reason='idle')
        page = self.url_open('/v/' + token.token).text
        self.assertIn('pin_scanner_boot', page, "a locked phone opens the PIN keypad, not the public page")
        self.assertIn('"signed_in": false', page)
        self.assertEqual(self.call('/redeem', code=token.token, source='phone_link')['refused'], 'locked')
        self.call('/login', pin=self.ann_pin)
        self.assertEqual(self.call('/redeem', code=token.token, source='phone_link')['status'], 'choose_drink')
        self.assertEqual(self.call('/redeem', code=token.token, source='phone_link', beverage='beer',
                                   quantity=1)['status'], 'drink_redeemed')

    def test_session_cookie_reaches_links(self):
        self.call('/login', pin=self.ann_pin)
        cookie = next(c for c in self.opener.cookies if c.name == scanner_pin.SESSION_COOKIE and c.value)
        self.assertEqual(cookie.path, '/')
        self.assertTrue(cookie.has_nonstandard_attr('HttpOnly'))

    def test_camera_denied_manual_entry(self):
        """The in-app reader with the camera refused: instructions, then the typed short code works."""
        token = self.reg._ilri_token('drinks')
        self.assertTrue(self.call('/login', pin=self.ann_pin)['ok'])
        session = next(c.value for c in self.opener.cookies if c.name == scanner_pin.SESSION_COOKIE and c.value)
        code = """
            const wait = async (sel) => { for (let i = 0; i < 100; i++) { const el = document.querySelector(sel);
                if (el) return el; await new Promise(r => setTimeout(r, 100)); } throw new Error('missing ' + sel); };
            (async () => {
                navigator.mediaDevices.getUserMedia = () => Promise.reject(new DOMException('denied', 'NotAllowedError'));
                const button = (text) => [...document.querySelectorAll('.ilri-m-foot button')]
                    .find(b => b.textContent.includes(text));
                const noScroll = (where) => {
                    const page = document.scrollingElement;
                    if (page.scrollHeight > window.innerHeight + 1) throw new Error('page scrolls ' + where);
                    const body = document.querySelector('.ilri-m-body');
                    if (body && body.scrollHeight > body.clientHeight + 1) throw new Error('body overflows ' + where);
                };
                // camera mode (re)started after the camera was refused: instructions, the damaged-QR link
                await wait('.ilri-m-app');
                if (button('Type code')) button('Type code').click(); else await wait('#ilri_scan_code');
                (await wait('.ilri-m-foot .ilri-m-btn-main')).click();
                const problem = await wait('.ilri-m-camera-msg[role="alert"]');
                if (!problem.textContent.includes('CAMERA BLOCKED')) throw new Error('no instructions');
                if (!button('Switch camera')) throw new Error('no switch camera button');
                noScroll('camera');
                (await wait('.ilri-m-damaged')).click();
                const input = await wait('#ilri_scan_code');
                input.value = '%s'; input.dispatchEvent(new Event('input', {bubbles: true}));
                input.form.requestSubmit();
                // first drink: WHICH DRINK? and HOW MANY NOW on one screen; nothing redeemed yet
                const ask = await wait('.ilri-m-result[data-status="choose_drink"]');
                if (document.querySelector('.ilri-m-camera, .ilri-m-damaged, .ilri-qrv-rail'))
                    throw new Error('camera controls still shown under the question');
                const picked = ask.querySelector('.ilri-m-drink-on');
                if (!picked || picked.dataset.key !== 'beer' || !picked.querySelector('.ilri-m-reg'))
                    throw new Error('registered choice not preselected');
                noScroll('question');
                ask.querySelector('.ilri-m-step[aria-label="One more"]').click();
                await new Promise(r => setTimeout(r, 50));
                const confirm = ask.querySelector('.ilri-m-foot .ilri-m-btn-main');
                if (!/^Serve 2 /.test(confirm.textContent.trim())) throw new Error('button ' + confirm.textContent);
                confirm.click();
                const result = await wait('.ilri-m-result[data-status="drink_final"]');
                if (!result.textContent.includes('LAST DRINKS SERVED')) throw new Error('title');
                if (!result.querySelector('.ilri-m-foot').textContent.includes('Scan next')) throw new Error('no Scan next');
                noScroll('result');
                console.log('test successful');
            })().catch(e => console.error(e.message));
        """ % token.token
        # the public scanner page (its own small bundle), signed in as Ann at the bar
        self.browser_js(self.base, code, cookies={scanner_pin.SESSION_COOKIE: session}, timeout=60)
        scan = self.env['ilri.voucher.redemption'].sudo().search([('token_id', '=', token.id)])
        self.assertEqual(len(scan), 1, "one record for both drinks")
        self.assertEqual((scan.scan_source, scan.scanner_id), ('manual', self.ann))
        self.assertEqual((scan.quantity, scan.drink_from, scan.drink_to, scan.beverage), (2, 1, 2, 'beer'))


@tagged('post_install', '-at_install')
class TestRegistrationDesk(PinSetup, TransactionCase):
    """Odoo's Registration Desk accepts the QR link, the bare token and the 5-digit short code."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        cls.setup_event()
        cls.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://events.ilri.org')
        Reg = cls.env['event.registration']
        cls.bo_reg = Reg.create({'event_id': cls.event.id, 'name': 'Bo Otieno', 'state': 'open'})
        cls.cy_reg = Reg.create({'event_id': cls.event.id, 'name': 'Cy Mwangi', 'state': 'open'})

    def desk(self, code):
        return self.env['event.registration'].register_attendee(code, self.event.id)

    def test_qr_link_short_code_and_token(self):
        result = self.desk(self.reg._ilri_token('admit')._ilri_url())
        self.assertEqual((result['status'], result['id']), ('confirmed_registration', self.reg.id))
        self.assertEqual(self.reg.state, 'done')
        self.assertEqual(self.desk(self.reg._ilri_token('admit').short_code)['status'], 'already_registered')
        self.assertEqual(self.desk(self.bo_reg._ilri_token('admit').short_code)['status'], 'confirmed_registration')
        self.assertEqual(self.desk(self.cy_reg._ilri_token('admit').token)['status'], 'confirmed_registration')
        # logged like a gate scan: the dashboard and the attendee history see it
        scans = self.env['ilri.voucher.redemption'].search([('registration_id', '=', self.reg.id)], order='id')
        self.assertEqual(scans.mapped('status'), ['checked_in', 'already_redeemed'])
        self.assertEqual(scans.mapped('token_kind'), ['admit', 'admit'])
        self.assertEqual(scans[0].scan_source, 'backoffice')

    def test_plain_barcode_and_bad_codes(self):
        self.assertEqual(self.desk(self.bo_reg.barcode)['status'], 'confirmed_registration')
        self.assertEqual(self.desk('00000')['error'], 'invalid_ticket')
        old = self.cy_reg._ilri_token('admit')
        self.cy_reg.action_ilri_regenerate_tokens()
        self.assertEqual(self.desk(old.short_code)['error'], 'invalid_ticket')
        self.assertEqual(self.desk(old._ilri_url())['error'], 'invalid_ticket')
        self.assertEqual(self.cy_reg.state, 'open')
