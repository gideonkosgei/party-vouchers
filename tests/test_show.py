"""Show: the menu (managers; event users see Big screen only), the buttons open the right event and step,
the launcher's link and QR open the display without a login, a new link disconnects old displays, the
connected count, the waiting screen, and the presenter on a phone after signing in."""
import html
import json
import re
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import new_test_user, tagged

from odoo.addons.ilri_event_voucher.tests.test_big_screen import BigScreenCase

PHONE = 'Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1'


@tagged('post_install', '-at_install')
class TestShow(BigScreenCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.provider = new_test_user(cls.env, login='ilri_show_sp',
                                     groups='base.group_user,ilri_event_voucher.group_ilri_service_provider')

    def setUp(self):
        super().setUp()
        self.slug = self.env['ir.http']._slug(self.event)

    def visible(self, user):
        Menu = self.env['ir.ui.menu'].with_user(user)
        ids = Menu._visible_menu_ids()
        return {xmlid for xmlid in ('menu_ilri_show_root', 'menu_ilri_show_presenter', 'menu_ilri_show_screen',
                                    'menu_ilri_show_approvals', 'menu_ilri_show_content', 'menu_ilri_show_programme',
                                    'menu_ilri_show_awards')
                if self.env.ref('ilri_event_voucher.' + xmlid).id in ids}

    def remember(self, user, event=None):
        (event or self.event).with_user(user)._ilri_remember()

    def launcher(self, user=None):
        return self.event.with_user(user or self.manager).ilri_launcher_state()

    def path(self, url):
        return url[len(self.event.get_base_url()):]

    # ------------------------------------------------------------ menu

    def test_menu_for_managers_only(self):
        self.assertEqual(self.visible(self.manager), {
            'menu_ilri_show_root', 'menu_ilri_show_presenter', 'menu_ilri_show_screen', 'menu_ilri_show_approvals',
            'menu_ilri_show_content', 'menu_ilri_show_programme', 'menu_ilri_show_awards'})
        self.assertEqual(self.visible(self.user), {'menu_ilri_show_root', 'menu_ilri_show_screen'},
                         "event users: Big screen (launcher) only")
        self.assertEqual(self.visible(self.desk), set(), "scanners and desk staff: no Show menu")
        self.assertEqual(self.visible(self.provider), set())

    def test_menu_opens_the_dashboard_event(self):
        self.env['event.event'].with_user(self.manager).get_voucher_dashboard(self.event.id)
        action = self.env['event.event'].with_user(self.manager)._ilri_show('presenter')
        self.assertEqual(action['type'], 'ir.actions.act_url')
        self.assertEqual(action['url'], '/event/%s/present' % self.slug)
        self.assertEqual(action['target'], 'new')
        screen = self.env['event.event'].with_user(self.manager)._ilri_show('screen')
        self.assertEqual((screen['tag'], screen['params']['event_id']), ('ilri_screen_launcher', self.event.id))
        content = self.env['event.event'].with_user(self.manager)._ilri_show('programme')
        self.assertEqual(content['domain'], [('event_id', '=', self.event.id)])

    def test_picker_when_no_event_is_selected(self):
        Event = self.env['event.event']
        now = fields.Datetime.now()
        other = Event.create({'name': 'Other party', 'date_begin': now + timedelta(days=3),
                              'date_end': now + timedelta(days=3, hours=5)})
        Event.create({'name': 'Third party', 'date_begin': now + timedelta(days=9),
                      'date_end': now + timedelta(days=9, hours=5)})
        action = Event.with_user(self.manager)._ilri_show('presenter')
        self.assertEqual((action['res_model'], action['target']), ('ilri.show.picker', 'new'))
        picker = self.env['ilri.show.picker'].with_user(self.manager).with_context(action['context']).create(
            {'event_id': other.id})
        self.assertIn(other, Event._ilri_pickable_events())
        result = picker.action_continue()
        self.assertEqual(result['url'], '/event/%s/present' % self.env['ir.http']._slug(other))
        # remembered: the next time it opens straight away, and the dashboard shows it too
        self.assertEqual(Event.with_user(self.manager)._ilri_show('presenter')['url'], result['url'])
        self.assertEqual(Event.with_user(self.manager).get_voucher_dashboard()['event']['id'], other.id)

    def test_event_users_and_desk_staff(self):
        self.remember(self.user)
        with self.assertRaises(AccessError):
            self.env['event.event'].with_user(self.user)._ilri_show('presenter')
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).action_ilri_open_presenter()
        self.assertEqual(self.event.with_user(self.user).action_ilri_open_screen()['tag'], 'ilri_screen_launcher')
        with self.assertRaises(AccessError):
            self.event.with_user(self.desk).action_ilri_open_screen()
        with self.assertRaises(AccessError):
            self.env['event.event'].with_user(self.desk)._ilri_show('screen')

    # ------------------------------------------------------------ buttons open the right item

    def test_buttons_open_the_right_event_and_step(self):
        ev = self.event.with_user(self.manager)
        base = '/event/%s/present' % self.slug
        self.assertEqual(ev.action_ilri_open_presenter()['url'], base)
        category = self._category(self.inside[:2])
        self.assertEqual(ev.action_ilri_open_presenter('vote', category.id)['url'],
                         base + '?kind=vote&id=%d' % category.id)
        raffle = self._raffle()
        self.assertEqual(ev.action_ilri_open_presenter('raffle', raffle.id)['url'],
                         base + '?kind=raffle&id=%d' % raffle.id)
        # long service awards list › Present awards: the awards' title step
        self.remember(self.manager)
        awards = self.env['event.service.honoree'].with_user(self.manager).action_ilri_present_awards()
        self.assertEqual(awards['url'], base + '?kind=service&id=0')
        # the presenter page starts at that item
        self.authenticate(self.manager.login, self.manager.login)
        for query, kind in (('?kind=service&id=0', 'service'), ('?kind=vote&id=%d' % category.id, 'vote')):
            page = self.url_open(base + query).text
            config = json.loads(html.unescape(re.search(r'data-config="([^"]*)"', page).group(1)))
            self.assertEqual(config['kind'], kind)
            self.assertEqual(config['back_url'], '/odoo/event-dashboard', "the header links back to the dashboard")
        self.assertEqual(ev.ilri_present_state('service', 0)['item']['kind'], 'service')

    # ------------------------------------------------------------ launcher

    def test_launcher_link_and_qr_open_the_display_without_login(self):
        state = self.launcher()
        self.assertTrue(state['url'].startswith(self.event.get_base_url() + '/event/%s/screen?key=' % self.slug))
        self.assertIn('barcode_type=QR', state['qr'])
        self.assertTrue(state['can_manage'])
        self.assertIn('/event/%s/present' % self.slug, state['present_url'])
        # no session: the display and its QR image load
        response = self.url_open(self.path(state['url']))
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="c_screen"', response.text)
        qr = self.url_open(state['qr'])
        self.assertEqual(qr.status_code, 200)
        self.assertEqual(qr.headers['Content-Type'], 'image/png')
        # token= works like key=; fs=1 asks for full screen
        page = self.url_open(self.path(state['url']).replace('key=', 'token=') + '&fs=1').text
        self.assertIn('data-fullscreen="1"', page)

    def test_launcher_is_read_only_for_event_users(self):
        state = self.launcher(self.user)
        self.assertFalse(state['can_manage'])
        self.assertNotIn('present_url', state)
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).ilri_launcher_regenerate()
        with self.assertRaises(AccessError):
            self.launcher(self.desk)

    def test_regenerating_disconnects_old_displays(self):
        old = self.path(self.launcher()['url'])
        state_url = old.replace('/screen?', '/screen/state?') + '&client=tv1'
        self.assertEqual(self.url_open(state_url).status_code, 200)
        self.assertEqual(self.launcher()['connected'], 1)
        state = self.event.with_user(self.manager).ilri_launcher_regenerate()
        self.assertEqual((state['connected'], state['displays']), (0, []))
        self.assertEqual(self.url_open(state_url).status_code, 403, "the old link stops")
        self.assertEqual(self.url_open(old).status_code, 403)
        self.assertNotEqual(self.path(state['url']), old)
        self.assertEqual(self.url_open(self.path(state['url'])).status_code, 200)

    def test_connected_display_count(self):
        url = self.path(self.launcher()['url']).replace('/screen?', '/screen/state?')
        self.assertEqual(self.launcher()['connected'], 0)
        self.url_open(url + '&client=tv1')
        self.url_open(url + '&client=tv2')
        self.url_open(url + '&preview=1&client=tv3')   # the presenter's preview is not a display
        state = self.launcher()
        self.assertEqual(state['connected'], 2)
        self.assertEqual({d['name'] for d in state['displays']}, {'Display TV1', 'Display TV2'})
        # a display that stopped polling 10 s ago no longer counts, but is still listed with its last-seen time
        self.env['ilri.screen.display'].sudo().search([('client', '=', 'tv2')]).last_seen = \
            fields.Datetime.now() - timedelta(seconds=40)
        state = self.launcher()
        self.assertEqual(state['connected'], 1)
        tv2 = [d for d in state['displays'] if d['name'] == 'Display TV2'][0]
        self.assertFalse(tv2['connected'])
        self.assertGreaterEqual(tv2['seconds'], 40)

    # ------------------------------------------------------------ display and presenter

    def test_display_waits_for_the_presenter(self):
        self.event.sudo().ilri_screen_anchor = False
        self.assertTrue(self.payload()['waiting'])
        self.event.with_user(self.manager).ilri_present_state()
        self.assertFalse(self.payload()['waiting'], "the first presenter starts the show")

    def test_presenter_on_a_phone_after_login(self):
        url = '/event/%s/present' % self.slug
        response = self.url_open(url, headers={'User-Agent': PHONE}, allow_redirects=False)
        self.assertIn(response.status_code, (301, 302, 303))
        self.assertIn('/web/login', response.headers['Location'])
        self.authenticate(self.manager.login, self.manager.login)
        response = self.url_open(url, headers={'User-Agent': PHONE})
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="p_app"', response.text)
        self.assertIn('width=device-width', response.text)
        # an event user signed in on a phone is refused
        self.authenticate(self.user.login, self.user.login)
        self.assertNotIn('id="p_app"', self.url_open(url, headers={'User-Agent': PHONE}).text)

    def test_approvals_count(self):
        self.remember(self.manager)
        Event = self.env['event.event'].with_user(self.manager)
        before = Event.ilri_pending_approvals()
        self.post('message', 'Thank you all', state='pending')
        self.post('message', 'Approved already', state='approved')
        self.assertEqual(Event.ilri_pending_approvals(), before + 1)
        self.assertEqual(self.env['event.event'].with_user(self.user).ilri_pending_approvals(), 0)
        action = Event._ilri_show('approvals')
        self.assertEqual(action['res_model'], 'event.screen.post')
        self.assertTrue(action['context'].get('search_default_pending'))
