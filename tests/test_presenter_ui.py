"""The presenter page in a browser: keyboard and clicker keys, the two-tap confirmation of a step with a side
effect, Freeze blocks Next, Announce and back to where we were, Blank; on a 360×740 phone: no horizontal
scroll, 48px tap targets, the rundown sheet, and a follower's notice and disabled controls."""
from odoo.tests import tagged

from odoo.addons.ilri_event_voucher.tests.test_big_screen import BigScreenCase

HELPERS = """
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const wait = async (cond, what, ms = 10000) => {
        const start = Date.now();
        while (!cond()) {
            if (Date.now() - start > ms) {
                throw new Error('timeout: ' + what);
            }
            await sleep(50);
        }
    };
    const key = (k) => document.body.dispatchEvent(new KeyboardEvent('keydown', {key: k, bubbles: true}));
    const P = () => window.ilriPresenter;
    const S = () => P().state;
    const check = (cond, what) => { if (!cond) { throw new Error('failed: ' + what); } };
"""


class PresenterPageCase(BigScreenCase):

    def setUp(self):
        super().setUp()
        self.category = self._category(self.inside[:3] | self.winner)
        self.event.ilri_rundown_made = True
        self.event.ilri_rundown_ids.unlink()
        Segment = self.env['event.rundown.segment'].with_user(self.manager)
        self.loop = Segment.create({'event_id': self.event.id, 'sequence': 10, 'title': 'Welcome loop',
                                    'type': 'scene_loop', 'scenes': 'idle,photos'})
        self.vote = Segment.create({'event_id': self.event.id, 'sequence': 20, 'title': 'Best dressed',
                                    'type': 'vote_category', 'category_id': self.category.id,
                                    'mc_notes': 'Say Zara slowly', 'planned_time': 20.5})
        self.card = Segment.create({'event_id': self.event.id, 'sequence': 30, 'title': 'Dinner',
                                    'type': 'title_card', 'line': 'Buffet open'})
        self.path = '/event/%s/present' % self.slug

    def run_js(self, body):
        code = "(async () => {" + HELPERS + body + "\nconsole.log('test successful');\n})()" \
               ".catch((e) => console.error(e.message));"
        self.browser_js(self.path, code, ready="!!(window.ilriPresenter && window.ilriPresenter.state)",
                        login=self.manager.login, timeout=90)


@tagged('post_install', '-at_install')
class TestPresenterPage(PresenterPageCase):

    def test_keyboard_confirmation_freeze_and_announce(self):
        loop, vote = self.loop.id, self.vote.id
        self.run_js("""
            await wait(() => S().control.mine, 'drives');
            check(S().rundown.length === 3, 'three segments');
            key('ArrowRight');                                     // Welcome loop
            await wait(() => S().live_segment === %(loop)d, 'loop live');
            check(document.getElementById('p_next').textContent.includes('Best dressed'), 'next names the segment');
            // opening voting needs a second tap: the first only arms the button
            key('PageDown');
            await wait(() => P().armed && P().armed.action === 'next', 'armed');
            check(document.getElementById('p_next').textContent.includes('Tap again to open voting'), 'tap again');
            await sleep(400);
            check(S().live_segment === %(loop)d, 'nothing happened on the first tap');
            key(' ');
            await wait(() => S().live_segment === %(vote)d, 'vote live');
            check(S().context.kind === 'vote' && S().context.phase === 'open', 'voting open');
            check(document.getElementById('p_notes').textContent.includes('Best dressed'), 'notes of the segment');
            check(document.querySelector('.p-notes-text').value === 'Say Zara slowly', 'notes text');
            // Freeze: Next waits
            key('f');
            await wait(() => S().frozen, 'frozen');
            check(document.getElementById('p_next').disabled, 'next disabled while frozen');
            key('ArrowRight');
            key('ArrowRight');
            await sleep(600);
            check(S().context.phase === 'open', 'frozen: voting still open');
            key('F');
            await wait(() => !S().frozen, 'unfrozen');
            // close voting (two taps), then the clicker's Back: live results, voting stays closed
            key('ArrowRight');
            await wait(() => P().armed, 'armed to close');
            key('ArrowRight');
            await wait(() => S().screen.step === 'title', 'title card');
            key('PageUp');
            await wait(() => S().screen.step === 'live', 'back to live results');
            check(S().context.phase === 'closed', 'back never reopens voting');
            // Announce, then back to where we were
            document.querySelector('[data-cmd=announce]').click();
            await wait(() => document.querySelector('#p_dialog form'), 'dialog');
            const form = document.querySelector('#p_dialog form');
            form.title.value = 'Taxi for Jo';
            form.line.value = 'At the gate';
            form.querySelector('button[type=submit]').click();
            await wait(() => S().screen.kind === 'announce' && S().back, 'announcing');
            check(document.getElementById('p_dialog').hidden, 'dialog closed');
            document.querySelector('.p-backto').click();
            await wait(() => S().screen.kind === 'vote' && S().screen.step === 'live', 'back to where we were');
            // Blank and unblank with B
            key('b');
            await wait(() => S().screen.kind === 'blank', 'blank');
            key('B');
            await wait(() => S().screen.kind === 'vote', 'unblank');
        """ % {'loop': loop, 'vote': vote})
        self.assertEqual(self.category._ilri_phase(), 'closed')
        self.assertEqual(self.event.ilri_live_segment_id, self.vote)
        self.assertEqual(self.loop.state, 'done')


@tagged('post_install', '-at_install')
class TestPresenterPhone(PresenterPageCase):
    browser_size = '360x740'

    def test_phone_layout_driving(self):
        self.run_js("""
            await wait(() => S().control.mine, 'drives');
            const fits = () => document.documentElement.scrollWidth <= window.innerWidth;
            check(window.innerWidth === 360, 'phone width ' + window.innerWidth);
            check(fits(), 'no horizontal scroll: ' + document.documentElement.scrollWidth);
            const next = document.getElementById('p_next').getBoundingClientRect();
            check(next.height >= 100 && next.right <= 360, 'big Next button ' + next.height);
            const small = [...document.querySelectorAll('.p-top button, .p-centre button, .p-quick button, #p_sheet_bar')]
                .filter((b) => b.offsetParent && b.getBoundingClientRect().height < 48)
                .map((b) => b.textContent.trim());
            check(!small.length, 'tap targets of 48px: ' + small.join(', '));
            check(!document.getElementById('p_notes_box').open, 'notes collapsed');
            check([...document.querySelectorAll('.p-phone-row button')].map((b) => b.textContent).join('|') === '◀ Back|Blank', 'Back + Blank');
            // the rundown is a bottom sheet
            const sheet = document.getElementById('p_left');
            check(sheet.getBoundingClientRect().top >= 700, 'sheet closed');
            document.getElementById('p_sheet_bar').click();
            await sleep(400);
            const top = sheet.getBoundingClientRect().top;
            check(top < 600 && sheet.getBoundingClientRect().bottom <= 741, 'sheet open: ' + top);
            document.querySelector('[data-preview]').click();
            await wait(() => document.querySelector('[data-go]'), 'preview of a segment');
            document.querySelector('[data-go]').click();               // first tap arms
            await wait(() => document.querySelector('[data-go]').textContent.includes('Tap again'), 'go arms');
            document.querySelector('[data-go]').click();
            await wait(() => S().live_segment, 'went to the segment');
            check(fits(), 'still no horizontal scroll');
        """)
        self.assertEqual(self.event.ilri_live_segment_id, self.loop)

    def test_phone_layout_following(self):
        self.vote.presenter_user_id = self.manager
        # another manager drives from their laptop
        self.event.with_user(self.manager2).ilri_present_state(session='laptop-m2-0001', device='Mac · Chrome')
        self.run_js("""
            await wait(() => S() && !S().control.mine, 'follows');
            check(document.documentElement.scrollWidth <= 360, 'no horizontal scroll');
            const notice = document.querySelector('.p-banner.is-follow').textContent;
            check(notice.includes('Second Manager is presenting'), notice);
            check(notice.includes('Your segment: Best dressed · 20:30'), notice);
            check(document.getElementById('p_next').disabled, 'next disabled');
            check(document.querySelector('.p-next-thumb').textContent.includes('Coming up'), 'coming up');
            check(document.querySelector('.p-qa').disabled, 'quick actions disabled');
            check(document.getElementById('p_role').textContent === 'Following', 'role chip');
            key('ArrowRight');
            await sleep(500);
            check(!S().live_segment, 'keys do nothing for a follower');
            const ask = [...document.querySelectorAll('.p-top button')].find((b) => b.textContent === 'Ask to present');
            check(ask && ask.getBoundingClientRect().height >= 48, 'ask to present');
            check([...document.querySelectorAll('.p-top button')].some((b) => b.textContent === 'Take over now'), 'take over');
            ask.click();
            await wait(() => S().handover && S().handover.kind === 'ask', 'asked');
        """)
        handover = self.event.with_user(self.manager2).ilri_present_state(session='laptop-m2-0001')['handover']
        self.assertEqual((handover['kind'], handover['from_name'], handover['incoming']), ('ask', self.manager.name, True))
        self.assertFalse(self.event.ilri_live_segment_id)
