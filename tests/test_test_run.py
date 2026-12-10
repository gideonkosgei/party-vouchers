"""Test runs: training for scanning staff that never touches the real event or any existing ticket.

* test tickets (Test Guest 01..N, TEST-0001 codes) scan exactly as on the day;
* a real ticket scanned during a run is evaluated on a test overlay: no real field changes;
* everything a run made is hidden from real screens and deleted when it ends (manual or automatic),
  hard-scoped by test_run_id AND is_test;
* real tokens, short codes, barcodes and ticket content are identical before and after a run.
"""
import hashlib
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged

from odoo.addons.ilri_event_voucher.models.test_run import INCLUDE_TEST, TEST_OP


class TestRunCommon:

    @classmethod
    def _setup_event(cls):
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now + timedelta(days=3), 'date_end': now + timedelta(days=3, hours=6),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 2, 'ilri_voucher_layout': 'one_qr',
        })
        Registration = cls.env['event.registration']
        cls.amy = Registration.create({'event_id': cls.event.id, 'name': 'Amy Real', 'state': 'open',
                                       'drink_preference': 'beer', 'meal_preference': 'veg'})
        cls.ben = Registration.create({'event_id': cls.event.id, 'name': 'Ben Real', 'state': 'open'})
        Station = cls.env['ilri.voucher.station']
        cls.gate = Station.create({'name': 'Gate T', 'station_type': 'gate', 'event_id': cls.event.id})
        cls.food = Station.create({'name': 'Food T', 'station_type': 'food', 'serves': 'plate',
                                   'event_id': cls.event.id})
        cls.bar = Station.create({'name': 'Bar T', 'station_type': 'bar', 'event_id': cls.event.id})
        cls.manager = new_test_user(cls.env, login='ilri_tr_manager', name='Mary Manager',
                                    groups='base.group_user,event.group_event_manager')
        cls.desk = new_test_user(cls.env, login='ilri_tr_desk',
                                 groups='base.group_user,event.group_event_registration_desk')
        cls.TestRun = cls.env['event.test.run'].with_user(cls.manager)

    def start(self, **values):
        return self.TestRun.ilri_start(self.event.id, dict({'test_ticket_count': 3}, **values))

    def scan(self, reg_or_code, station, **kw):
        code = reg_or_code if isinstance(reg_or_code, str) else reg_or_code._ilri_token('admit').token
        return self.env['ilri.voucher.redemption'].with_user(self.manager).redeem(
            code, None, station.id, event_id=self.event.id, source='camera', **kw)

    def real_snapshot(self):
        """Everything of the real tickets that must never change."""
        Token = self.env['ilri.voucher.token'].sudo().with_context(active_test=False)
        regs = self.env['event.registration'].sudo().search([('event_id', '=', self.event.id)], order='id')
        tokens = Token.search([('registration_id', 'in', regs.ids)], order='id')
        names = [n for n in self.env['ilri.voucher.redemption']._ilri_overlay_fields() if n != 'message_main_attachment_id']
        return {
            'tokens': [(t.id, t.token, t.active, t.kind, t.short_code) for t in tokens],
            'regs': [(r.id, r.barcode, r.write_date, tuple(str(r[n]) for n in names),
                      r.meal_count, r.dessert_count, r.drinks_count, r.plate_used, r.dessert_used) for r in regs],
            'scans': self.env['ilri.voucher.redemption'].sudo().search_count([]),
        }


@tagged('post_install', '-at_install')
class TestTestRun(TestRunCommon, TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_event()
        cls.amy._ilri_token('admit')
        cls.ben._ilri_token('admit')

    def tickets(self, run):
        return run._ilri_records()['event.registration'].sorted('test_number')

    # ------------------------------------------------------------ start: rights, rules, tickets
    def test_start_makes_test_tickets_hidden_everywhere_no_mail(self):
        mails = self.env['mail.mail'].sudo().search_count([])
        before = self.env['event.registration'].search_count([('event_id', '=', self.event.id)])
        run = self.start(name='Bar staff training')
        self.assertEqual((run.state, run.started_by, run.allow_real_tickets), ('running', self.manager, True))
        self.assertAlmostEqual(run.ends_at, run.started_at + timedelta(hours=2), delta=timedelta(seconds=5))
        tickets = self.tickets(run)
        self.assertEqual(tickets.mapped('name'), ['Test Guest 01', 'Test Guest 02', 'Test Guest 03'])
        self.assertTrue(all(tickets.mapped('is_test')))
        self.assertEqual(tickets.test_run_id, run)
        self.assertEqual(tickets[0]._ilri_ticket_code(), 'TEST-0001')
        token = tickets[0]._ilri_token('admit')
        self.assertTrue(token.short_code.startswith('TEST-'))
        # hidden from every normal search, count, group and the dashboard
        Registration = self.env['event.registration']
        self.assertEqual(Registration.search_count([('event_id', '=', self.event.id)]), before)
        self.assertFalse(Registration.search([('name', 'ilike', 'Test Guest')]))
        self.event.invalidate_recordset()
        self.assertEqual(self.event._ilri_dashboard()['kpi']['registered'], before)
        pool = self.env['event.raffle']._ilri_pool_search(self.event, {
            'pool_mode': 'all', 'selected_ids': [], 'pool_domain': '', 'must_be_checked_in': False,
            'exclude_previous_winners': False, 'include_comps': True}, self.env['event.raffle.draw'])
        self.assertFalse(pool & tickets)
        self.assertEqual(self.env['mail.mail'].sudo().search_count([]), mails, "no ticket email for test tickets")
        self.assertIn('Bar staff training', self.event.message_ids[0].body)

    def test_managers_only_and_one_run_at_a_time(self):
        with self.assertRaises(AccessError):
            self.env['event.test.run'].with_user(self.desk).ilri_start(self.event.id, {})
        run = self.start()
        with self.assertRaisesRegex(UserError, 'already running'):
            self.start()
        with self.assertRaises(AccessError):
            run.with_user(self.desk).ilri_end('CLEAR')

    def test_window_rule_and_override(self):
        now = fields.Datetime.now()
        self.event.write({'date_begin': now + timedelta(minutes=20), 'date_end': now + timedelta(hours=5)})
        with self.assertRaisesRegex(UserError, '30 minutes before'):
            self.start()
        with self.assertRaisesRegex(UserError, 'reason'):
            self.start(override=True)
        run = self.start(override=True, override_reason='Late volunteers')
        self.assertEqual(run.override_reason, 'Late volunteers')
        self.assertIn('Late volunteers', self.event.message_ids[0].body)
        run.ilri_end('CLEAR')
        self.event.write({'date_begin': now - timedelta(days=2), 'date_end': now - timedelta(days=1)})
        self.assertFalse(self.TestRun._ilri_window_blocked(self.event), "after the event: allowed again")

    # ------------------------------------------------------------ test tickets end to end
    def test_test_ticket_end_to_end_and_clear(self):
        real = self.real_snapshot()
        run = self.start()
        guest = self.tickets(run)[0]
        code = guest._ilri_token('admit').short_code
        r = self.scan(code, self.gate)
        self.assertEqual((r['status'], r['title']), ('checked_in', 'WELCOME, TEST'))
        self.assertTrue(r['subtitle'].startswith('Practice only · '), r['subtitle'])
        self.assertEqual(r['test_mode']['top'], 'TRAINING MODE · NOTHING IS REALLY SERVED')
        self.assertTrue(r['attendee']['is_test'])
        r = self.scan(code, self.food)
        self.assertEqual(r['title'], 'PLATE SERVED')
        r = self.scan(code, self.food)
        self.assertEqual(r['title'], 'PLATE ALREADY SERVED')
        scans = run._ilri_records()['ilri.voucher.redemption']
        self.assertTrue(scans and all(scans.mapped('is_test')))
        self.assertFalse(self.env['ilri.voucher.redemption'].search([('event_id', '=', self.event.id)]),
                         "real searches never see test scans")
        self.assertEqual(self.event._ilri_dashboard()['kpi']['meals_served'], 0)
        counts = run._ilri_counts()
        self.assertEqual((counts['tickets'], counts['scans']), (3, 3))
        with self.assertRaisesRegex(UserError, 'CLEAR'):
            run.ilri_end('clear please')
        run.with_user(self.manager).ilri_end('CLEAR')
        self.assertEqual(run.state, 'ended')
        self.assertEqual(run.summary, '3 scans · cleared by Mary Manager')
        self.assertFalse(self.env['event.registration'].with_context(**{INCLUDE_TEST: True}).search(
            [('test_run_id', '=', run.id)]))
        self.assertFalse(self.env['ilri.voucher.redemption'].with_context(**{INCLUDE_TEST: True}).search(
            [('test_run_id', '=', run.id)]))
        self.assertFalse(self.env['ilri.voucher.token'].sudo().with_context(active_test=False).search(
            [('short_code', '=like', 'TEST-%')]))
        self.assertEqual(self.real_snapshot(), real)

    def test_test_ticket_is_not_a_ticket_outside_the_run(self):
        run = self.start(station_ids=[self.bar.id])
        code = self.tickets(run)[0]._ilri_token('admit').short_code
        r = self.scan(code, self.gate)   # the gate is not in the run: a real scan
        self.assertEqual(r['status'], 'invalid_code')
        self.assertFalse(r.get('test_mode'))
        r = self.scan(code, self.bar)
        self.assertTrue(r.get('test_mode'))
        self.assertNotEqual(r['status'], 'invalid_code')

    # ------------------------------------------------------------ real tickets: the overlay
    def test_real_ticket_overlay_changes_nothing_real(self):
        real = self.real_snapshot()
        run = self.start()
        r = self.scan(self.amy, self.gate)
        self.assertEqual((r['status'], r['title']), ('checked_in', 'WELCOME, AMY'))
        self.assertFalse(r['attendee']['is_test'])
        r = self.scan(self.amy, self.gate)
        self.assertEqual(r['status'], 'already_checked_in', "the overlay remembers the practice check-in")
        r = self.scan(self.amy, self.food)
        self.assertEqual(r['title'], 'PLATE SERVED')
        r = self.scan(self.amy, self.food)
        self.assertEqual(r['title'], 'PLATE ALREADY SERVED')
        r = self.scan(self.amy, self.bar, quantity=1, beverage='beer')
        self.assertEqual(r['status'], 'drink_redeemed')
        self.amy.invalidate_recordset()
        self.assertEqual((self.amy.state, self.amy.meal_count, self.amy.drinks_count, self.amy.plate_used),
                         ('open', 0, 0, False))
        self.assertFalse(self.amy.drink_choice_locked)
        self.assertEqual(self.real_snapshot(), real, "no real field, token or scan changed")
        overlay = run._ilri_records()['ilri.voucher.redemption']
        self.assertTrue(overlay and not overlay.registration_id and overlay.test_registration_id == self.amy)
        # Ben is untouched by Amy's practice
        self.assertEqual(self.scan(self.ben, self.gate)['status'], 'checked_in')
        run.ilri_end('CLEAR')
        self.assertEqual(self.real_snapshot(), real)
        # after the run the real ticket works normally: the first real scan succeeds
        r = self.scan(self.amy, self.gate)
        self.assertEqual((r['status'], r.get('test_mode')), ('checked_in', None))
        self.assertFalse(r['subtitle'].startswith('Practice'))
        self.assertEqual(self.scan(self.amy, self.food)['title'], 'PLATE SERVED')
        self.amy.invalidate_recordset()
        self.assertEqual((self.amy.state, self.amy.meal_count), ('done', 1))

    def test_real_tickets_not_allowed(self):
        self.start(allow_real_tickets=False)
        real = self.real_snapshot()
        r = self.scan(self.amy, self.gate)
        self.assertEqual((r['status'], r['title']), ('invalid_code', 'NOT A TEST TICKET'))
        self.assertTrue(r['subtitle'].startswith('Practice only · '))
        self.assertEqual(self.real_snapshot(), real)

    def test_undo_on_the_overlay(self):
        real = self.real_snapshot()
        self.start()
        r = self.scan(self.amy, self.food)
        self.assertEqual(r['title'], 'PLATE SERVED')
        undone = self.env['ilri.voucher.redemption'].with_user(self.manager).undo(r['redemption_id'])
        self.assertEqual(undone['status'], 'undone')
        self.assertTrue(undone['subtitle'].startswith('Practice only · '))
        self.assertEqual(self.scan(self.amy, self.food)['title'], 'PLATE SERVED', "the undo freed the plate")
        self.assertEqual(self.real_snapshot(), real)

    # ------------------------------------------------------------ reset, auto end
    def test_reset_keeps_test_tickets(self):
        run = self.start()
        guest = self.tickets(run)[0]
        code = guest._ilri_token('admit').short_code
        self.scan(code, self.gate)
        self.scan(code, self.food)
        self.scan(self.amy, self.gate)
        self.assertEqual(run.with_user(self.manager).ilri_reset_scans(), 3)
        self.assertEqual(run.state, 'running')
        self.assertEqual(len(self.tickets(run)), 3)
        self.assertEqual(guest.state, 'open')
        self.assertFalse(run.overlay_vals)
        self.assertEqual(self.scan(code, self.gate)['status'], 'checked_in', "fresh again")
        self.assertEqual(self.scan(self.amy, self.gate)['status'], 'checked_in')

    def test_auto_end_deletes_only_test_records(self):
        real = self.real_snapshot()
        regs = self.env['event.registration'].search_count([])
        run = self.start()
        self.scan(self.tickets(run)[0]._ilri_token('admit').short_code, self.gate)
        self.scan(self.amy, self.gate)
        run.sudo().ends_at = fields.Datetime.now() - timedelta(minutes=1)
        self.env['event.test.run']._cron_auto_end()
        self.assertEqual(run.state, 'ended')
        self.assertEqual(run.summary, '2 scans · auto-ended')
        self.assertIn(self.manager.partner_id, self.event.message_ids[0].partner_ids)
        self.assertEqual(self.env['event.registration'].search_count([]), regs)
        self.assertEqual(self.real_snapshot(), real)
        # a scan after the end time is real even before the cron runs
        run2 = self.start()
        run2.sudo().ends_at = fields.Datetime.now() - timedelta(minutes=1)
        r = self.scan(self.amy, self.gate)
        self.assertFalse(r.get('test_mode'))
        self.assertEqual(run2.state, 'ended')

    # ------------------------------------------------------------ never touch a real ticket
    def test_guard_and_codes(self):
        run = self.start(test_ticket_count=5)
        real_codes = set(self.env['ilri.voucher.token'].sudo().with_context(active_test=False).search(
            [('registration_id', 'in', (self.amy | self.ben).ids)]).mapped('short_code'))
        test_codes = {t._ilri_token('admit').short_code for t in self.tickets(run)}
        self.assertEqual(len(test_codes), 5)
        self.assertTrue(all(c.startswith('TEST-') for c in test_codes))
        self.assertFalse(test_codes & real_codes)
        with self.assertRaisesRegex(UserError, 'real attendee'):
            self.amy.with_context(**{TEST_OP: True}).write({'name': 'Changed'})
        with self.assertRaisesRegex(UserError, 'real attendee'):
            self.amy.with_context(**{TEST_OP: True}).unlink()
        token = self.amy._ilri_token('admit')
        with self.assertRaisesRegex(UserError, 'real ticket'):
            token.with_context(**{TEST_OP: True}).write({'active': False})
        with self.assertRaisesRegex(UserError, 'not this test run'):
            run._ilri_delete({**run._ilri_records(), 'event.registration': self.amy})

    def test_phone_joins_and_leaves_the_run(self):
        scanner = self.env['ilri.voucher.scanner'].sudo().create({'name': 'Phone 1', 'event_id': self.event.id,
                                                                   })
        session = self.env['ilri.voucher.scanner.session'].sudo().create({
            'scanner_id': scanner.id, 'station_id': self.gate.id, 'token_hash': 'x' * 64})
        self.assertEqual(session._ilri_sync_test_run(self.gate), (self.env['event.test.run'], False))
        run = self.start()
        self.assertEqual(session._ilri_sync_test_run(self.gate)[0], run.sudo())
        self.assertEqual(session.test_run_id, run)
        run.ilri_end('CLEAR')
        found, notice = session._ilri_sync_test_run(self.gate)
        self.assertFalse(found)
        self.assertEqual(notice, "Test run ended. You're now scanning for real.")
        self.assertFalse(session.test_run_id)
        self.assertFalse(session._ilri_sync_test_run(self.gate)[1], "said once")


@tagged('post_install', '-at_install')
class TestTestRunTickets(TestRunCommon, HttpCase):
    """The ticket PDF: test tickets carry the TEST watermark; real tickets' content is identical after a run."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_event()
        cls.amy._ilri_token('admit')

    def _html(self, regs):
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        html = self.env['ir.actions.report'].with_context(**{INCLUDE_TEST: True})._render_qweb_html(
            report.report_name, regs.ids)[0]
        return html.decode() if isinstance(html, bytes) else html

    def test_watermark_and_real_ticket_unchanged(self):
        before = hashlib.sha256(self._html(self.amy).encode()).hexdigest()
        self.assertNotIn('o_ilri_pt_test', self._html(self.amy))
        run = self.start()
        tickets = run._ilri_records()['event.registration']
        html = self._html(tickets)
        self.assertEqual(html.count('o_ilri_pt_test_mark'), 3)
        self.assertIn('TEST-0002', html)
        action = run.action_print_test_tickets()
        self.assertEqual(action['type'], 'ir.actions.report')
        self.scan(self.amy, self.gate)
        run.ilri_reset_scans()
        self.scan(self.amy, self.food)
        run.ilri_end('CLEAR')
        self.assertEqual(hashlib.sha256(self._html(self.amy).encode()).hexdigest(), before)
