"""Raffles, voting and the big screen."""
import json
import re
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import mute_logger

from odoo.addons.ilri_event_voucher.models.raffle import EventRaffle


@tagged('post_install', '-at_install')
class RaffleVoteCase(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Raffle Party', 'date_tz': 'Africa/Nairobi',
            'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=6)})
        Registration = cls.env['event.registration']
        cls.inside = Registration.create([
            {'event_id': cls.event.id, 'name': 'Guest %s' % i, 'email': 'g%s@cgiar.org' % i, 'state': 'open'}
            for i in range(6)])
        cls.inside.write({'state': 'done'})       # checked in
        cls.outside = Registration.create({'event_id': cls.event.id, 'name': 'Late Larry', 'state': 'open'})
        cls.cancelled = Registration.create({'event_id': cls.event.id, 'name': 'Cancelled Carol', 'state': 'open'})
        cls.cancelled.write({'state': 'done'})
        cls.cancelled.write({'state': 'cancel'})
        cls.comp = Registration.create({'event_id': cls.event.id, 'name': 'Comp Chris', 'state': 'open'})
        cls.comp.sudo().write({'is_comp': True, 'state': 'done'})
        cls.manager = new_test_user(cls.env, login='ilri_rv_mgr', groups='base.group_user,event.group_event_manager')
        cls.user = new_test_user(cls.env, login='ilri_rv_user', groups='base.group_user,event.group_event_user')
        cls.desk = new_test_user(cls.env, login='ilri_rv_desk',
                                 groups='base.group_user,event.group_event_registration_desk')

    def _raffle(self, prizes=1, **vals):
        event = self.event.with_user(self.manager)
        data = event.ilri_raffle_save(False, dict({'name': 'Raffle %s' % prizes, 'prizes': [''] * prizes,
                                                   'state': 'ready'}, **vals))
        return self.env['event.raffle'].browse(data['saved_id'])

    def _winners(self, raffle):
        return raffle.draw_ids.filtered(lambda d: d.state == 'winner').registration_id


class TestRaffles(RaffleVoteCase):

    def test_draws_only_eligible(self):
        earlier = self._raffle(1, name='Earlier')
        earlier.with_user(self.manager).action_draw_next()
        earlier_winner = self._winners(earlier)
        raffle = self._raffle(10, name='Big')
        self.assertEqual(len(raffle._ilri_pool()), 5, "6 checked in, minus the earlier winner")
        for _i in range(5):
            raffle.with_user(self.manager).action_draw_next()
        winners = self._winners(raffle)
        self.assertEqual(len(winners), 5)
        self.assertFalse(winners & (self.outside | self.cancelled | self.comp | earlier_winner))
        self.assertEqual(raffle.state, 'live')
        with self.assertRaises(UserError):
            raffle.with_user(self.manager).action_draw_next()  # nobody left
        # comps on request, the not checked-in never
        raffle.with_user(self.manager).write({'include_comps': True})
        raffle.with_user(self.manager).action_draw_next()
        self.assertIn(self.comp, self._winners(raffle))
        raffle.with_user(self.manager).write({'must_be_checked_in': False, 'pool_mode': 'filter', 'pool_domain': '[]'})
        self.assertEqual(raffle._ilri_pool(), self.outside, "not checked in only when the raffle allows it")

    def test_secure_random_on_the_server(self):
        raffle = self._raffle(1)
        with patch('odoo.addons.ilri_event_voucher.models.raffle.secrets.SystemRandom.choice',
                   side_effect=lambda pool: pool[-1]) as choice:
            raffle.with_user(self.manager).action_draw_next()
        choice.assert_called_once()
        self.assertEqual(raffle.state, 'done')
        self.assertEqual(raffle.draw_ids.drawn_by, self.manager)

    def test_redraw_excludes_absent(self):
        raffle = self._raffle(1, pool_mode='selected', selected_ids=self.inside[:2].ids)
        raffle.with_user(self.manager).action_draw_next()
        first = self._winners(raffle)
        raffle.with_user(self.manager).action_redraw()
        second = self._winners(raffle)
        self.assertEqual(len(second), 1)
        self.assertNotEqual(first, second)
        absent = raffle.draw_ids.filtered(lambda d: d.state == 'absent')
        self.assertEqual(absent.registration_id, first, "the absent winner stays in the log")
        self.assertEqual(raffle.draw_ids.filtered(lambda d: d.state == 'winner').redraw_of_id, absent)
        with self.assertRaises(UserError):
            raffle.with_user(self.manager).action_redraw()  # the absent one is not drawn again
        with self.assertRaises(UserError):
            raffle.draw_ids[0].unlink()

    @mute_logger('odoo.sql_db')
    def test_one_prize_never_gets_two_winners(self):
        raffle = self._raffle(1)
        raffle.with_user(self.manager).action_draw_next()
        with self.assertRaises(UserError):
            raffle.with_user(self.manager).action_draw_next()
        # two draws interleaved: the second gets in while the first is choosing; the database refuses the first
        raffle2 = self._raffle(1, name='Race')
        original = EventRaffle._ilri_pool
        state = {'nested': False}

        def racing_pool(self_, params=None):
            pool = original(self_, params)
            if not state['nested'] and self_ == raffle2:
                state['nested'] = True
                self_._ilri_draw_for(self_.prize_ids)  # the other manager's draw lands first
            return pool

        # (no assertRaises: it would roll back the other manager's draw with the failed one)
        refused = None
        with patch.object(EventRaffle, '_ilri_pool', racing_pool):
            try:
                raffle2.with_user(self.manager).action_draw_next()
            except UserError as error:
                refused = error
        self.assertIn('was just drawn', str(refused))
        raffle2.invalidate_recordset()
        self.assertEqual(len(raffle2.draw_ids.filtered(lambda d: d.state == 'winner')), 1)

    def test_reset_needs_typed_name_and_keeps_log(self):
        raffle = self._raffle(2)
        raffle.with_user(self.manager).action_draw_next()
        with self.assertRaises(UserError):
            raffle.with_user(self.manager).action_reset('yes')
        raffle.with_user(self.manager).action_reset(raffle.name.upper())
        self.assertEqual(raffle.draw_ids.mapped('state'), ['void'])
        self.assertEqual((raffle.state, raffle.drawn_count, len(raffle._ilri_pool())), ('ready', 0, 6))

    def test_managers_only(self):
        raffle = self._raffle(1)
        with self.assertRaises(AccessError):
            raffle.with_user(self.user).action_draw_next()
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).ilri_raffle_save(False, {'name': 'Mine'})
        data = self.event.with_user(self.user).ilri_raffles_load(self.event.id)
        self.assertFalse(data['can_edit'])
        self.assertEqual(data['raffles'][0]['pool_count'], 6)
        with self.assertRaises(AccessError):
            self.event.with_user(self.desk).ilri_raffles_load(self.event.id)

    def test_pool_count_for_unsaved_settings(self):
        event = self.event.with_user(self.manager)
        self.assertEqual(event.ilri_raffle_pool_count(False, {}), 6)
        self.assertEqual(event.ilri_raffle_pool_count(False, {'include_comps': True}), 7)
        self.assertEqual(event.ilri_raffle_pool_count(False, {'pool_mode': 'selected', 'selected_ids': self.inside[:3].ids}), 3)
        self.assertEqual(event.ilri_raffle_pool_count(False, {'pool_mode': 'filter', 'must_be_checked_in': False,
                                                              'pool_domain': "[('name', 'ilike', 'Larry')]"}), 1)
        self.assertEqual(event.ilri_raffle_pool_count(False, {'pool_mode': 'filter',
                                                              'pool_domain': "[('no_such_field', '=', 1)]"}), 0)


class TestVoting(RaffleVoteCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.category = cls.env['event.vote.category'].create({
            'event_id': cls.event.id, 'name': 'Best dressed', 'nominee_ids': [(6, 0, cls.inside[:3].ids)]})
        cls.category.action_open()
        cls.voter = cls.inside[0]
        cls.Vote = cls.env['event.vote'].sudo()

    @mute_logger('odoo.sql_db')
    def test_one_vote_per_category(self):
        vote, code = self.Vote._ilri_cast(self.voter, self.category, self.inside[1])
        self.assertTrue(vote)
        self.assertIsNone(code)
        vote, code = self.Vote._ilri_cast(self.voter, self.category, self.inside[2])
        self.assertEqual((vote, code), (None, 'already_voted'))
        self.assertEqual(self.category.vote_count, 1)
        with self.assertRaises(Exception):
            with self.env.cr.savepoint():
                self.Vote.create({'category_id': self.category.id, 'voter_registration_id': self.voter.id,
                                  'nominee_registration_id': self.inside[2].id})
        logs = self.env['event.vote.log'].search([('category_id', '=', self.category.id)])
        self.assertEqual(sorted(logs.mapped('result')), ['accepted', 'already_voted'])

    def test_refusals(self):
        self.assertEqual(self.Vote._ilri_cast(self.voter, self.category, self.voter)[1], 'self_vote')
        self.assertEqual(self.Vote._ilri_cast(self.voter, self.category, self.inside[4])[1], 'bad_nominee')
        self.assertEqual(self.Vote._ilri_cast(self.outside, self.category, self.inside[1])[1], 'not_checked_in')
        self.assertEqual(self.Vote._ilri_cast(self.cancelled, self.category, self.inside[1])[1], 'not_eligible')
        self.event.ilri_vote_allow_comps = False
        self.assertEqual(self.Vote._ilri_cast(self.comp, self.category, self.inside[1])[1], 'comp')
        self.event.ilri_vote_require_checkin = False
        self.assertIsNone(self.Vote._ilri_cast(self.outside, self.category, self.inside[1])[1])

    def test_open_window(self):
        now = fields.Datetime.now()
        self.category.write({'state': 'draft', 'opens_at': now + timedelta(hours=1)})   # scheduled
        self.assertEqual(self.Vote._ilri_cast(self.voter, self.category, self.inside[1])[1], 'not_open')
        self.category.write({'opens_at': now - timedelta(hours=2), 'closes_at': now - timedelta(minutes=1)})
        self.assertEqual(self.Vote._ilri_cast(self.voter, self.category, self.inside[1])[1], 'closed')
        self.category.closes_at = now + timedelta(hours=1)
        self.assertIsNone(self.Vote._ilri_cast(self.voter, self.category, self.inside[1])[1])
        self.category.action_close()
        self.assertEqual(self.Vote._ilri_cast(self.inside[3], self.category, self.inside[1])[1], 'closed')

    def test_any_attendee_mode_and_results(self):
        self.category.write({'nominee_mode': 'any_attendee'})
        self.assertIsNone(self.Vote._ilri_cast(self.voter, self.category, self.inside[5])[1])
        self.assertIsNone(self.Vote._ilri_cast(self.inside[1], self.category, self.inside[5])[1])
        self.assertIsNone(self.Vote._ilri_cast(self.inside[2], self.category, self.inside[4])[1])
        self.assertEqual(self.Vote._ilri_cast(self.inside[3], self.category, self.outside)[1], 'bad_nominee')
        results = self.category._ilri_results()
        self.assertEqual(results['total'], 3)
        self.assertEqual([(r['rank'], r['id'], r['votes'], r['pct']) for r in results['rows']],
                         [(1, self.inside[5].id, 2, 67), (2, self.inside[4].id, 1, 33)])
        data = self.event.with_user(self.manager).ilri_raffles_load(self.event.id)
        self.assertEqual((data['votes'][0]['eligible'], data['votes'][0]['turnout']), (7, 43))

    def test_phone_page_flow(self):
        token = self.voter._ilri_token('admit').token
        status = self.url_open('/v/%s' % token).text
        self.assertIn('href="/vote/%s"' % token, status, "the ticket page offers voting while a category is open")
        page = self.url_open('/vote/%s' % token).text
        self.assertIn('Best <em>dressed</em>', page)
        self.assertIn("You can't vote for yourself.", page)
        self.assertNotIn('data-name="Guest 0"', page, "no button to vote for yourself")
        self.assertIn('data-name="Guest 1"', page)
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)
        response = self.url_open('/vote/%s' % token, data={
            'csrf_token': csrf, 'category_id': self.category.id, 'nominee_id': self.inside[1].id}, allow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn('done=1', response.headers['Location'])
        thanks = self.url_open(response.headers['Location']).text
        self.assertIn('your vote for Best dressed is in', thanks)
        again = self.url_open('/vote/%s' % token, data={
            'csrf_token': csrf, 'category_id': self.category.id, 'nominee_id': self.inside[2].id}, allow_redirects=False)
        self.assertIn('error=already_voted', again.headers['Location'])
        self.assertEqual(self.category.vote_count, 1)
        # not checked in yet; a meal voucher is not a voting ticket
        self.assertIn('Check in at the gate to vote', self.url_open('/vote/%s' % self.outside._ilri_token('admit').token).text)
        self.assertIn('Not a <em>ticket</em>', self.url_open('/vote/%s' % self.voter._ilri_token('meal').token).text)


class TestBigScreen(RaffleVoteCase):

    def test_display_key(self):
        event = self.event.with_user(self.manager)
        url = event._ilri_screen_url()
        slug, key = re.match(r'/event/([^/]+)/screen\?key=(.+)', url).groups()
        self.assertEqual(self.url_open(url).status_code, 200)
        self.assertEqual(self.url_open('/event/%s/screen?key=wrong' % slug).status_code, 403)
        self.assertEqual(self.url_open('/event/%s/screen' % slug).status_code, 403)
        self.assertEqual(self.url_open('/event/%s/screen/state?key=%s' % (slug, key[:-1])).status_code, 403)
        event.ilri_screen_new_key()
        self.assertEqual(self.url_open(url).status_code, 403, "a new link replaces the old one")

    def test_switches_between_idle_raffle_and_results(self):
        event = self.event.with_user(self.manager)
        slug, key = re.match(r'/event/([^/]+)/screen\?key=(.+)', event._ilri_screen_url()).groups()

        def state():
            return json.loads(self.url_open('/event/%s/screen/state?key=%s' % (slug, key)).text)

        self.assertEqual(state()['kind'], 'idle')
        raffle = self._raffle(2, name='Grand raffle')
        event.ilri_screen_show('raffle:%s' % raffle.id)
        data = state()
        self.assertEqual((data['kind'], data['raffle']['prize_index'], data['raffle']['draw']), ('raffle', 1, False))
        raffle.with_user(self.manager).action_draw_next()
        data = state()
        winner = self._winners(raffle)
        self.assertEqual(data['raffle']['draw']['name'], winner.name)
        self.assertEqual(data['raffle']['draw']['ticket'], '%04d' % winner.id)
        self.assertNotIn(winner.name, data['raffle']['names'], "the shuffle shows the pool")
        category = self.env['event.vote.category'].create({
            'event_id': self.event.id, 'name': 'Best dancer', 'nominee_ids': [(6, 0, self.inside[:2].ids)]})
        category.action_open()
        self.env['event.vote'].sudo()._ilri_cast(self.inside[2], category, self.inside[0])
        event.ilri_screen_show('vote:%s' % category.id)
        data = state()
        self.assertEqual((data['kind'], data['live'], data['vote']['title'], data['vote']['accent']),
                         ('vote', True, 'Best', 'dancer'))
        self.assertEqual(data['vote']['rows'][0]['votes'], 1)
        event.ilri_vote_action(category.id, 'close')
        data = state()
        self.assertEqual((data['vote']['rows'], data['live']), ([], False), "closed: standings wait for the presenter")
        event.ilri_present_action('present', 'vote', category.id)
        for _step in range(6):
            event.ilri_present_action('next', 'vote', category.id)
        self.assertTrue(state()['vote']['presented'])
        self.assertEqual(category.state, 'presented')
        event.ilri_screen_show('idle')
        self.assertEqual(state()['kind'], 'idle')
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).ilri_screen_show('idle')

    def test_exports(self):
        raffle = self._raffle(1)
        raffle.with_user(self.manager).action_draw_next()
        self.authenticate('ilri_rv_user', 'ilri_rv_user')
        for kind in ('raffles', 'votes'):
            response = self.url_open('/ilri_voucher/raffle_export/%s/%s' % (self.event.id, kind))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content[:2], b'PK', "an xlsx file")
