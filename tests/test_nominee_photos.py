"""Nominee photos (upload, crop, fallbacks, access) and the animated nominee steps on the big screen (meet
the nominees, nominee spotlight, podium): with and without photos, skipping, Calm mode."""
import base64
import io
import json

from PIL import Image

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.ilri_event_voucher.tests.test_big_screen import BigScreenCase, gps_exif, jpeg


def b64(data):
    return base64.b64encode(data).decode()


@tagged('post_install', '-at_install')
class TestNomineePhotos(BigScreenCase):

    def setUp(self):
        super().setUp()
        self.category = self._presented_category()
        self.with_photo = self.winner            # Zara Topvote: an uploaded photo
        self.without = self.inside[0]            # initials only

    def upload(self, registration, crop=None, data=None):
        data = data or jpeg((3000, 2000), exif=gps_exif())
        prepared = self.ev.ilri_nominee_photo_prepare(b64(data))['data']
        return self.ev.ilri_vote_nominee_photo(self.category.id, registration.id,
                                               {'data': prepared, 'crop': crop or {'x': 30, 'y': 20, 'zoom': 1.5}})

    def line(self, registration):
        return self.category._ilri_nominee_lines()[registration.id]

    def test_upload_resized_exif_stripped_crop_kept(self):
        self.assertEqual(len(self.category.nominee_line_ids), 4, "a line per nominee")
        self.upload(self.with_photo, crop={'x': 130, 'y': -4, 'zoom': 9})
        line = self.line(self.with_photo)
        image = Image.open(io.BytesIO(base64.b64decode(line.photo)))
        self.assertEqual(max(image.size), 1200)
        self.assertEqual(image.format, 'JPEG')
        self.assertFalse(image.getexif(), "no EXIF, no location")
        self.assertEqual(line.photo_crop, {'x': 100, 'y': 0, 'zoom': 3}, "the crop is kept within bounds")
        # re-crop without a new file, then remove
        self.ev.ilri_vote_nominee_photo(self.category.id, self.with_photo.id, {'crop': {'x': 40, 'y': 50, 'zoom': 1.2}})
        self.assertEqual(line.photo_crop, {'x': 40, 'y': 50, 'zoom': 1.2})
        self.ev.ilri_vote_nominee_photo(self.category.id, self.with_photo.id, {'remove': True})
        self.assertFalse(line.sudo().photo)
        self.assertFalse(line.photo_unique)

    def test_formats_and_size(self):
        for fmt in ('PNG', 'GIF'):
            out = io.BytesIO()
            Image.new('RGBA' if fmt == 'PNG' else 'P', (1600, 900)).save(out, fmt)
            self.assertTrue(self.ev.ilri_nominee_photo_prepare(b64(out.getvalue()))['data'])
        with self.assertRaisesRegex(UserError, 'larger than 10 MB'):
            self.ev.ilri_nominee_photo_prepare(b64(b'\xff' * (10 * 1024 * 1024 + 1)))
        with self.assertRaisesRegex(UserError, 'not a photo'):
            self.ev.ilri_nominee_photo_prepare(b64(b'%PDF-1.4 not a picture'))

    def test_managers_only(self):
        self.upload(self.with_photo)
        as_user = self.event.with_user(self.user)
        with self.assertRaises(AccessError):
            as_user.ilri_vote_nominee_photo(self.category.id, self.with_photo.id, {'remove': True})
        with self.assertRaises(AccessError):
            as_user.ilri_nominee_photo_prepare(b64(jpeg((100, 100))))
        line = self.line(self.with_photo).with_user(self.user)
        with self.assertRaises(AccessError):
            line.read(['photo'])
        with self.assertRaises(AccessError):
            line.write({'blurb': 'x'})
        card = next(v for v in as_user.ilri_raffles_load(self.event.id)['votes'] if v['id'] == self.category.id)
        self.assertFalse(any(n['photo_url'] for n in card['nominees']), "event users see no photo URL")
        self.assertTrue(any(n['has_photo'] for n in card['nominees']))

    def test_photo_after_voting_opened(self):
        """Votes are in: nominees are locked, but a photo is not a ballot change."""
        self.assertTrue(self.category.vote_ids)
        self.upload(self.with_photo)
        self.assertTrue(self.line(self.with_photo).photo_unique)
        with self.assertRaisesRegex(UserError, 'locked'):
            self.ev.ilri_vote_nominee_remove(self.category.id, self.with_photo.id)

    def test_add_nominees_dialog_saves_photos(self):
        category = self._category()
        prepared = self.ev.ilri_nominee_photo_prepare(b64(jpeg((800, 600))))['data']
        self.ev.ilri_vote_nominees(category.id, {
            'add_ids': self.inside[:2].ids,
            'photos': {str(self.inside[1].id): {'data': prepared, 'crop': {'x': 60, 'y': 40, 'zoom': 1.3}},
                       str(self.voters[0].id): {'data': prepared}},       # not a nominee: ignored
        })
        lines = category._ilri_nominee_lines()
        self.assertTrue(lines[self.inside[1].id].photo_unique)
        self.assertFalse(lines[self.inside[0].id].photo_unique)
        self.assertNotIn(self.voters[0].id, lines)
        self.ev.ilri_vote_nominee_remove(category.id, self.inside[1].id)
        self.assertNotIn(self.inside[1].id, category._ilri_nominee_lines(), "the line (and photo) go with the nominee")

    def test_fallback_order(self):
        presenter = self.event.sudo()
        self.category.show_photos = True
        no_photo = (False, False)
        self.assertEqual(presenter._ilri_nominee_picture(self.without, self.category), no_photo, "monogram")
        self.without.partner_id = self.env['res.partner'].create(
            {'name': self.without.name, 'image_1920': b64(jpeg((200, 200)))})
        self.assertTrue(presenter._ilri_nominee_picture(self.without, self.category)[0].startswith('data:image'))
        post = self.post('photo', registration=self.without)
        self.assertTrue(presenter._ilri_nominee_picture(self.without, self.category)[0].startswith('data:'),
                        "a shared photo counts only when marked as profile")
        post.is_profile = True
        self.assertEqual(presenter._ilri_nominee_picture(self.without, self.category)[0], 'post/%s' % post.id)
        self.upload(self.without)
        photo, crop = presenter._ilri_nominee_picture(self.without, self.category)
        self.assertTrue(photo.startswith('nominee/%s/' % self.line(self.without).id))
        self.assertEqual(crop, {'x': 30, 'y': 20, 'zoom': 1.5})
        self.category.show_photos = False
        self.assertTrue(presenter._ilri_nominee_picture(self.without, self.category)[0].startswith('nominee/'),
                        "an uploaded photo shows even without 'Show nominee photos'")

    @mute_logger('odoo.http')
    def test_photo_urls_need_the_display_key_or_a_voters_ticket(self):
        self.upload(self.with_photo)
        line = self.line(self.with_photo)
        path = '/event/%s/screen/image/nominee/%s/%s' % (self.slug, line.id, line.photo_unique)
        self.assertEqual(self.url_open(path + '?key=' + self.key).status_code, 200)
        self.assertEqual(self.url_open(path + '?key=wrong').status_code, 403)
        voter = '/vote/%s/nominee/%s/%s' % (self.token, line.id, line.photo_unique)
        self.assertEqual(self.url_open(voter).status_code, 200)
        self.assertEqual(self.url_open('/vote/notavalidtoken000/nominee/%s/x' % line.id).status_code, 403)
        public = self.url_open('/web/image/event.vote.nominee/%s/photo' % line.id)
        self.assertNotEqual(public.content, base64.b64decode(line.sudo().photo),
                            "not public: no photo without a manager's session (Odoo's placeholder instead)")

    def test_attendee_voting_screen(self):
        self.upload(self.with_photo)
        voter = self.voters[0]
        token = voter._ilri_token('admit').token
        category = self._category(self.with_photo | self.without)
        line = category._ilri_nominee_lines()[self.with_photo.id]
        self.ev.ilri_vote_nominee_photo(category.id, self.with_photo.id,
                                        {'data': self.ev.ilri_nominee_photo_prepare(b64(jpeg((400, 400))))['data'],
                                         'crop': {'x': 25, 'y': 75, 'zoom': 2}})
        self.ev.ilri_vote_action(category.id, 'open')
        page = self.url_open('/vote/%s?c=%s' % (token, category.id)).text
        self.assertIn('/vote/%s/nominee/%s/' % (token, line.id), page)
        self.assertIn('object-position:25.0% 75.0%;transform:scale(2.0);transform-origin:25.0% 75.0%', page)
        self.assertRegex(page, r'class="c-vote-avatar"[^>]*>G</span>', "initials for the other")

    # ------------------------------------------------------------ the big screen

    def steps_payloads(self):
        """Payloads of every reveal step (one per spotlight nominee), with one nominee photo."""
        self.upload(self.with_photo)
        self.line(self.with_photo).write({'blurb': 'Always the best dressed in the building.'})
        self.ev.ilri_vote_action(self.category.id, 'close')
        self.ev.ilri_present_action('present', 'vote', self.category.id)
        payloads = []
        for _i in range(12):
            payloads.append(self.event.sudo()._ilri_screen_payload())
            if payloads[-1]['vote']['step'] == 'results':
                break
            self.ev.ilri_present_action('next', 'vote', self.category.id)
        return payloads

    def test_payloads_with_and_without_photo(self):
        payloads = self.steps_payloads()
        by_step = {}
        for p in payloads:
            by_step.setdefault(p['vote']['step'], []).append(p['vote'])
        meet = by_step['finalists'][0]
        self.assertEqual([f['number'] for f in meet['finalists']], [1, 2, 3, 4])
        cards = {f['id']: f for f in meet['finalists']}
        self.assertTrue(cards[self.with_photo.id]['photo'].startswith('nominee/'))
        self.assertEqual(cards[self.with_photo.id]['blurb'], 'Always the best dressed in the building.')
        self.assertFalse(cards[self.without.id]['photo'])
        self.assertEqual([s['timing']['index'] for s in by_step['spotlight']], [0, 1, 2, 3])
        winner = by_step['winner'][0]
        self.assertEqual([p['place'] for p in winner['podium']], [3, 2, 1])
        self.assertEqual([p['new'] for p in winner['podium']], [False, False, True])
        self.assertTrue(winner['podium'][2]['photo'].startswith('nominee/'))
        self.assertEqual(winner['podium'][2]['crop'], {'x': 30, 'y': 20, 'zoom': 1.5})
        results = by_step['results'][0]['rows']
        self.assertTrue(next(r for r in results if r['id'] == self.with_photo.id)['photo'])

    def test_spotlight_moves_on_every_8_seconds_and_stays_on_the_last(self):
        self.ev.ilri_vote_action(self.category.id, 'close')
        presenter = self.event.sudo()
        presenter._ilri_screen_set('vote', self.category.id, 'spotlight', 1)
        started = presenter._ilri_screen_started()
        from datetime import timedelta
        timing = presenter._ilri_vote_timing(self.category, 'spotlight', 1, started + timedelta(seconds=9))
        self.assertEqual((timing['index'], timing['within']), (2, 1.0))
        timing = presenter._ilri_vote_timing(self.category, 'spotlight', 1, started + timedelta(seconds=300))
        self.assertEqual(timing['index'], 3, "stays on the last nominee")
        meet = presenter._ilri_vote_timing(self.category, 'finalists', 0, started + timedelta(seconds=1))
        self.assertFalse(meet['settled'])
        meet = presenter._ilri_vote_timing(self.category, 'finalists', 0, started + timedelta(seconds=30))
        self.assertTrue(meet['settled'], "the entrance is over by itself")

    def test_screen_renders_steps_crop_skip_and_calm(self):
        payloads = self.steps_payloads()
        meet = next(p for p in payloads if p['vote']['step'] == 'finalists')
        settled = dict(meet, vote=dict(meet['vote'], timing=dict(meet['vote']['timing'], settled=True)))
        spot = next(p for p in payloads if p['vote']['step'] == 'spotlight')
        winner = next(p for p in payloads if p['vote']['step'] == 'winner')
        line = self.line(self.with_photo)
        path = '/event/%s/screen?key=%s' % (self.slug, self.key)
        code = """(async () => {
            const fail = (m) => { throw new Error(m); };
            const last = () => { const s = document.querySelectorAll('#c_screen > section.s-scene'); return s[s.length - 1]; };
            const P = %(payloads)s;
            const anims = (el) => el.getAnimations({subtree: true}).filter((a) => a.playState !== 'finished');
            // every step draws something, with and without photos
            for (const p of P) {
                window.ilriScreenRender(p);
                if (!last().textContent.trim()) { fail('blank ' + p.vote.step); }
            }
            // meet the nominees: photo and monogram; skipping lands on the final state at once
            window.ilriScreenRender(%(meet)s);
            const meet = last();
            if (!meet.querySelector('.s-meet-card img[src*="/screen/image/%(nominee)s"]')) { fail('meet: no photo'); }
            if (!meet.querySelector('.s-meet-card .s-monogram')) { fail('meet: no monogram'); }
            const card = meet.querySelectorAll('.s-meet-card')[3];
            if (getComputedStyle(card).opacity === '1') { fail('meet: the last card should still be entering'); }
            window.ilriScreenRender(%(settled)s);
            if (last() !== meet) { fail('skip redrew the scene'); }
            await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            for (const el of meet.querySelectorAll('.s-meet-card, .s-meet-no, .s-meet-accent, .s-meet-roman')) {
                if (getComputedStyle(el).opacity !== '1') { fail('skip: not at the final state ' + el.className); }
            }
            if (getComputedStyle(meet.querySelector('.s-meet-line')).transform !== 'matrix(1, 0, 0, 1, 0, 0)' &&
                getComputedStyle(meet.querySelector('.s-meet-line')).transform !== 'none') { fail('skip: underline not drawn'); }
            const portrait = meet.querySelector('.s-portrait img');
            // the same crop in the portrait card (meet) and the circle (podium)
            window.ilriScreenRender(%(winner)s);
            const circle = last().querySelector('.s-pod-col.is-place-1 .s-circle img');
            if (!circle) { fail('podium: no winner photo'); }
            for (const prop of ['objectPosition', 'transform', 'transformOrigin']) {
                if (portrait.style[prop] !== circle.style[prop]) { fail('crop differs: ' + prop); }
            }
            if (circle.style.objectPosition !== '30%% 20%%' || circle.style.transform !== 'scale(1.5)') { fail('crop not applied ' + circle.style.cssText); }
            if (!last().querySelector('.s-pod-col.is-new .s-pod-base')) { fail('podium: no rising base'); }
            // spotlight: the nominee, the number, the blurb by words, the progress segments
            window.ilriScreenRender(%(spot)s);
            const ns = last();
            if (ns.querySelectorAll('.s-ns-progress li').length !== 4) { fail('spotlight: segments'); }
            if (!ns.querySelector('.s-ns-progress li.is-current')) { fail('spotlight: no current segment'); }
            // Calm mode: nothing moves, everything fades in 300 ms
            window.ilriScreenRender(Object.assign({}, %(winner)s, {calm: true}));
            const calm = last();
            await new Promise((r) => setTimeout(r, 50));
            for (const a of anims(calm)) {
                if (!a.animationName) { continue; }   // the scene's crossfade (a transition) is a fade already
                if (a.animationName !== 's-calm-fade') { fail('calm: ' + a.animationName + ' still runs'); }
                if (a.effect.getTiming().duration > 300) { fail('calm: longer than 300 ms'); }
            }
            if (calm.querySelector('.s-confetti')) { fail('calm: confetti'); }
            console.log('test successful');
        })().catch((e) => console.error(e.message));
        """ % {'payloads': json.dumps(payloads), 'meet': json.dumps(meet), 'settled': json.dumps(settled),
               'spot': json.dumps(spot), 'winner': json.dumps(winner),
               'nominee': 'nominee/%s/%s' % (line.id, line.photo_unique)}
        self.browser_js(path, code, ready="!!window.ilriScreenRender")
