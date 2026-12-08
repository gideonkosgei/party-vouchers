"""Day-of controls: the vote category lifecycle, nominees, the presenter and what the big screen reveals."""
import json
import re
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import new_test_user, tagged

from odoo.addons.ilri_event_voucher.tests.test_raffle_vote import RaffleVoteCase


class DayOfCase(RaffleVoteCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manager2 = new_test_user(cls.env, login='ilri_rv_mgr2', name='Second Manager',
                                     groups='base.group_user,event.group_event_manager')
        cls.voters = cls.env['event.registration'].create([
            {'event_id': cls.event.id, 'name': 'Voter %s' % i, 'state': 'open'} for i in range(6)])
        cls.voters.write({'state': 'done'})
        cls.winner = cls.env['event.registration'].create(
            {'event_id': cls.event.id, 'name': 'Zara Topvote', 'email': 'zara@cgiar.org', 'state': 'open'})
        cls.winner.write({'state': 'done'})

    def setUp(self):
        super().setUp()
        self.ev = self.event.with_user(self.manager)

    def _category(self, nominees=None, **vals):
        data = self.ev.ilri_vote_save(False, dict({'name': 'Best dressed'}, **vals))
        category = self.env['event.vote.category'].browse(data['saved_id'])
        if nominees is not None:
            self.ev.ilri_vote_nominees(category.id, {'add_ids': nominees.ids})
        return category

    def _cast(self, category, votes):
        """votes: [(voter, nominee)]"""
        for voter, nominee in votes:
            _vote, code = self.env['event.vote'].sudo()._ilri_cast(voter, category, nominee)
            self.assertIsNone(code)

    def _card(self, category):
        return next(v for v in self.ev.ilri_raffles_load(self.event.id)['votes'] if v['id'] == category.id)

    def _payload(self):
        return self.event._ilri_screen_payload()


@tagged('post_install', '-at_install')
class TestLifecycle(DayOfCase):

    def test_open_needs_two_nominees(self):
        category = self._category(self.inside[:1])
        self.assertFalse(self._card(category)['can_open'])
        with self.assertRaisesRegex(UserError, 'Add at least 2 nominees'):
            self.ev.ilri_vote_action(category.id, 'open')
        self.ev.ilri_vote_nominees(category.id, {'add_ids': self.inside[1:2].ids})
        self.ev.ilri_vote_action(category.id, 'open')
        self.assertEqual(category.state, 'open')
        # open to everyone needs no list
        other = self._category(name='Best dancer')
        self.ev.ilri_vote_nominees(other.id, {'nominee_mode': 'any_attendee', 'finalist_count': 3})
        self.ev.ilri_vote_action(other.id, 'open')
        self.assertEqual((other.state, other.finalist_count), ('open', 3))

    def test_open_close_by_button(self):
        category = self._category(self.inside[:2])
        self.ev.ilri_vote_action(category.id, 'open')
        self.assertEqual(category._ilri_phase(), 'open')
        self.ev.ilri_vote_action(category.id, 'close')
        self.assertEqual((category.state, category._ilri_phase()), ('closed', 'closed'))
        self.assertTrue(category.closes_at)
        self.assertEqual(self.env['event.vote'].sudo()._ilri_cast(self.voters[0], category, self.inside[0])[1], 'closed')

    def test_open_close_by_schedule(self):
        category = self._category(self.inside[:2])
        now = fields.Datetime.now()
        self.ev.ilri_vote_action(category.id, 'schedule', {
            'opens_at': '2030-01-01T20:00', 'closes_at': '2030-01-01T20:30'})
        self.assertEqual(category._ilri_to_local_input(category.opens_at), '2030-01-01T20:00', "event time zone")
        with self.assertRaisesRegex(UserError, 'close after it opens'):
            self.ev.ilri_vote_action(category.id, 'schedule', {
                'opens_at': '2030-01-01T20:00', 'closes_at': '2030-01-01T19:00'})
        category.write({'opens_at': now - timedelta(minutes=1), 'closes_at': now + timedelta(minutes=30)})
        self.assertEqual(category._ilri_phase(), 'open', "the schedule applies at once, before the cron")
        self.env['event.vote.category']._cron_ilri_vote_schedule()
        self.assertEqual(category.state, 'open')
        category.closes_at = now - timedelta(seconds=1)
        self.assertEqual(category._ilri_phase(), 'closed')
        self.env['event.vote.category']._cron_ilri_vote_schedule()
        self.assertEqual(category.state, 'closed')
        cron = self.env.ref('ilri_event_voucher.cron_ilri_vote_schedule')
        self.assertEqual((cron.interval_number, cron.interval_type, cron.active), (1, 'minutes', True))

    def test_scheduled_draft_without_nominees_stays_closed(self):
        category = self._category(self.inside[:1])
        category.opens_at = fields.Datetime.now() - timedelta(minutes=1)
        self.env['event.vote.category']._cron_ilri_vote_schedule()
        self.assertEqual(category.state, 'draft', "never opens with fewer than 2 nominees")

    def test_extend_five_minutes(self):
        category = self._category(self.inside[:2])
        self.ev.ilri_vote_action(category.id, 'open')
        with self.assertRaisesRegex(UserError, 'no closing time'):
            self.ev.ilri_vote_action(category.id, 'extend')
        closes = fields.Datetime.now() + timedelta(minutes=10)
        category.closes_at = closes
        self.ev.ilri_vote_action(category.id, 'extend')
        self.assertEqual(category.closes_at, closes + timedelta(minutes=5))
        self.ev.ilri_vote_action(category.id, 'close')
        with self.assertRaises(UserError):
            self.ev.ilri_vote_action(category.id, 'extend')

    def test_nominees_lock_after_first_vote(self):
        category = self._category(self.inside[:3])
        self.ev.ilri_vote_action(category.id, 'open')
        self.ev.ilri_vote_nominee_remove(category.id, self.inside[2].id)   # no votes yet: fine
        self.assertEqual(category.nominee_ids, self.inside[:2])
        self._cast(category, [(self.voters[0], self.inside[0])])
        self.assertTrue(self._card(category)['locked'])
        with self.assertRaisesRegex(UserError, 'locked'):
            self.ev.ilri_vote_nominee_remove(category.id, self.inside[1].id)
        with self.assertRaisesRegex(UserError, 'locked'):
            self.ev.ilri_vote_nominees(category.id, {'add_ids': self.inside[3:4].ids})
        with self.assertRaisesRegex(UserError, 'locked'):
            self.ev.ilri_vote_nominees(category.id, {'nominee_mode': 'any_attendee'})
        self.ev.ilri_vote_nominees(category.id, {'show_photos': True})   # display options stay editable
        self.assertTrue(category.show_photos)

    def test_reopen_keeps_votes(self):
        category = self._category(self.inside[:2])
        self.ev.ilri_vote_action(category.id, 'open')
        self._cast(category, [(self.voters[0], self.inside[0]), (self.voters[1], self.inside[1])])
        self.ev.ilri_vote_action(category.id, 'close')
        self.ev.ilri_vote_action(category.id, 'reopen')
        self.assertEqual((category.state, category.vote_count), ('open', 2))
        self._cast(category, [(self.voters[2], self.inside[0])])
        self.assertEqual(category.vote_count, 3)
        with self.assertRaises(UserError):
            self.ev.ilri_vote_action(category.id, 'reopen')

    def test_cards_hide_results_until_presented(self):
        category = self._category(self.inside[:2])
        self.ev.ilri_vote_action(category.id, 'open')
        self._cast(category, [(self.voters[0], self.inside[0])])
        card = self._card(category)
        self.assertEqual((card['results'], card['vote_count'], card['eligible']), ([], 1, 14))
        self.ev.ilri_vote_action(category.id, 'close')
        self.assertEqual(self._card(category)['results'], [])
        private = self.ev.ilri_vote_results_private(category.id)
        self.assertEqual(private['rows'][0]['id'], self.inside[0].id)
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).ilri_vote_results_private(category.id)
        category._ilri_mark_presented()
        self.assertEqual(self._card(category)['results'][0]['id'], self.inside[0].id)

    def test_import_and_search_by_ticket(self):
        prefix = self.event.ilri_ticket_prefix or ''
        text = '%04d\n%s%04d\nzara@cgiar.org\nnobody@cgiar.org\n9999999' % (
            self.inside[0].id, prefix or 'X-', self.inside[1].id, )
        preview = self.ev.ilri_nominee_import_preview(text)
        self.assertEqual([p['id'] for p in preview['matched']], [self.inside[0].id, self.inside[1].id, self.winner.id])
        self.assertEqual(preview['unmatched'], ['nobody@cgiar.org', '9999999'])
        found = self.ev.ilri_attendee_search('%04d' % self.winner.id)
        self.assertEqual([r['id'] for r in found['rows']], [self.winner.id])

    def test_nominees_must_be_checked_in(self):
        category = self._category(self.inside[:2] | self.outside)
        self.assertEqual(category._ilri_nominees(), self.inside[:2])
        self.ev.ilri_vote_nominees(category.id, {'nominees_checked_in': False})
        self.assertIn(self.outside, category._ilri_nominees())

    def test_phone_follows_within_seconds(self):
        category = self._category(self.inside[:2])
        token = self.voters[0]._ilri_token('admit').token
        status = lambda: json.loads(self.url_open('/vote/%s/status?c=%s' % (token, category.id)).text)['phase']
        self.assertEqual(status(), 'gone', "a draft without schedule is not shown to voters")
        category.opens_at = fields.Datetime.now() + timedelta(hours=1)
        self.assertEqual(status(), 'scheduled')
        self.assertIn('Voting opens', self.url_open('/vote/%s?c=%s' % (token, category.id)).text)
        self.ev.ilri_vote_action(category.id, 'open')
        self.assertEqual(status(), 'open')
        page = self.url_open('/vote/%s?c=%s' % (token, category.id)).text
        self.assertIn('data-status-url="/vote/%s/status?c=%s"' % (token, category.id), page)
        self.assertIn('data-phase="open"', page)
        self.ev.ilri_vote_action(category.id, 'close')
        self.assertEqual(status(), 'closed')
        self.assertEqual(self.url_open('/vote/not-a-token/status?c=1').status_code, 403)


@tagged('post_install', '-at_install')
class TestPresenter(DayOfCase):

    def _presented_category(self):
        """4 nominees; Zara 3 votes, Guest 1 2 votes, Guest 2 1 vote, Guest 0 none."""
        category = self._category(self.inside[:3] | self.winner)
        self.ev.ilri_vote_action(category.id, 'open')
        v = self.voters
        self._cast(category, [(v[0], self.winner), (v[1], self.winner), (v[2], self.winner),
                              (v[3], self.inside[1]), (v[4], self.inside[1]), (v[5], self.inside[2])])
        return category

    def test_steps_forward_and_back_in_sync_with_the_screen(self):
        category = self._presented_category()
        with self.assertRaisesRegex(UserError, 'Close voting'):
            self.ev.ilri_present_action('present', 'vote', category.id)
        self.ev.ilri_vote_action(category.id, 'close')
        state = self.ev.ilri_present_action('present', 'vote', category.id)
        keys = [s['key'] for s in state['item']['steps']]
        self.assertEqual(keys, ['title', 'finalists', 'spotlight', 'third', 'second', 'winner', 'results'])
        seen = []
        for key in keys:
            screen = self._payload()
            self.assertEqual((screen['kind'], screen['vote']['step']), ('vote', key))
            self.assertEqual([s['status'] for s in state['item']['steps']].index('current'), keys.index(key))
            seen.append(key)
            if key == 'finalists':
                # Next during the entrance first jumps to the finished state
                self.assertFalse(screen['vote']['timing']['settled'])
                self.assertEqual(state['item']['next']['key'], 'finalists')
                state = self.ev.ilri_present_action('next', 'vote', category.id)
                self.assertEqual(self._payload()['vote']['step'], 'finalists')
                self.assertTrue(self._payload()['vote']['timing']['settled'])
            if key == 'spotlight':
                # one nominee per Next, then the places
                self.assertEqual(screen['vote']['timing']['index'], 0)
                for index in (1, 2, 3):
                    self.assertEqual(state['item']['next']['key'], 'spotlight')
                    state = self.ev.ilri_present_action('next', 'vote', category.id)
                    self.assertEqual(self._payload()['vote']['timing']['index'], index)
            if key != 'results':
                self.assertEqual(state['item']['next']['key'], keys[keys.index(key) + 1])
                state = self.ev.ilri_present_action('next', 'vote', category.id)
        self.assertEqual(category.state, 'presented')
        state = self.ev.ilri_present_action('back', 'vote', category.id)
        self.assertEqual(self._payload()['vote']['step'], 'winner')
        self.assertEqual([s['status'] for s in state['item']['steps']],
                         ['done', 'done', 'done', 'done', 'done', 'current', 'todo'])
        seq = self.event.ilri_screen_seq
        self.ev.ilri_present_action('blank')
        self.assertEqual((self._payload()['kind'], self.event.ilri_screen_seq), ('blank', seq + 1))

    def test_no_winner_leak_before_the_reveal(self):
        category = self._presented_category()
        self.ev.ilri_vote_action(category.id, 'live')
        live = self._payload()
        self.assertEqual(live['vote']['rows'][0]['id'], self.winner.id, "live standings while voting is open")
        self.ev.ilri_vote_action(category.id, 'close')
        closed = json.dumps(self._payload())
        self.assertNotIn('Zara', closed, "closed: the live view drops the standings")
        self.ev.ilri_present_action('present', 'vote', category.id)
        for step in ('title', 'finalists', 'spotlight', 'third', 'second'):
            payload = self._payload()
            text = json.dumps(payload)
            self.assertEqual(payload['vote']['step'], step)
            self.assertFalse(payload['vote']['rows'])
            self.assertNotIn('"votes"', text)
            if step in ('finalists', 'spotlight'):
                names = [f['name'] for f in payload['vote']['finalists']]
                self.assertEqual(names, sorted(names), "alphabetical, no scores")
                self.assertEqual(set(payload['vote']['finalists'][0]),
                                 {'id', 'name', 'first', 'last', 'department', 'photo', 'crop', 'number', 'blurb'})
            else:
                self.assertNotIn('Zara', text, "%s gives no hint of the winner" % step)
            if step == 'third':
                self.assertEqual(payload['vote']['place']['name'], 'Guest 2')
                self.assertFalse(payload['vote']['place']['pct'])
                self.assertEqual([p['place'] for p in payload['vote']['podium']], [3])
            if step == 'second':
                self.assertEqual([p['place'] for p in payload['vote']['podium']], [3, 2])
            while self._payload()['vote']['step'] == step:
                self.ev.ilri_present_action('next', 'vote', category.id)
        payload = self._payload()
        self.assertEqual(payload['vote']['place']['name'], 'Zara Topvote')
        self.assertEqual((payload['vote']['place']['ticket'], payload['vote']['place']['pct']),
                         ('%04d' % self.winner.id, 50))
        # the screen page itself carries no more than the payload
        slug, key = re.match(r'/event/([^/]+)/screen\?key=(.+)', self.ev._ilri_screen_url()).groups()
        self.ev.ilri_present_action('back', 'vote', category.id)
        self.assertNotIn('Zara', self.url_open('/event/%s/screen?key=%s' % (slug, key)).text)

    def test_places_skip_when_too_few_voted(self):
        category = self._category(self.inside[:3])
        self.ev.ilri_vote_action(category.id, 'open')
        self._cast(category, [(self.voters[0], self.inside[0]), (self.voters[1], self.inside[1])])
        self.ev.ilri_vote_action(category.id, 'close')
        state = self.ev.ilri_present_action('present', 'vote', category.id)
        self.assertEqual([s['key'] for s in state['item']['steps']], ['title', 'finalists', 'spotlight', 'second', 'winner', 'results'])

    def test_one_presenter_at_a_time(self):
        category = self._presented_category()
        self.ev.ilri_vote_action(category.id, 'close')
        self.ev.ilri_present_action('present', 'vote', category.id)
        other = self.event.with_user(self.manager2)
        state = other.ilri_present_state('vote', category.id)
        self.assertEqual((state['control']['mine'], state['control']['holder']), (False, self.manager.name))
        with self.assertRaisesRegex(UserError, 'is presenting'):
            other.ilri_present_action('next', 'vote', category.id)
        self.assertEqual(self._payload()['vote']['step'], 'title')
        state = other.ilri_present_action('take', 'vote', category.id)
        self.assertEqual((state['control']['mine'], state['control']['holder']), (True, 'Second Manager'))
        other.ilri_present_action('next', 'vote', category.id)
        self.assertEqual(self._payload()['vote']['step'], 'finalists')
        self.assertFalse(self.ev.ilri_present_state('vote', category.id)['control']['mine'])
        # the holder stopped polling for 20 s: the others are asked to take over (never silently)
        self.event.sudo().ilri_presenter_seen = fields.Datetime.now() - timedelta(seconds=21)
        control = self.ev.ilri_present_state('vote', category.id)['control']
        self.assertEqual((control['mine'], control['disconnected']), (False, True))
        self.assertTrue(self.ev.ilri_present_action('takeover', 'vote', category.id)['control']['mine'])
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).ilri_present_state()

    def test_raffle_draw_redraw_and_steps(self):
        raffle = self._raffle(2, name='Grand raffle')
        state = self.ev.ilri_present_action('draw', 'raffle', raffle.id)
        first = self._winners(raffle)
        screen = self._payload()
        self.assertEqual((screen['raffle']['step'], screen['raffle']['draw']['name']), ('draw', first.name))
        self.assertTrue(screen['raffle']['names'], "names for the visual shuffle")
        self.assertTrue(state['item']['can_redraw'])
        self.ev.ilri_present_action('next', 'raffle', raffle.id)
        self.assertEqual((self._payload()['raffle']['step'], self._payload()['raffle']['names']), ('winner', []))
        self.ev.ilri_present_action('redraw', 'raffle', raffle.id)
        absent = raffle.draw_ids.filtered(lambda d: d.state == 'absent')
        self.assertEqual(absent.registration_id, first)
        second = self._winners(raffle)
        self.assertNotEqual(second, first, "the absent winner is out of the redraw")
        self.assertNotIn(first, raffle._ilri_pool())
        screen = self._payload()
        self.assertEqual((screen['raffle']['step'], screen['raffle']['draw']['name'], screen['raffle']['draw']['redraw']),
                         ('draw', second.name, True))
        self.ev.ilri_present_action('next', 'raffle', raffle.id)
        state = self.ev.ilri_present_action('next', 'raffle', raffle.id)     # next prize: title card
        self.assertEqual((self._payload()['raffle']['step'], self._payload()['raffle']['prize_index']), ('title', 2))
        self.assertEqual(state['item']['next']['key'], 'draw')
        self.ev.ilri_present_action('next', 'raffle', raffle.id)              # draws prize 2
        self.assertEqual(len(self._winners(raffle)), 2)
        self.ev.ilri_present_action('back', 'raffle', raffle.id)
        self.assertEqual(self._payload()['raffle']['step'], 'title')
        self.assertEqual(len(self._winners(raffle)), 2, "back never draws or undraws")

    def test_title_card_hides_the_winner(self):
        raffle = self._raffle(1, name='Solo raffle')
        self.ev.ilri_present_action('present', 'raffle', raffle.id)
        payload = self._payload()
        self.assertEqual((payload['raffle']['step'], payload['raffle']['draw'], payload['raffle']['names']),
                         ('title', False, []))

    def test_queue_and_displays(self):
        raffle = self._raffle(1, name='Queue raffle')
        open_cat = self._category(self.inside[:2], name='Open one')
        self.ev.ilri_vote_action(open_cat.id, 'open')
        closed_cat = self._category(self.inside[:2], name='Closed one')
        self.ev.ilri_vote_action(closed_cat.id, 'open')
        self.ev.ilri_vote_action(closed_cat.id, 'close')
        queue = self.ev.ilri_present_state()['queue']
        self.assertEqual([(q['kind'], q['action']) for q in queue],
                         [('raffle', 'draw'), ('vote', 'live'), ('vote', 'present'), ('idle', 'idle')])
        self.assertEqual(queue[0]['id'], raffle.id)
        slug, key = re.match(r'/event/([^/]+)/screen\?key=(.+)', self.ev._ilri_screen_url()).groups()
        self.assertEqual(self.ev.ilri_present_state()['displays'], 0)
        self.url_open('/event/%s/screen/state?key=%s&client=abc' % (slug, key))
        self.url_open('/event/%s/screen/state?key=%s&client=abc' % (slug, key))
        self.url_open('/event/%s/screen/state?key=%s&client=def' % (slug, key))
        self.url_open('/event/%s/screen/state?key=%s&client=ghi&preview=1' % (slug, key))
        self.assertEqual(self.ev.ilri_present_state()['displays'], 2, "previews are not displays")

    def test_presenter_page_managers_only(self):
        slug = self.env['ir.http']._slug(self.event)
        self.authenticate('ilri_rv_user', 'ilri_rv_user')
        self.assertNotEqual(self.url_open('/event/%s/present' % slug).status_code, 200)
        self.authenticate('ilri_rv_mgr', 'ilri_rv_mgr')
        page = self.url_open('/event/%s/present' % slug)
        self.assertEqual(page.status_code, 200)
        self.assertIn('id="p_app"', page.text)
        self.assertIn('preview=1', page.text)
        result = self.make_jsonrpc_request('/event/%s/present/state' % slug, {})
        self.assertTrue(result['control']['mine'])
        preview = self.url_open('/event/%s/screen?key=%s&preview=1' % (slug, self.event.ilri_screen_token))
        self.assertEqual(preview.headers.get('X-Frame-Options'), 'SAMEORIGIN')
