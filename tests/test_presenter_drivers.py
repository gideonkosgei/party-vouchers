"""The presenter's rundown and its drivers: one driving session across devices, followers' commands refused,
handover by offer, request, segment owner and emergency (all logged), the disconnected prompt, Next with
its two-tap confirmation, Back without side effects, Freeze, Announce and back, Undo, Skip and Go to."""
import json
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.ilri_event_voucher.tests.test_big_screen import BigScreenCase

A, B, C = 'laptop-aaaa1111', 'phone-bbbb2222', 'tablet-cccc3333'


@tagged('post_install', '-at_install')
class TestPresenterDrivers(BigScreenCase):

    def state(self, session, user=None):
        return self.event.with_user(user or self.manager).ilri_present_state(session=session, device='Test')

    def act(self, session, action, user=None, **kw):
        return self.event.with_user(user or self.manager).ilri_present_action(action, session=session, **kw)

    def log(self):
        return [(l.kind, l.from_user_id.name or '', l.to_user_id.name) for l in
                self.event.ilri_presenter_log_ids.sorted('id')]

    def stale(self, seconds):
        self.event.sudo().ilri_presenter_seen = fields.Datetime.now() - timedelta(seconds=seconds)

    # ------------------------------------------------------------ drivers

    def test_one_driver_across_three_devices(self):
        self.assertTrue(self.state(A)['control']['mine'], "the first presenter drives")
        b = self.state(B)                        # the same manager on a phone follows
        c = self.state(C, self.manager2)
        self.assertEqual((b['control']['role'], c['control']['role']), ('following', 'following'))
        self.assertEqual(c['control']['driver']['name'], self.manager.name)
        people = self.state(A)['people']
        self.assertEqual(len(people), 3)
        self.assertEqual([p['role'] for p in people], ['driving', 'following', 'following'])
        self.assertEqual(sum(p['me'] for p in people), 1)
        self.assertEqual(self.log(), [('claim', '', self.manager.name)])

    def test_follower_commands_are_refused(self):
        self.state(A)
        self.state(C, self.manager2)
        for user, session in ((self.manager2, C), (self.manager, B)):
            for action in ('step_next', 'step_back', 'blank', 'freeze', 'photo_loop', 'segment_skip'):
                with self.assertRaisesRegex(UserError, 'is presenting'):
                    self.act(session, action, user)
            with self.assertRaisesRegex(UserError, 'is presenting'):
                self.event.with_user(user).ilri_present_action('show', value={'scene': 'thanks'}, session=session)
        self.assertEqual(self.event.sudo()._ilri_screen_parse()['kind'], 'idle')
        # rundown notes and approvals are for any manager
        segment = self.event.ilri_rundown_ids[:1]
        self.act(C, 'segment_notes', self.manager2, record_id=segment.id, value={'notes': 'Mic check'})
        self.assertEqual(segment.mc_notes, 'Mic check')
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).ilri_present_state(session='user-tab-0001')

    def test_handover_by_offer(self):
        self.state(A)
        self.state(C, self.manager2)
        self.act(A, 'handover_offer', value={'to': C})
        incoming = self.state(C, self.manager2)['handover']
        self.assertTrue(incoming['incoming'])
        self.assertEqual((incoming['kind'], incoming['from_name']), ('offer', self.manager.name))
        self.assertFalse(self.state(C, self.manager2)['control']['mine'], "nothing changes before Accept")
        with self.assertRaises(UserError):
            self.act(B, 'handover_accept')       # not offered to this session
        self.act(C, 'handover_accept', self.manager2)
        self.assertTrue(self.state(C, self.manager2)['control']['mine'])
        a = self.state(A)
        self.assertFalse(a['control']['mine'])
        self.assertIn('presenting now', a['notice'])
        self.assertEqual(self.log()[-1], ('offer', self.manager.name, self.manager2.name))
        # a declined offer changes nothing
        self.act(C, 'handover_offer', self.manager2, value={'to': A})
        self.act(A, 'handover_decline')
        self.assertTrue(self.state(C, self.manager2)['control']['mine'])
        self.assertEqual(self.log()[-1][0], 'declined')

    def test_handover_by_request(self):
        self.state(A)
        self.act(C, 'ask', self.manager2)
        request = self.state(A)['handover']
        self.assertEqual((request['kind'], request['from_name'], request['incoming']), ('ask', self.manager2.name, True))
        self.act(A, 'deny')
        self.assertIn('not now', self.state(C, self.manager2)['notice'])
        self.act(C, 'ask', self.manager2)
        with self.assertRaises(UserError):
            self.act(C, 'allow', self.manager2)  # only the driver allows
        self.act(A, 'allow')
        self.assertTrue(self.state(C, self.manager2)['control']['mine'])
        self.assertEqual([k for k, _f, _t in self.log()], ['claim', 'denied', 'ask'])

    def test_handover_to_the_segment_owner(self):
        self.state(A)
        self.state(C, self.manager2)
        segments = self.event.ilri_rundown_ids.sorted('sequence')
        segments[0].presenter_user_id = self.manager2
        owner = self.state(A)['owner_handover']
        self.assertEqual((owner['name'], owner['segment']), (self.manager2.name, segments[0].id))
        self.act(A, 'handover_owner', value={'segment': segments[0].id})
        offer = self.state(C, self.manager2)['handover']
        self.assertEqual((offer['kind'], offer['segment_title']), ('owner', segments[0].title))
        self.act(C, 'handover_accept', self.manager2)
        log = self.event.ilri_presenter_log_ids.sorted('id')[-1]
        self.assertEqual((log.kind, log.segment_id), ('owner', segments[0]))
        self.assertFalse(self.state(C, self.manager2)['owner_handover'], "the owner drives: no button")

    def test_emergency_takeover_is_logged_and_told(self):
        self.state(A)
        with self.assertRaisesRegex(UserError, 'Confirm'):
            self.act(C, 'emergency', self.manager2)
        self.act(C, 'emergency', self.manager2, value={'confirm': True})
        self.assertTrue(self.state(C, self.manager2)['control']['mine'])
        a = self.state(A)
        self.assertEqual(a['control']['role'], 'following')
        self.assertIn('took over', a['notice'])
        self.assertEqual(self.log()[-1], ('emergency', self.manager.name, self.manager2.name))
        self.act(A, 'notice_ok')
        self.assertFalse(self.state(A)['notice'])

    def test_disconnected_driver(self):
        self.state(A)
        c = self.state(C, self.manager2)
        self.assertFalse(c['control']['disconnected'])
        with self.assertRaisesRegex(UserError, 'still connected'):
            self.act(C, 'takeover', self.manager2)
        self.stale(21)
        c = self.state(C, self.manager2)
        self.assertTrue(c['control']['disconnected'], "Presenter disconnected · Take over")
        self.assertFalse(c['control']['mine'], "no silent takeover")
        self.act(C, 'takeover', self.manager2)
        self.assertTrue(self.state(C, self.manager2)['control']['mine'])
        self.assertEqual(self.log()[-1], ('takeover', self.manager.name, self.manager2.name))
        self.assertIn('disconnected', self.state(A)['notice'])
        # a driver gone for ten minutes: the next presenter page drives
        self.stale(601)
        self.assertTrue(self.state(A)['control']['mine'])

    # ------------------------------------------------------------ the rundown

    def rundown(self):
        return {r['title']: r for r in self.state(A)['rundown']}

    def test_default_rundown(self):
        category = self._presented_category()
        raffle = self._raffle(2, name='Grand raffle')
        self.event.ilri_rundown_made = False
        self.event.ilri_rundown_ids.unlink()
        rows = self.state(A)['rundown']
        types = [r['type'] for r in rows]
        self.assertEqual(types[0], 'scene_loop')
        self.assertIn('vote_category', types)
        self.assertIn('raffle', types)
        self.assertEqual(types[-2:], ['winners', 'scene_loop'])
        self.assertTrue(all(types[i] == 'scene_loop' for i in range(0, len(types), 2)), "loops between segments")
        vote = next(r for r in rows if r['type'] == 'vote_category')
        self.assertEqual(vote['category_id'], category.id)
        raffle_row = next(r for r in rows if r['type'] == 'raffle')
        self.assertEqual((raffle_row['raffle_id'], raffle_row['summary']), (raffle.id, '2 prizes'))
        # made once: an emptied rundown stays empty until reset
        self.event.ilri_rundown_ids.unlink()
        self.assertEqual(self.state(A)['rundown'], [])
        with self.assertRaisesRegex(UserError, 'Confirm'):
            self.act(A, 'rundown_reset')
        self.act(A, 'rundown_reset', value={'confirm': True})
        self.assertTrue(self.state(A)['rundown'])

    def vote_rundown(self):
        """Welcome loop · the category · Welcome loop (voting is still draft)."""
        category = self._category(self.inside[:3] | self.winner)
        self.event.ilri_rundown_ids.unlink()
        Segment = self.env['event.rundown.segment'].with_user(self.manager)
        loop = Segment.create({'event_id': self.event.id, 'sequence': 10, 'title': 'Welcome loop', 'type': 'scene_loop',
                               'scenes': 'idle,photos'})
        vote = Segment.create({'event_id': self.event.id, 'sequence': 20, 'title': 'Best dressed',
                               'type': 'vote_category', 'category_id': category.id, 'mc_notes': 'Smile'})
        after = Segment.create({'event_id': self.event.id, 'sequence': 30, 'title': 'Dinner', 'type': 'title_card',
                                'line': 'Buffet open'})
        self.state(A)
        return category, loop, vote, after

    def test_next_steps_through_the_rundown_with_confirmation(self):
        category, loop, vote, after = self.vote_rundown()
        nxt = self.state(A)['next']
        self.assertEqual((nxt['action'], nxt['confirm']), ('segment', False))
        self.assertEqual(nxt['label'], 'Welcome loop', "a loop: its title; the scenes in the detail")
        self.assertIn('Photo', nxt['detail'])
        self.act(A, 'step_next')
        self.assertEqual(self.event.ilri_live_segment_id, loop)
        self.assertEqual(self.event._ilri_screen_now()['kind'], 'idle')
        nxt = self.state(A)['next']
        self.assertTrue(nxt['label'].startswith('Best dressed · Voting begins'))
        self.assertTrue(nxt['confirm'], "opening voting needs a second tap")
        self.assertIn('This opens voting', nxt['effect'])
        with self.assertRaisesRegex(UserError, 'Confirm'):
            self.act(A, 'step_next')
        self.assertEqual(category._ilri_phase(), 'draft', "nothing happened on the first tap")
        self.act(A, 'step_next', confirm=True)
        self.assertEqual(category._ilri_phase(), 'open')
        self.assertEqual(loop.state, 'done')
        state = self.state(A)
        self.assertEqual(state['live_segment'], vote.id)
        self.assertEqual(state['context']['kind'], 'vote')
        row = self.rundown()['Best dressed']
        self.assertEqual(row['summary'].split(' · ')[0], 'Step 1 of 8')
        self.assertEqual(row['notes'], 'Smile')
        self.assertEqual(state['next']['label'], 'Close voting')
        self.assertIn('closes voting', state['next']['effect'])
        self.assertFalse(state['undo'], "no undo after a step with a side effect")
        v = self.voters
        self._cast(category, [(v[0], self.winner), (v[1], self.winner), (v[2], self.inside[1])])
        self.act(A, 'step_next', confirm=True)
        self.assertEqual(category._ilri_phase(), 'closed')
        self.assertEqual(self.payload()['vote']['step'], 'title')
        # Back never repeats a side effect: back to live results keeps voting closed
        self.act(A, 'step_back')
        self.assertEqual((category._ilri_phase(), self.payload()['vote']['step']), ('closed', 'live'))
        self.act(A, 'step_next')                 # the title card again; voting stays closed
        self.assertEqual(self.state(A)['next']['label'], 'Meet the nominees')
        self.act(A, 'step_next')
        self.assertEqual(self.state(A)['next']['label'], 'Skip to all nominees', "Next first finishes the entrance")
        self.act(A, 'step_next')
        self.assertEqual(self.state(A)['next']['label'], 'Nominee spotlight')

    def test_freeze_blocks_next(self):
        _category, loop, _vote, _after = self.vote_rundown()
        self.act(A, 'step_next')
        self.act(A, 'freeze')
        state = self.state(A)
        self.assertTrue(state['frozen'])
        self.assertTrue(state['next']['disabled'])
        self.assertTrue(self.event.ilri_screen_paused, "the rotation holds")
        for action in ('step_next', 'step_back', 'segment_skip'):
            with self.assertRaisesRegex(UserError, 'frozen'):
                self.act(A, action)
        self.act(A, 'unfreeze')
        self.assertFalse(self.event.ilri_screen_paused)
        self.act(A, 'step_next', confirm=True)
        self.assertNotEqual(self.event.ilri_live_segment_id, loop)

    def test_announce_and_back_to_where_we_were(self):
        _category, _loop, _vote, after = self.vote_rundown()
        self.event.ilri_rundown_ids.filtered(lambda s: s != after).write({'state': 'done'})
        self.act(A, 'step_next')                 # Dinner card
        self.assertEqual(self.payload()['announce']['title'], 'Dinner')
        self.act(A, 'announce', value={'title': 'Taxi for Jo', 'line': 'At the gate'})
        self.act(A, 'blank')
        state = self.state(A)
        self.assertTrue(state['back'])
        self.assertTrue(state['next']['label'].startswith('Back to'))
        self.act(A, 'back_to')
        payload = self.payload()
        self.assertEqual((payload['kind'], payload['announce']['title'], payload['announce']['line']),
                         ('announce', 'Dinner', 'Buffet open'), "the card as it was, before both interruptions")
        self.assertFalse(self.state(A)['back'])
        # the photo loop is an interruption too
        self.act(A, 'photo_loop')
        self.assertEqual(self.event._ilri_screen_now()['scene'], 'photos')
        self.act(A, 'back_to')
        self.assertEqual(self.payload()['announce']['title'], 'Dinner')

    def test_undo_restart_skip_and_go_to(self):
        _category, loop, vote, after = self.vote_rundown()
        self.act(A, 'step_next')
        undo = self.state(A)['undo']
        self.assertTrue(undo and undo['seconds'] <= 10)
        self.act(A, 'undo')
        self.assertFalse(self.event.ilri_live_segment_id)
        self.assertEqual(loop.state, 'pending')
        # undo lasts ten seconds
        self.act(A, 'step_next')
        data = json.loads(self.event.ilri_undo)
        self.event.ilri_undo = json.dumps(dict(data, at=data['at'] - 11))
        self.assertFalse(self.state(A)['undo'])
        with self.assertRaises(UserError):
            self.act(A, 'undo')
        self.act(A, 'step_restart')
        self.assertEqual(self.event.ilri_live_segment_id, loop)
        # Skip: the loop is done, the vote is skipped; Next starts the card
        self.act(A, 'segment_skip')
        self.assertEqual(self.event.ilri_live_segment_id, vote)
        self.act(A, 'segment_skip')
        self.assertEqual((loop.state, vote.state), ('done', 'skipped'))
        self.assertEqual(self.event.ilri_live_segment_id, after)
        self.act(A, 'step_next')
        self.assertEqual(self.payload()['announce']['title'], 'Dinner')
        # Go to this segment: the loop again
        self.act(A, 'segment_go', record_id=loop.id)
        self.assertEqual((loop.state, after.state), ('live', 'done'))
        self.assertEqual(self.event._ilri_screen_now()['kind'], 'idle')

    def test_raffle_segment(self):
        raffle = self._raffle(2, name='Grand raffle')
        self.event.ilri_rundown_ids.unlink()
        segment = self.env['event.rundown.segment'].with_user(self.manager).create(
            {'event_id': self.event.id, 'title': 'Grand raffle', 'type': 'raffle', 'raffle_id': raffle.id})
        self.act(A, 'step_next')
        self.assertEqual(self.payload()['raffle']['step'], 'title')
        nxt = self.state(A)['next']
        self.assertEqual((nxt['confirm'], nxt['verb'], nxt['effect']), (True, 'draw', 'Draws the winner now'))
        self.act(A, 'step_next', confirm=True)
        self.assertEqual(len(raffle.draw_ids), 1)
        context = self.state(A)['context']
        self.assertEqual((context['index'], context['count'], context['can_redraw']), (1, 2, True))
        with self.assertRaisesRegex(UserError, 'Confirm'):
            self.act(A, 'raffle_redraw')
        self.act(A, 'raffle_redraw', confirm=True)
        self.assertEqual(len(raffle.draw_ids), 2)
        self.act(A, 'step_next')
        self.assertEqual(self.payload()['raffle']['step'], 'winner')
        self.act(A, 'step_back')
        self.act(A, 'step_back')
        self.assertEqual(len(raffle.draw_ids), 2, "Back never draws")
        self.assertEqual(self.rundown()['Grand raffle']['summary'].split(' · ')[0], 'Step 1 of 6')
        self.assertEqual(segment.state, 'live')
        # jump to any step of the live segment: prize 2's draw step, not yet drawn, shows its title card
        self.act(A, 'step_jump', value={'index': 4})
        self.assertEqual(len(raffle.draw_ids), 2, "a jump never draws")
        self.assertEqual(self.payload()['raffle']['step'], 'title')
        self.act(A, 'step_jump', value={'index': 2})
        self.assertEqual(self.payload()['raffle']['step'], 'winner')
        self.act(A, 'freeze')
        with self.assertRaisesRegex(UserError, 'frozen'):
            self.act(A, 'step_jump', value={'index': 0})

    def test_editing_the_rundown(self):
        rows = self.state(A)['rundown']
        self.act(C, 'segment_save', self.manager2, value={'title': 'Speeches', 'type': 'title_card', 'line': 'DG',
                                                          'planned_time': 20.5, 'presenter_user_id': self.manager2.id})
        rows = self.state(A)['rundown']
        added = rows[-1]
        self.assertEqual((added['title'], added['time'], added['owner']['initials']), ('Speeches', '20:30', 'SM'))
        ids = [r['id'] for r in rows]
        self.act(A, 'segment_order', value={'ids': [ids[-1]] + ids[:-1]})
        self.assertEqual(self.state(A)['rundown'][0]['title'], 'Speeches')
        self.act(A, 'segment_delete', record_id=added['id'])
        self.assertNotIn('Speeches', [r['title'] for r in self.state(A)['rundown']])
        with self.assertRaises(AccessError):
            self.env['event.rundown.segment'].with_user(self.user).create(
                {'event_id': self.event.id, 'title': 'X', 'type': 'title_card'})

    def test_show_menu_rundown_and_log(self):
        self.event.with_user(self.manager)._ilri_remember()
        Event = self.env['event.event'].with_user(self.manager)
        action = Event._ilri_show('rundown')
        self.assertEqual((action['res_model'], action['domain']), ('event.rundown.segment', [('event_id', '=', self.event.id)]))
        self.assertTrue(self.event.ilri_rundown_ids, "the default rundown is made the first time")
        self.state(A)
        self.act(C, 'emergency', self.manager2, value={'confirm': True})
        log = Event._ilri_show('presenter_log')
        self.assertEqual(self.env['ilri.presenter.log'].with_user(self.manager).search_count(log['domain']), 2)
        self.event.with_user(self.user)._ilri_remember()
        with self.assertRaises(AccessError):
            self.env['event.event'].with_user(self.user)._ilri_show('rundown')
