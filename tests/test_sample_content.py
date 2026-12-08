"""Sample content: loading fills every big screen scene, the presenter can run it, erasing removes the
sample records and nothing else, and sample attendees never win a real raffle."""
from odoo.exceptions import AccessError
from odoo.tests import tagged

from odoo.addons.ilri_event_voucher.models.screen_sample import SAMPLE_MODELS, SAMPLE_DOMAIN
from odoo.addons.ilri_event_voucher.tests.test_big_screen import BigScreenCase


@tagged('post_install', '-at_install')
class TestSampleContent(BigScreenCase):

    def load(self):
        self.event.with_user(self.manager).action_ilri_sample_load()

    def sample(self, model):
        return self.env[model].sudo().search([('event_id', '=', self.event.id), ('ilri_sample', '=', True)])

    def test_load_fills_every_model(self):
        self.load()
        for model in SAMPLE_MODELS:
            self.assertTrue(self.sample(model), "%s has sample records" % model)
        regs = self.sample('event.registration')
        self.assertEqual(len(regs), 24)
        self.assertTrue(all(r.email.endswith('@' + SAMPLE_DOMAIN) and r.state == 'done' for r in regs))
        category = self.sample('event.vote.category')
        self.assertEqual(category.state, 'closed')
        self.assertEqual(len(category.vote_ids), 20)
        self.assertEqual(len(category.nominee_line_ids.filtered('has_photo')), 3, "one nominee shows initials")
        honorees = self.sample('event.service.honoree')
        self.assertEqual(len(honorees.filtered('is_top_honoree')), 1)
        self.assertTrue(all(honorees.mapped('consent_to_display')))
        self.assertGreater(self.event.ilri_sample_count, 24)

    def test_scenes_have_content(self):
        self.load()
        for scene in ('programme', 'photos', 'thanks', 'greetings', 'cultures', 'poll', 'milestones', 'prizes',
                      'spotlight'):
            data = self.payload(scene)
            self.assertEqual(data['scene'], scene, "%s shows (not skipped for lack of content)" % scene)

    def test_presenter_runs_the_sample_vote_and_awards(self):
        self.load()
        category = self.sample('event.vote.category')
        queue = self.ev.ilri_present_state()['queue']
        self.assertTrue(any(q['kind'] == 'vote' and q['id'] == category.id for q in queue))
        self.assertTrue(any(q['kind'] == 'service' for q in queue))
        self.ev.ilri_present_action('present', 'vote', category.id)
        self.assertEqual(self.event._ilri_screen_parse()['id'], category.id)

    def test_reload_replaces_instead_of_doubling(self):
        self.load()
        count = self.event.ilri_sample_count
        self.load()
        self.event.invalidate_recordset(['ilri_sample_count'])
        self.assertEqual(self.event.ilri_sample_count, count)

    def test_erase_keeps_real_content(self):
        real_item = self.env['event.programme.item'].sudo().create(
            {'event_id': self.event.id, 'name': 'Real dinner', 'time_start': 19})
        real_post = self.post('message', 'A real thank-you')
        real_tier = self.env['event.service.tier'].with_user(self.manager).create(
            {'event_id': self.event.id, 'name': '5 years', 'years': 5})
        real_category = self._category(self.inside[:2])
        regs_before = self.env['event.registration'].search_count([('event_id', '=', self.event.id)])
        self.load()
        self.event.with_user(self.manager).action_ilri_sample_erase()
        self.event.invalidate_recordset(['ilri_sample_count'])
        self.assertEqual(self.event.ilri_sample_count, 0)
        for model in SAMPLE_MODELS:
            self.assertFalse(self.sample(model))
        self.assertTrue(real_item.exists() and real_post.exists() and real_tier.exists() and real_category.exists())
        self.assertEqual(self.env['event.registration'].search_count([('event_id', '=', self.event.id)]), regs_before)
        self.assertFalse(self.env['event.vote'].sudo().search_count([('event_id', '=', self.event.id)]))

    def test_erase_takes_the_screen_off_sample_items(self):
        self.load()
        category = self.sample('event.vote.category')
        self.ev.ilri_present_action('present', 'vote', category.id)
        self.event.with_user(self.manager).action_ilri_sample_erase()
        self.assertEqual(self.event._ilri_screen_parse()['kind'], 'idle')
        self.assertTrue(self.event.sudo()._ilri_screen_payload())

    def test_sample_attendees_never_win_real_raffles(self):
        self.load()
        regs = self.sample('event.registration')
        real = self.env['event.raffle'].with_user(self.manager).create(
            {'event_id': self.event.id, 'name': 'Real raffle', 'include_comps': True})
        self.assertFalse(real._ilri_pool() & regs)
        self.assertTrue(real._ilri_pool())
        sample_raffle = self.sample('event.raffle')
        self.assertEqual(sample_raffle._ilri_pool(), regs)
        # the editor's count of a new raffle leaves them out too
        count = self.ev.ilri_raffle_pool_count(False, {})
        self.assertEqual(count, len(real._ilri_pool(dict(include_comps=False))))

    def test_erase_removes_sample_draws(self):
        self.load()
        raffle = self.sample('event.raffle')
        self.ev.ilri_raffle_action(raffle.id, 'draw')
        self.assertTrue(raffle.draw_ids)
        self.event.with_user(self.manager).action_ilri_sample_erase()
        self.assertFalse(raffle.exists())

    def test_loads_next_to_real_content(self):
        """An event with its own top honoree keeps it: the sample adds none."""
        tier = self.env['event.service.tier'].with_user(self.manager).create(
            {'event_id': self.event.id, 'name': '30 years', 'years': 30})
        top = self.env['event.service.honoree'].with_user(self.manager).create(
            {'tier_id': tier.id, 'name': 'Real Top', 'is_top_honoree': True, 'consent_to_display': True})
        self.load()
        self.assertFalse(self.sample('event.service.honoree').filtered('is_top_honoree'))
        self.assertTrue(top.is_top_honoree)

    def test_managers_only(self):
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).action_ilri_sample_load()
        self.load()
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).action_ilri_sample_erase()
