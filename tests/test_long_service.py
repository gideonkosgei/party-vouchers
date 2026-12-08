"""Long service awards: tiers with 1, 8 and 15 honorees, photos, consent, absent honorees, the closing
total, the presenter's steps (skip, back, jump, auto-advance), the import and the big screen (Calm mode)."""
import base64
import io
import json
from datetime import timedelta

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from odoo.addons.ilri_event_voucher.tests.test_big_screen import BigScreenCase, jpeg


@tagged('post_install', '-at_install')
class TestLongService(BigScreenCase):

    def setUp(self):
        super().setUp()
        Tier = self.env['event.service.tier'].with_user(self.manager)
        self.t30 = Tier.create({'event_id': self.event.id, 'name': '30 years', 'years': 30, 'sequence': 1,
                                'headline': 'Three decades with *ILRI*', 'line': 'A career given to science.'})
        self.t20 = Tier.create({'event_id': self.event.id, 'name': '20 years', 'years': 20, 'sequence': 2,
                                'headline': 'Twenty years of service'})
        self.t10 = Tier.create({'event_id': self.event.id, 'name': '10 years', 'years': 10, 'sequence': 3})
        Honoree = self.env['event.service.honoree'].with_user(self.manager)
        year = self.event._ilri_event_year()
        photo = base64.b64encode(jpeg((900, 1200))).decode()

        def make(tier, count, start):
            return Honoree.create([{
                'tier_id': tier.id, 'name': '%s Honoree%02d' % (tier.name.split()[0], i), 'start_year': start,
                'position': 'Scientist', 'department': 'Genetics', 'consent_to_display': True, 'sequence': i,
                'tribute': 'Thirty words of thanks.' if i % 2 else False,
                'photo': photo if i == 0 else False} for i in range(count)])
        self.h30 = make(self.t30, 1, year - 31)
        self.h20 = make(self.t20, 8, year - 20)
        self.h10 = make(self.t10, 15, year - 10)
        self.h30.is_top_honoree = True
        self.ev = self.event.with_user(self.manager)

    def steps(self):
        return [(s, r) for s, r, _l in self.event._ilri_service_steps()]

    def present(self, action='next', **value):
        return self.ev.ilri_present_action(action, 'service', 0, value=value or None)

    def screen(self):
        return self.event.sudo()._ilri_screen_payload()

    def settle_and_next(self):
        """Next until the step changes (a first Next may only finish the entrance)."""
        before = self.screen()['service']
        for _i in range(2):
            self.present('next')
            after = self.screen()['service']
            if (after['step'], after['ref']) != (before['step'], before['ref']):
                return after
        return after

    def test_steps_for_tiers_of_1_8_and_15(self):
        steps = self.steps()
        self.assertEqual(steps[0], ('title', 0))
        self.assertEqual(steps[-2:], [('top', self.h30.id), ('closing', 0)])
        for tier, honorees in ((self.t30, self.h30), (self.t20, self.h20), (self.t10, self.h10)):
            start = steps.index(('tier', tier.id))
            self.assertEqual(steps[start + 1:start + 1 + len(honorees)], [('honoree', h.id) for h in honorees])
            self.assertEqual(steps[start + 1 + len(honorees)], ('together', tier.id))
        self.assertEqual(len(steps), 1 + 3 * 2 + 24 + 2)
        self.assertEqual(self.h30.years, 31, "years from the start year to the event's year")
        self.h30.years = 32
        self.assertEqual(self.h30.years, 32, "editable")

    def test_consent_required_everywhere(self):
        hidden = self.h10[3]
        hidden.consent_to_display = False
        self.assertNotIn(('honoree', hidden.id), self.steps())
        data = self.event.sudo()._ilri_screen_service_data('together', self.t10.id)
        self.assertNotIn(hidden.name, json.dumps(data))
        self.assertEqual(data['tier']['honoured'], 14)
        closing = self.event.sudo()._ilri_screen_service_data('closing', 0)
        self.assertNotIn(hidden.name, json.dumps(closing))
        self.assertEqual(self.event.sudo()._ilri_screen_service_data('honoree', hidden.id)['step'], 'missing')
        # a tier with nobody consenting is skipped; nobody at all: nothing to present
        self.h30.consent_to_display = False
        self.assertNotIn(('tier', self.t30.id), self.steps())
        self.assertNotIn('top', [s for s, _r in self.steps()])
        (self.h20 | self.h10).write({'consent_to_display': False})
        self.assertEqual(self.steps(), [('title', 0)])
        self.assertFalse(any(q['kind'] == 'service' for q in self.ev.ilri_present_state()['queue']))

    def test_closing_total_is_the_sum(self):
        closing = self.event.sudo()._ilri_screen_service_data('closing', 0)
        self.assertEqual(closing['total'], 31 + 8 * 20 + 15 * 10)
        self.assertEqual(closing['total'], sum((self.h30 | self.h20 | self.h10).mapped('years')))
        bold = [n['name'] for n in closing['names'] if n['bold']]
        self.assertEqual(bold, [self.h30.name, self.h20[0].name, self.h10[0].name], "top honoree and tier leads")

    def test_absent_receiving_on_their_behalf(self):
        self.present('present')
        honoree = self.h20[2]
        self.present('absent', id=honoree.id, absent=True, on_behalf='Paul Odhiambo')
        person = self.event.sudo()._ilri_screen_service_data('honoree', honoree.id)['person']
        self.assertEqual((person['absent'], person['on_behalf']), (True, 'Paul Odhiambo'))
        row = next(s for s in self.ev.ilri_present_state()['item']['steps'] if s['ref'] == honoree.id and s['step'] == 'honoree')
        self.assertTrue(row['absent'])
        self.present('absent', id=honoree.id, absent=False)
        self.assertFalse(self.event.sudo()._ilri_screen_service_data('honoree', honoree.id)['person']['on_behalf'])

    def test_next_back_jump_and_skip_mid_animation(self):
        self.present('present')
        payload = self.screen()
        self.assertEqual((payload['kind'], payload['service']['step']), ('service', 'title'))
        self.assertFalse(payload['service']['settled'], "the title's entrance is playing")
        self.present('next')                     # during the entrance: finish it, same step
        payload = self.screen()['service']
        self.assertEqual(payload['step'], 'title')
        self.assertTrue(payload['settled'])
        self.present('next')
        self.assertEqual(self.screen()['service']['step'], 'tier')
        self.present('back')
        back = self.screen()['service']
        self.assertEqual((back['step'], back['settled']), ('title', True), "back: no second entrance")
        self.present('jump', step='honoree', id=self.h10[7].id)
        self.assertEqual((self.screen()['service']['step'], self.screen()['service']['ref']), ('honoree', self.h10[7].id))
        item = self.ev.ilri_present_state()['item']
        current = next(s for s in item['steps'] if s['status'] == 'current')
        self.assertEqual(current['ref'], self.h10[7].id)
        self.assertEqual(self.screen()['service']['index'], 8)
        self.assertEqual(self.screen()['service']['count'], 15)
        # to the end, step by step
        for _i in range(40):
            after = self.settle_and_next()
            if after['step'] == 'closing':
                break
        self.assertEqual(after['step'], 'closing')
        self.assertEqual(self.screen()['label'], 'Long service · Closing tribute')

    def test_spotlights_move_on_by_themselves_when_set(self):
        event = self.event.sudo()
        event._ilri_screen_set('service', self.h20[0].id, 'honoree')
        started = event._ilri_screen_started()
        screen = event._ilri_screen_parse()
        later = event._ilri_service_now(screen, started + timedelta(seconds=40))
        self.assertEqual(later['id'], self.h20[0].id, "off by default: the presenter moves on")
        self.present('auto', on=True)
        self.assertEqual(event._ilri_service_now(screen, started + timedelta(seconds=40))['id'], self.h20[2].id)
        far = event._ilri_service_now(screen, started + timedelta(seconds=999))
        self.assertEqual((far['step'], far['id']), ('honoree', self.h20[-1].id), "stops at the tier's last honoree")

    def test_one_top_honoree_and_tribute_length(self):
        with self.assertRaises(ValidationError):
            self.h20[0].is_top_honoree = True
        with self.assertRaises(ValidationError):
            self.h20[1].tribute = 'x' * 161

    def test_managers_only(self):
        with self.assertRaises(AccessError):
            self.env['event.service.honoree'].with_user(self.user).create({'tier_id': self.t10.id, 'name': 'X'})
        with self.assertRaises(AccessError):
            self.env['event.service.tier'].with_user(self.user).search([])
        with self.assertRaises(AccessError):
            self.event.with_user(self.user).ilri_present_action('present', 'service', 0)

    @mute_logger('odoo.http')
    def test_photo_with_the_display_key_and_consent_only(self):
        honoree = self.h10[0]
        person = self.event.sudo()._ilri_screen_service_data('honoree', honoree.id)['person']
        self.assertTrue(person['photo'].startswith('honoree/%s/' % honoree.id))
        self.assertEqual(person['crop'], {'x': 50, 'y': 50, 'zoom': 1})
        self.assertFalse(self.event.sudo()._ilri_screen_service_data('honoree', self.h10[1].id)['person']['photo'])
        path = '/event/%s/screen/image/%s?key=%s' % (self.slug, person['photo'], self.key)
        self.assertEqual(self.url_open(path).status_code, 200)
        honoree.consent_to_display = False
        self.assertEqual(self.url_open(path).status_code, 404)

    def test_import_from_spreadsheet(self):
        from openpyxl import Workbook
        book = Workbook()
        sheet = book.active
        sheet.append(['Name', 'Email or ticket number', 'Position', 'Department', 'Start year', 'Tier', 'Tribute', 'Consent'])
        sheet.append([None, self.inside[1].email or '%04d' % self.inside[1].id, 'Driver', 'Transport', 2001, '25 years',
                      'Twenty-five years at the wheel.', 'yes'])
        sheet.append(['Free Name', None, 'Cook', None, 2016, '10 years', 'y' * 200, None])
        sheet.append([None, 'nobody@nowhere.org', None, None, None, '10 years', None, None])
        sheet.append(['No Tier', None, None, None, 2010, None, None, None])
        out = io.BytesIO()
        book.save(out)
        wizard = self.env['event.service.import'].with_user(self.manager).create(
            {'event_id': self.event.id, 'file': base64.b64encode(out.getvalue())})
        wizard.action_import()
        self.assertIn('2 honorees imported', wizard.result)
        self.assertIn('Row 4', wizard.result)
        self.assertIn('Row 5', wizard.result)
        self.assertIn('cut to 160', wizard.result)
        tier25 = self.event.ilri_service_tier_ids.filtered(lambda t: t.name == '25 years')
        self.assertEqual(tier25.years, 25, "a new tier from the sheet")
        matched = tier25.honoree_ids
        self.assertEqual((matched.registration_id, matched.name, matched.consent_to_display),
                         (self.inside[1], self.inside[1].name, True))
        free = self.t10.honoree_ids.filtered(lambda h: h.name == 'Free Name')
        self.assertEqual((len(free.tribute), free.consent_to_display), (160, False))

    def test_big_screen_every_step_skip_and_calm(self):
        self.h20[1].write({'absent': True, 'on_behalf': 'Paul Odhiambo'})
        event = self.event.sudo()
        payloads = []
        for step, ref in self.steps():
            event._ilri_screen_set('service', ref, step)
            payloads.append(event._ilri_screen_payload())
        absent = next(p for p in payloads if p['service'].get('person', {}).get('id') == self.h20[1].id)
        settled = json.loads(json.dumps(absent))
        settled['service']['settled'] = True
        together15 = next(p for p in payloads if p['service']['step'] == 'together' and p['service']['ref'] == self.t10.id)
        top = next(p for p in payloads if p['service']['step'] == 'top')
        closing = payloads[-1]
        path = '/event/%s/screen?key=%s' % (self.slug, self.key)
        code = """(async () => {
            const fail = (m) => { throw new Error(m); };
            const last = () => { const s = document.querySelectorAll('#c_screen > section.s-scene'); return s[s.length - 1]; };
            const frame = () => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r)));
            for (const p of %(payloads)s) {
                window.ilriScreenRender(p);
                if (!last().textContent.trim()) { fail('blank ' + p.service.step); }
            }
            // an absent honoree: the line; mid-animation, then skipped to the final state in place
            window.ilriScreenRender(%(absent)s);
            const spot = last();
            if (!spot.textContent.includes('Receiving on their behalf: Paul Odhiambo')) { fail('no on-behalf line'); }
            if (getComputedStyle(spot.querySelector('.s-ls-tribute span:last-child')).opacity === '1') { fail('tribute already in'); }
            window.ilriScreenRender(%(settled)s);
            if (last() !== spot) { fail('skip redrew the scene'); }
            await frame();
            for (const el of spot.querySelectorAll('.s-ls-print, .s-ls-stamp, .s-ls-first, .s-ls-last, .s-ls-tribute span, .s-ls-behalf')) {
                if (getComputedStyle(el).opacity !== '1') { fail('skip: not final ' + el.className); }
            }
            if (spot.querySelector('.s-ls-end').textContent !== String(%(year)s)) { fail('skip: the years did not land'); }
            // 15 honorees together: pages of 8
            window.ilriScreenRender(%(together)s);
            const grid = last().querySelector('.s-ls-grid');
            if (!grid.classList.contains('is-paged') || grid.children.length !== 8) { fail('15 together: ' + grid.children.length); }
            // the top honoree: dark
            window.ilriScreenRender(%(top)s);
            if (!last().classList.contains('is-dark') || !last().textContent.includes('longest-serving')) { fail('top not dark'); }
            // closing: the total
            window.ilriScreenRender(Object.assign({}, %(closing)s, {service: Object.assign({}, %(closing)s.service, {settled: true})}));
            if (last().querySelector('.s-ls-total').textContent !== String(%(total)s)) { fail('total'); }
            // Calm mode: only 300 ms fades
            window.ilriScreenRender(Object.assign({}, %(absent)s, {calm: true, seq: 999}));
            window.ilriScreenRender(Object.assign({}, %(top)s, {calm: true}));
            await new Promise((r) => setTimeout(r, 30));
            for (const a of last().getAnimations({subtree: true})) {
                if (!a.animationName) { continue; }   // the scene's crossfade (a transition) is a fade already
                if (a.animationName !== 's-calm-fade') { fail('calm: ' + a.animationName); }
                if (a.effect.getTiming().duration > 300) { fail('calm: longer than 300 ms'); }
            }
            console.log('test successful');
        })().catch((e) => console.error(e.message));
        """ % {'payloads': json.dumps(payloads), 'absent': json.dumps(absent), 'settled': json.dumps(settled),
               'together': json.dumps(together15), 'top': json.dumps(top), 'closing': json.dumps(closing),
               'year': self.event._ilri_event_year(), 'total': 31 + 8 * 20 + 15 * 10}
        self.browser_js(path, code, ready="!!window.ilriScreenRender")
