"""The big screen: scenes, rotation, reveals, attendee contributions, approval, the presenter's control."""
import base64
import io
import json
import re
from datetime import timedelta

from PIL import Image

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.ilri_event_voucher.controllers import scanner_pin
from odoo.addons.ilri_event_voucher.models.screen_scenes import SCENE_KEYS
from odoo.addons.ilri_event_voucher.tests.test_day_of import DayOfCase


def jpeg(size=(2400, 1600), exif=None, color=(180, 90, 40)):
    out = io.BytesIO()
    image = Image.new('RGB', size, color)
    if exif is not None:
        image.save(out, 'JPEG', exif=exif)
    else:
        image.save(out, 'JPEG')
    return out.getvalue()


def gps_exif():
    exif = Image.Exif()
    exif[0x010F] = 'PhoneMaker'                     # Make
    exif[0x8825] = {1: 'S', 2: (1.0, 16.0, 30.0), 3: 'E', 4: (36.0, 43.0, 10.0)}   # GPSInfo: Nairobi
    return exif


class BigScreenCase(DayOfCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.event.write({'ilri_share_photos': True, 'ilri_share_messages': True, 'ilri_share_cultures': True,
                         'ilri_share_polls': True})
        cls.slug = cls.env['ir.http']._slug(cls.event)
        cls.attendee = cls.inside[0]

    def setUp(self):
        super().setUp()
        scanner_pin._calls.clear()
        self.key = self.event.sudo()._ilri_screen_key()
        self.token = self.attendee._ilri_token('admit').token

    def _presented_category(self):
        """4 nominees; Zara 3 votes, Guest 1 2 votes, Guest 2 1 vote, Guest 0 none (voting still open)."""
        category = self._category(self.inside[:3] | self.winner)
        self.ev.ilri_vote_action(category.id, 'open')
        v = self.voters
        self._cast(category, [(v[0], self.winner), (v[1], self.winner), (v[2], self.winner),
                              (v[3], self.inside[1]), (v[4], self.inside[1]), (v[5], self.inside[2])])
        return category

    def payload(self, scene=None, now=None):
        if scene:
            self.event.sudo()._ilri_screen_show_scene(scene)
        return self.event.sudo()._ilri_screen_payload()

    def post(self, kind, text=None, state='approved', registration=None, **vals):
        values = {'event_id': self.event.id, 'registration_id': (registration or self.attendee).id, 'kind': kind,
                  'state': state, 'text': text}
        if kind == 'photo':
            values['image'] = base64.b64encode(jpeg((300, 200)))
        values.update(vals)
        return self.env['event.screen.post'].sudo().create(values)

    def csrf(self, path):
        page = self.url_open(path).text
        return re.search(r'name="csrf_token" value="([^"]+)"', page).group(1)

    def share(self, kind, data=None, files=None):
        path = '/v/%s/share/%s' % (self.token, kind)
        data = dict(data or {}, csrf_token=self.csrf(path))
        return self.url_open(path, data=data, files=files, allow_redirects=False)


@tagged('post_install', '-at_install')
class TestScenes(BigScreenCase):

    def _fill(self, count):
        """count items of every kind of content (0, 1 or many)."""
        event = self.event.sudo()
        for i in range(count):
            reg = self.inside[i % len(self.inside)]
            self.post('photo', 'Photo %s' % i, registration=reg)
            self.post('message', 'Thanks number %s' % i, registration=reg)
            self.post('culture', 'Culture %s' % (i % 4), registration=reg)
            self.env['event.programme.item'].create({'event_id': event.id, 'time_start': i % 24, 'time_end': i % 24 + .5,
                                                     'name': 'Item %s' % i})
            self.env['event.screen.greeting'].create({'event_id': event.id, 'word': 'Karibu%s' % i, 'language': 'Swahili'})
            self.env['event.screen.milestone'].create({'event_id': event.id, 'month': 'May', 'name': 'Milestone %s' % i})
            self.env['event.screen.spotlight'].create({'event_id': event.id, 'name': 'Colleague %s' % i,
                                                       'years_at_ilri': 10 + i, 'colleague_approved': True})
        if count:
            poll = self.env['event.poll'].create({'event_id': event.id, 'question': 'Best dish of the year?', 'option_ids': [
                (0, 0, {'name': 'Pilau'}), (0, 0, {'name': 'Ugali'})]})
            poll.action_open()
            raffle = self._raffle(count, name='Grand raffle')
            raffle.sudo().draw_at = fields.Datetime.now() + timedelta(minutes=10)

    def _payloads(self):
        payloads = []
        for scene in SCENE_KEYS:
            data = self.payload(scene)
            self.assertEqual(data['scene'], scene)
            payloads.append(data)
        self.event.sudo().write({'ilri_screen_announce_title': 'Dinner is served', 'ilri_screen_announce_line': 'Buffet'})
        self.event.sudo()._ilri_screen_set('announce')
        payloads.append(self.payload())
        self.event.sudo()._ilri_screen_set('blank')
        payloads.append(self.payload())
        return payloads

    def test_every_scene_with_zero_one_and_many_items(self):
        rendered = []
        for count, label in ((0, 'none'), (1, 'one'), (12, 'many')):
            self.env['event.screen.post'].sudo().search([('event_id', '=', self.event.id)]).unlink()
            for model in ('event.programme.item', 'event.screen.greeting', 'event.screen.milestone',
                          'event.screen.spotlight', 'event.poll'):
                self.env[model].sudo().search([('event_id', '=', self.event.id)]).unlink()
            self.event.sudo().ilri_raffle_ids.filtered(lambda r: not r.draw_ids).unlink()
            self._fill(count)
            payloads = self._payloads()
            photos = payloads[SCENE_KEYS.index('photos')]['photos']['photos']
            self.assertEqual(len(photos), count, label)
            self.assertEqual(len(payloads[SCENE_KEYS.index('thanks')]['thanks']['messages']), count, label)
            self.assertEqual(len(payloads[SCENE_KEYS.index('greetings')]['greetings']['greetings']), count, label)
            self.assertEqual(len(payloads[SCENE_KEYS.index('milestones')]['milestones']['milestones']), min(count, 5))
            self.assertEqual(len(payloads[SCENE_KEYS.index('spotlight')]['spotlight']['spotlights']), count, label)
            self.assertEqual(len(payloads[SCENE_KEYS.index('prizes')]['prizes']['prizes']), count, label)
            self.assertEqual(bool(payloads[SCENE_KEYS.index('poll')]['poll']['poll']), bool(count), label)
            cultures = payloads[SCENE_KEYS.index('cultures')]['cultures']['cultures']
            self.assertEqual(len(cultures), min(count, 4), label)
            stats = payloads[SCENE_KEYS.index('numbers')]['numbers']['stats']
            self.assertEqual(len(stats), 4)
            self.assertNotIn('meal', json.dumps(stats))
            self.assertNotIn('drink', json.dumps(stats))
            json.dumps(payloads)   # what the screen polls is plain JSON
            rendered += payloads
        # the big screen draws every one of them: a title or picture, never a blank or broken scene
        path = '/event/%s/screen?key=%s' % (self.slug, self.key)
        code = """
            const payloads = %s;
            for (const p of payloads) {
                window.ilriScreenRender(p);
                const scenes = document.querySelectorAll('#c_screen > section.s-scene');
                const last = scenes[scenes.length - 1];
                if (!last || (!last.textContent.trim() && !last.querySelector('img'))) {
                    console.error('blank scene: ' + p.kind + ' ' + p.scene);
                }
            }
            console.log('test successful');
        """ % json.dumps(rendered)
        self.browser_js(path, code, ready="!!window.ilriScreenRender")

    def test_programme_now_and_next_in_east_african_time(self):
        event = self.event.sudo()
        local = event._ilri_local_now()
        hour = local.hour + local.minute / 60
        Item = self.env['event.programme.item']
        Item.create({'event_id': event.id, 'time_start': max(0, hour - .5), 'time_end': min(24, hour + .5),
                     'name': 'Cultural parade', 'location': 'Main stage'})
        if hour < 22:
            Item.create({'event_id': event.id, 'time_start': hour + 1, 'time_end': hour + 1.5, 'name': 'Dinner'})
        data = event._ilri_scene_programme(fields.Datetime.now())
        self.assertEqual((data['now']['title'], data['now']['accent']), ('Cultural', 'parade'))
        self.assertEqual(event._ilri_tz(), 'Africa/Nairobi')
        self.event.sudo().date_tz = 'UTC'
        self.assertEqual(event._ilri_tz(), 'Africa/Nairobi', "an event left on UTC shows East African Time")


@tagged('post_install', '-at_install')
class TestRotation(BigScreenCase):

    def test_cycles_included_scenes_pauses_and_resumes(self):
        event = self.event.sudo()
        self.ev.ilri_present_action('rotation', value={'auto': True, 'interval': '10',
                                                        'scenes': ['photos', 'thanks', 'poll', 'nonsense']})
        self.assertEqual(event._ilri_rotation(), ['photos', 'thanks', 'poll'])
        self.ev.ilri_present_action('show', value={'scene': 'photos'})
        t0 = event.ilri_screen_anchor
        at = lambda s: event._ilri_screen_now(t0 + timedelta(seconds=s))['scene']   # noqa: E731
        self.assertEqual([at(0), at(9), at(10), at(25), at(30), at(45)], ['photos', 'photos', 'thanks', 'poll', 'photos', 'thanks'])
        self.assertEqual(event._ilri_next_scene(event._ilri_screen_now(t0)), 'thanks')
        # interval 30: the same clock, longer scenes
        event.write({'ilri_screen_interval': '30', 'ilri_screen_anchor': t0})
        self.assertEqual([at(29), at(30), at(60)], ['photos', 'thanks', 'poll'])
        # a scene shown by hand outside the rotation: the rotation picks up at its first scene
        self.ev.ilri_present_action('show', value={'scene': 'greetings'})
        t1 = event.ilri_screen_anchor
        self.assertEqual(event._ilri_screen_now(t1 + timedelta(seconds=5))['scene'], 'greetings')
        self.assertEqual(event._ilri_screen_now(t1 + timedelta(seconds=31))['scene'], 'photos')
        # paused: it stays; resumed: it goes on
        self.ev.ilri_present_action('show', value={'scene': 'thanks'})
        self.ev.ilri_present_action('pause')
        t2 = event.ilri_screen_anchor
        self.assertEqual(event._ilri_screen_now(t2 + timedelta(minutes=10))['scene'], 'thanks')
        self.ev.ilri_present_action('resume')
        t3 = event.ilri_screen_anchor
        self.assertFalse(event.ilri_screen_paused)
        self.assertEqual(event._ilri_screen_now(t3 + timedelta(seconds=31))['scene'], 'poll')
        # off: no rotation at all
        self.ev.ilri_present_action('rotation', value={'auto': False})
        self.assertEqual(event._ilri_screen_now(fields.Datetime.now() + timedelta(hours=1))['scene'], 'thanks')
        # next / previous follow the rotation's order
        self.ev.ilri_present_action('scene_next')
        self.assertEqual(event._ilri_screen_now()['scene'], 'poll')
        self.ev.ilri_present_action('scene_next')
        self.assertEqual(event._ilri_screen_now()['scene'], 'photos')
        self.ev.ilri_present_action('scene_prev')
        self.assertEqual(event._ilri_screen_now()['scene'], 'poll')

    def test_draws_and_reveals_interrupt_then_the_rotation_resumes(self):
        event = self.event.sudo()
        self.ev.ilri_present_action('rotation', value={'auto': True, 'interval': '10',
                                                        'scenes': ['photos', 'thanks', 'poll']})
        self.ev.ilri_present_action('show', value={'scene': 'photos'})
        # the rotation moved on to thanks by the time the draw starts
        event.ilri_screen_anchor = fields.Datetime.now() - timedelta(seconds=12)
        raffle = self._raffle(2, name='Grand raffle')
        self.ev.ilri_present_action('draw', 'raffle', raffle.id)
        self.assertEqual(event._ilri_screen_now()['kind'], 'raffle')
        self.assertEqual(event.ilri_screen_resume, 'scene:thanks')
        later = fields.Datetime.now() + timedelta(minutes=5)
        self.assertEqual(event._ilri_screen_now(later)['kind'], 'raffle', "no rotation during a draw")
        self.ev.ilri_present_action('next', 'raffle', raffle.id)        # winner: still interrupted
        self.assertEqual(event.ilri_screen_resume, 'scene:thanks')
        state = self.ev.ilri_present_state()
        self.assertTrue(state['screen']['interrupted'])
        self.assertEqual(state['rotation']['next'], 'thanks')
        self.ev.ilri_present_action('resume')
        self.assertEqual(event._ilri_screen_now()['scene'], 'thanks', "back where it was")
        self.assertFalse(event.ilri_screen_resume)
        # an announcement and the blank screen interrupt too; Next scene ends the interruption
        self.ev.ilri_present_action('announce', value={'title': 'Dinner is served', 'line': 'Buffet open'})
        self.assertEqual(self.payload()['announce'], {'title': 'Dinner is', 'accent': 'served', 'line': 'Buffet open'})
        self.ev.ilri_present_action('blank')
        self.assertEqual(event.ilri_screen_resume, 'scene:thanks')
        self.ev.ilri_present_action('scene_next')
        self.assertEqual(event._ilri_screen_now()['scene'], 'thanks')
        # a vote reveal
        category = self._presented_category()
        self.ev.ilri_vote_action(category.id, 'close')
        self.ev.ilri_present_action('present', 'vote', category.id)
        self.assertEqual(event.ilri_screen_resume, 'scene:thanks')


@tagged('post_install', '-at_install')
class TestNoEarlyResults(BigScreenCase):

    def test_vote_and_raffle_results_only_at_their_reveal_step(self):
        category = self._presented_category()
        self.ev.ilri_vote_action(category.id, 'close')
        self.ev.ilri_present_action('present', 'vote', category.id)
        for _i in range(20):
            data = self.payload()['vote']
            if data['step'] == 'winner':
                break
            # before the winner step: no standings, no totals, and the winner only as one of the nominees
            self.assertFalse(data['rows'], data['step'])
            self.assertFalse(data['total'], data['step'])
            if data['step'] not in ('finalists', 'spotlight'):
                self.assertNotIn('Zara Topvote', json.dumps(data), data['step'])
            self.ev.ilri_present_action('next', 'vote', category.id)
        self.assertEqual(self.payload()['vote']['place']['name'], 'Zara Topvote')
        # raffle: the title card carries no winner, the draw step does
        raffle = self._raffle(1, name='Grand raffle')
        self.ev.ilri_present_action('present', 'raffle', raffle.id)
        self.assertFalse(self.payload()['raffle']['draw'])
        self.ev.ilri_present_action('draw', 'raffle', raffle.id)
        self.assertTrue(self.payload()['raffle']['draw']['name'])

    def test_hidden_until_presented_shows_count_and_turnout_only(self):
        category = self._category(self.voters[:2])
        category.sudo().hide_live_results = True
        self.ev.ilri_vote_action(category.id, 'open')
        self._cast(category, [(self.voters[2], self.voters[0]), (self.voters[3], self.voters[1])])
        self.ev.ilri_present_action('live', 'vote', category.id)
        data = self.payload()['vote']
        self.assertTrue(data['hidden'])
        self.assertEqual((data['rows'], data['total']), ([], 2))
        self.assertGreater(data['turnout'], 0)

    def test_poll_results_hidden_when_not_live(self):
        poll = self.env['event.poll'].create({'event_id': self.event.id, 'question': 'Tea or coffee?', 'show_live': False,
                                              'option_ids': [(0, 0, {'name': 'Tea'}), (0, 0, {'name': 'Coffee'})]})
        poll.action_open()
        self.env['event.poll.answer'].sudo().create({'poll_id': poll.id, 'option_id': poll.option_ids[0].id,
                                                     'registration_id': self.attendee.id})
        data = self.payload('poll')['poll']['poll']
        self.assertFalse(data['live'])
        self.assertEqual(data['total'], 1)
        self.assertFalse(any(o['votes'] or o['pct'] for o in data['options']))
        poll.action_close()
        data = self.payload('poll')['poll']['poll']
        self.assertEqual(data['options'][0]['pct'], 100, "closed: the results")


@tagged('post_install', '-at_install')
class TestApproval(BigScreenCase):

    def test_pending_never_shows_approved_shows_hidden_goes(self):
        photo = self.post('photo', 'Smiles', state='pending')
        note = self.post('message', 'Asante!', state='pending')
        culture = self.post('culture', '  kikuyu  ', state='pending')
        self.assertEqual(culture.text, 'Kikuyu')
        self.assertEqual(self.payload('photos')['photos']['photos'], [])
        self.assertEqual(self.payload('thanks')['thanks']['messages'], [])
        self.assertEqual(self.payload('cultures')['cultures']['cultures'], [])
        image_url = '/event/%s/screen/image/post/%s?key=%s' % (self.slug, photo.id, self.key)
        self.assertEqual(self.url_open(image_url).status_code, 404, "a pending photo is not served")
        queue = self.ev.ilri_present_state()['approvals']
        self.assertEqual(queue['count'], 3)
        for post in (photo, note, culture):
            self.ev.ilri_present_action('approve', 'post', post.id)
        self.assertEqual(photo.approved_by, self.manager)
        self.assertEqual([p['id'] for p in self.payload('photos')['photos']['photos']], [photo.id])
        self.assertEqual(self.payload('thanks')['thanks']['messages'][0]['text'], 'Asante!')
        self.assertEqual(self.payload('cultures')['cultures']['cultures'][0]['name'], 'Kikuyu')
        response = self.url_open(image_url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers['Content-Type'], 'image/jpeg')
        # hidden: gone from the next poll (2 s), and the photo is no longer served
        self.ev.ilri_present_action('hide', 'post', photo.id)
        self.assertEqual(self.payload('photos')['photos']['photos'], [])
        self.assertEqual(self.url_open(image_url).status_code, 404)
        # undone from the Hidden filter
        photo.with_user(self.manager).action_approve()
        self.assertTrue(self.payload('photos')['photos']['photos'])
        # attendees cannot approve
        with self.assertRaises(Exception):
            note.with_user(self.user).action_hide()

    def test_managers_own_uploads_are_approved(self):
        post = self.env['event.screen.post'].with_user(self.manager).create(
            {'event_id': self.event.id, 'kind': 'message', 'text': 'From the committee'})
        self.assertEqual(post.state, 'approved')

    def test_merge_duplicate_cultures(self):
        posts = self.post('culture', 'Kikuyu') | self.post('culture', 'kikuyu', registration=self.inside[1]) | \
            self.post('culture', 'Agikuyu', registration=self.inside[2])
        self.assertEqual(len(self.payload('cultures')['cultures']['cultures']), 2)
        posts.with_user(self.manager).action_merge_cultures()
        cultures = self.payload('cultures')['cultures']['cultures']
        self.assertEqual([(c['name'], c['count']) for c in cultures], [('Kikuyu', 3)])

    def test_spotlights_only_when_the_colleague_approved(self):
        spot = self.env['event.screen.spotlight'].create({'event_id': self.event.id, 'name': 'Jane Wambui',
                                                          'quote': 'Thirty good years', 'years_at_ilri': 30})
        self.assertEqual(self.payload('spotlight')['spotlight']['spotlights'], [])
        spot.colleague_approved = True
        rows = self.payload('spotlight')['spotlight']['spotlights']
        self.assertEqual((rows[0]['first'], rows[0]['last'], rows[0]['years']), ('Jane', 'Wambui', 30))
        with self.assertRaises(Exception):
            spot.quote = 'x' * 161


@tagged('post_install', '-at_install')
class TestContributions(BigScreenCase):

    def test_photo_upload_resized_and_exif_stripped(self):
        raw = jpeg((3000, 2000), exif=gps_exif())
        self.assertIn(0x8825, Image.open(io.BytesIO(raw)).getexif(), "the test photo carries a location")
        response = self.share('photo', {'caption': 'Our team in Kitenge'}, files={'photo': ('me.jpg', raw, 'image/jpeg')})
        self.assertEqual(response.status_code, 303)
        self.assertIn('sent=photo', response.headers['Location'])
        post = self.env['event.screen.post'].sudo().search([('registration_id', '=', self.attendee.id)])
        self.assertEqual((post.kind, post.state, post.text), ('photo', 'pending', 'Our team in Kitenge'))
        stored = Image.open(io.BytesIO(base64.b64decode(post.image)))
        self.assertEqual(max(stored.size), 2000)
        self.assertFalse(dict(stored.getexif()), "no EXIF at all: no location, no camera")
        self.assertNotIn(b'PhoneMaker', base64.b64decode(post.image))
        self.assertIn("once it&#39;s approved", self.url_open(response.headers['Location']).text.replace("'", '&#39;'))

    @mute_logger('odoo.http')
    def test_limits_and_lengths(self):
        too_long = self.share('photo', {'caption': 'x' * 81}, files={'photo': ('a.jpg', jpeg((50, 50)), 'image/jpeg')})
        self.assertIn('80 characters', too_long.text)
        not_photo = self.share('photo', {}, files={'photo': ('a.jpg', b'not an image', 'image/jpeg')})
        self.assertIn('not a photo', not_photo.text)
        big = self.share('photo', {}, files={'photo': ('a.jpg', b'\xff' * (10 * 1024 * 1024 + 1), 'image/jpeg')})
        self.assertIn('10 MB', big.text)
        self.assertIn('140 characters', self.share('message', {'text': 'x' * 141}).text)
        self.assertIn('40 characters', self.share('culture', {'culture': 'x' * 41}).text)
        Post = self.env['event.screen.post'].sudo()
        self.assertFalse(Post.search_count([('registration_id', '=', self.attendee.id)]))
        # per attendee: 10 photos, 5 notes, 2 cultures
        for i in range(10):
            self.post('photo', 'p%s' % i, state='pending')
        for i in range(5):
            self.post('message', 'm%s' % i, state='pending')
        scanner_pin._calls.clear()
        self.assertIn('10 photos', self.share('photo', {}, files={'photo': ('a.jpg', jpeg((50, 50)), 'image/jpeg')}).text)
        self.assertIn('5 notes', self.share('message', {'text': 'One more'}).text)
        self.assertEqual(self.share('culture', {'culture': 'luo', 'culture2': ' kamba  people '}).status_code, 303)
        self.assertEqual(sorted(Post.search([('kind', '=', 'culture')]).mapped('text')), ['Kamba People', 'Luo'])
        scanner_pin._calls.clear()
        self.assertNotIn('name="culture"', self.url_open('/v/%s/share/culture' % self.token).text, "no more cultures")

    def test_one_poll_answer_per_attendee(self):
        poll = self.env['event.poll'].create({'event_id': self.event.id, 'question': 'Tea or coffee?',
                                              'option_ids': [(0, 0, {'name': 'Tea'}), (0, 0, {'name': 'Coffee'})]})
        poll.action_open()
        first = self.share('poll', {'poll_id': poll.id, 'option_id': poll.option_ids[0].id})
        self.assertEqual(first.status_code, 303)
        page = self.url_open('/v/%s/share/poll' % self.token).text
        self.assertIn("answered every open poll", page)
        # a second answer (double tap, or a crafted POST) is refused
        path = '/v/%s/share/poll' % self.token
        csrf = re.search(r'name="csrf_token" value="([^"]+)"', self.url_open('/v/%s/share/message' % self.token).text).group(1)
        again = self.url_open(path, data={'csrf_token': csrf, 'poll_id': poll.id, 'option_id': poll.option_ids[1].id},
                              allow_redirects=False)
        self.assertIn('already answered', again.text)
        self.assertEqual(poll.answer_count, 1)
        with self.assertRaises(Exception), mute_logger('odoo.sql_db'):
            with self.env.cr.savepoint():
                self.env['event.poll.answer'].sudo().create({'poll_id': poll.id, 'option_id': poll.option_ids[1].id,
                                                             'registration_id': self.attendee.id})

    def test_opening_a_poll_shows_it_on_the_ticket_page(self):
        self.event.sudo().ilri_share_polls = False
        poll = self.env['event.poll'].create({'event_id': self.event.id, 'question': 'Tea or coffee?',
                                              'option_ids': [(0, 0, {'name': 'Tea'}), (0, 0, {'name': 'Coffee'})]})
        self.assertNotIn('Answer the poll', self.url_open('/v/%s' % self.token).text)
        poll.action_open()
        self.assertTrue(self.event.ilri_share_polls, "opening a poll lets attendees answer it")
        self.assertIn('Answer the poll', self.url_open('/v/%s' % self.token).text)
        self.assertIn('Tea or coffee?', self.url_open('/v/%s/share/poll' % self.token).text)

    def test_every_form_has_its_field(self):
        fields_by_kind = {'photo': ['name="photo"', 'name="caption"'], 'message': ['<textarea', 'name="text"'],
                          'culture': ['name="culture"']}
        for kind, needles in fields_by_kind.items():
            page = self.url_open('/v/%s/share/%s' % (self.token, kind)).text
            for needle in needles:
                self.assertIn(needle, page, "%s page has %s" % (kind, needle))

    def test_get_never_posts(self):
        before = self.env['event.screen.post'].sudo().search_count([])
        for kind in ('photo', 'message', 'culture', 'poll'):
            self.url_open('/v/%s/share/%s?text=hello&culture=luo' % (self.token, kind))
        self.assertEqual(self.env['event.screen.post'].sudo().search_count([]), before)


@tagged('post_install', '-at_install')
class TestTicketPageButtons(BigScreenCase):

    def test_buttons_only_when_enabled_never_the_pin(self):
        page = self.url_open('/v/%s' % self.token).text
        for label in ('Share a photo', 'Send a thank-you', 'Add your culture'):
            self.assertIn(label, page)
        self.assertNotIn('Answer the poll', page, "no open poll: no button")
        self.assertNotIn('pin_scanner_boot', page)
        self.assertNotIn('PIN', page)
        self.event.sudo().write({'ilri_share_photos': False, 'ilri_share_cultures': False})
        page = self.url_open('/v/%s' % self.token).text
        self.assertNotIn('Share a photo', page)
        self.assertNotIn('Add your culture', page)
        self.assertIn('Send a thank-you', page)
        self.assertEqual(self.url_open('/v/%s/share/photo' % self.token, allow_redirects=False).status_code, 303,
                         "a switched-off form sends back to the ticket")
        self.event.sudo().write({'ilri_share_messages': False, 'ilri_share_polls': False})
        self.assertNotIn('On the big screen', self.url_open('/v/%s' % self.token).text)

    def test_check_in_required(self):
        token = self.outside._ilri_token('admit').token        # not checked in
        page = self.url_open('/v/%s' % token).text
        self.assertIn('Check in at the gate to share', page)
        self.assertNotIn('/share/photo"', page)
        self.event.sudo().ilri_share_require_checkin = False
        self.assertIn('/v/%s/share/photo' % token, self.url_open('/v/%s' % token).text)

    def test_voting_countdown(self):
        category = self._category(self.voters[:2])
        category.sudo().opens_at = fields.Datetime.now() + timedelta(minutes=12, seconds=10)
        page = self.url_open('/v/%s' % self.token).text
        self.assertIn('in 13 min', page)
        self.assertIn('data-opens-ms=', page)
        countdown = self.payload('photos')['countdown']
        self.assertEqual(countdown['name'], category.name)
        self.assertAlmostEqual(countdown['seconds'], 730, delta=5)


@tagged('post_install', '-at_install')
class TestScreenAccess(BigScreenCase):

    def test_bad_display_token_refused(self):
        base = '/event/%s/screen' % self.slug
        for url in (base + '?key=wrong', base + '/state?key=wrong', base, base + '/image/post/1?key=wrong'):
            self.assertEqual(self.url_open(url).status_code, 403, url)
        self.assertEqual(self.url_open('%s?key=%s' % (base, self.key)).status_code, 200)
        self.event.with_user(self.manager).action_ilri_screen_regenerate()
        self.assertEqual(self.url_open('%s?key=%s' % (base, self.key)).status_code, 403, "the old link stops")

    def test_two_presenters_cannot_control_at_once(self):
        self.ev.ilri_present_action('show', value={'scene': 'photos'})
        other = self.event.with_user(self.manager2)
        self.assertFalse(other.ilri_present_state()['control']['mine'])
        for action, value in (('show', {'scene': 'thanks'}), ('scene_next', None), ('pause', None), ('blank', None),
                              ('announce', {'title': 'Hi'}), ('rotation', {'auto': False})):
            with self.assertRaisesRegex(UserError, 'is presenting'):
                other.ilri_present_action(action, value=value)
        self.assertEqual(self.event.sudo()._ilri_screen_now()['scene'], 'photos')
        other.ilri_present_action('take')
        other.ilri_present_action('show', value={'scene': 'thanks'})
        self.assertEqual(self.event.sudo()._ilri_screen_now()['scene'], 'thanks')
