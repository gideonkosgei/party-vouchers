from datetime import datetime

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestScansAndComps(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        # scans in a test run share one timestamp (no repeat-scan window), and test events lie in the future
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        cls.event = cls.env['event.event'].create({
            'ilri_voucher_layout': 'separate',   # these tests use the tear-off vouchers
            'name': 'Staff Party', 'date_begin': datetime(2030, 12, 13, 13), 'date_end': datetime(2030, 12, 13, 20),
            'ilri_drinks_allowance': 2,
        })
        cls.other_event = cls.env['event.event'].create({
            'ilri_voucher_layout': 'separate',   # these tests use the tear-off vouchers
            'name': 'Other Party', 'date_begin': datetime(2030, 12, 20, 13), 'date_end': datetime(2030, 12, 20, 20),
        })
        cls.reg = cls.env['event.registration'].create({'event_id': cls.event.id, 'name': 'Amina', 'state': 'open'})
        cls.desk = new_test_user(cls.env, login='ilri_scan_desk',
                                 groups='base.group_user,event.group_event_registration_desk')
        cls.manager = new_test_user(cls.env, login='ilri_scan_mgr', groups='base.group_user,event.group_event_manager')
        cls.Scan = cls.env['ilri.voucher.redemption']

    def _scan(self, code, voucher_type=None, station=None, user=None):
        extra = {'quantity': 1, 'beverage': 'juice_soda'} if code.endswith('-DRINKS') else {}
        return self.Scan.with_user(user or self.desk).redeem(code, voucher_type, station.id if station else None,
                                                             **extra)

    def _log(self):
        return self.Scan.search([('registration_id', '=', self.reg.id)], order='id')

    def test_rejected_scans_are_logged_with_reason(self):
        self.assertEqual(self._scan(self.reg.barcode + '-MEAL')['state'], 'valid')
        result = self._scan(self.reg.barcode + '-MEAL')
        self.assertEqual((result['state'], result['reason']), ('rejected', 'already_redeemed'))
        self._scan(self.reg.barcode + '-DRINKS')
        self._scan(self.reg.barcode + '-DRINKS')
        result = self._scan(self.reg.barcode + '-DRINKS')
        self.assertEqual((result['reason'], result['remaining']), ('allowance_exhausted', 0))
        self.assertEqual(self._log().mapped('state'), ['valid', 'rejected', 'valid', 'valid', 'rejected'])
        self.assertEqual(self._log()[1].scanned_code, self.reg.barcode + '-MEAL')
        self.assertEqual(self._log().mapped('user_id'), self.desk)
        # rejected scans do not count
        self.assertEqual((self.reg.meal_count, self.reg.drinks_count), (1, 2))

        bad = self._scan('nonsense-MEAL')
        self.assertEqual(bad['reason'], 'invalid_code')
        self.assertTrue(self.Scan.search([('scanned_code', '=', 'nonsense-MEAL'), ('state', '=', 'rejected')]))

    def test_wrong_event_and_check_in_required(self):
        station = self.env['ilri.voucher.station'].create({
            'name': 'Other bar', 'station_type': 'bar', 'event_id': self.other_event.id})
        self.assertEqual(self._scan(self.reg.barcode + '-DRINKS', station=station)['reason'], 'wrong_event')
        self.event.ilri_require_checkin = True
        self.assertEqual(self._scan(self.reg.barcode + '-MEAL')['reason'], 'not_checked_in')
        gate = self.env['ilri.voucher.station'].create({'name': 'Gate 2', 'station_type': 'gate'})
        self.assertEqual(self._scan(self.reg.barcode, station=gate)['voucher_type'], 'checkin')
        self.assertEqual(self._scan(self.reg.barcode + '-MEAL')['state'], 'valid')

    def test_station_staff_list_and_memory(self):
        station = self.env['ilri.voucher.station'].create({
            'name': 'VIP bar', 'station_type': 'bar', 'user_ids': [(4, self.manager.id)]})
        self.assertEqual(self._scan(self.reg.barcode + '-DRINKS', station=station)['reason'], 'wrong_station')
        with self.assertRaises(AccessError):
            self.Scan.with_user(self.desk).set_scanner_station(station.id)
        bar = self.env['ilri.voucher.station'].create({'name': 'Bar 7', 'station_type': 'bar'})
        self.Scan.with_user(self.desk).set_scanner_station(bar.id)
        self.assertEqual(self.desk.ilri_station_id, bar)
        state = self.Scan.with_user(self.desk).get_scanner_state()
        self.assertEqual(state['station_id'], bar.id)
        self.assertNotIn(station.id, [s['id'] for s in state['stations']])

    def test_scans_are_read_only(self):
        self._scan(self.reg.barcode + '-MEAL')
        scan = self._log()
        with self.assertRaises(AccessError):
            scan.with_user(self.manager).write({'state': 'rejected'})
        with self.assertRaises(AccessError):
            scan.with_user(self.manager).unlink()
        with self.assertRaises(AccessError):
            self.Scan.with_user(self.manager).create({'registration_id': self.reg.id, 'kind': 'meal'})
        # desk staff only see their own scans; managers see all
        self.assertEqual(self.Scan.with_user(self.manager).search_count([('id', '=', scan.id)]), 1)
        other_desk = new_test_user(self.env, login='ilri_scan_desk2',
                                   groups='base.group_user,event.group_event_registration_desk')
        self.assertEqual(self.Scan.with_user(other_desk).search_count([('id', '=', scan.id)]), 0)

    def test_check_in_desk_scans_are_logged(self):
        result = self.env['event.registration'].with_user(self.desk).register_attendee(self.reg.barcode, self.event.id)
        self.assertEqual(result['status'], 'confirmed_registration')
        self.env['event.registration'].with_user(self.desk).register_attendee(self.reg.barcode, self.event.id)
        self.assertEqual([(s.kind, s.state, s.reject_reason) for s in self._log()],
                         [('checkin', 'valid', False), ('checkin', 'rejected', 'already_redeemed')])

    def _comp_wizard(self, **values):
        return self.env['ilri.voucher.comp.wizard'].with_user(self.manager).create(dict({
            'event_id': self.event.id, 'category': 'performer', 'approved_by': self.manager.id,
            'meals_per_person': 1, 'drinks_per_person': 3,
        }, **values))

    def test_comp_named_guests(self):
        wizard = self._comp_wizard(issue_mode='named', line_ids=[
            (0, 0, {'name': 'DJ Kim', 'email': 'dj@example.org'}), (0, 0, {'name': 'MC Lee'})])
        # comp guests are served like everyone: the event's 1 meal and 2 drinks (the wizard's 1/3 are ignored)
        self.assertEqual(wizard.summary,
                         'Generates 2 comp ticket(s) · served like everyone: 1 meal(s) and up to 2 drinks each')
        action = wizard.action_generate_print()
        comps = self.env['event.registration'].browse(action['context']['active_ids'])
        self.assertEqual(comps.mapped('name'), ['DJ Kim', 'MC Lee'])
        self.assertTrue(all(comps.mapped('is_comp')))
        self.assertEqual(comps.mapped('state'), ['open', 'open'])
        self.assertEqual((comps.mapped('meal_allowance'), comps.mapped('drinks_allowance')), ([1, 1], [2, 2]))
        self.assertEqual((comps.mapped('comp_extra_meals'), comps.mapped('comp_extra_drinks')), ([0, 0], [0, 0]))
        batch = comps.comp_batch_id
        self.assertEqual((batch.recipient_count, batch.meals_total, batch.drinks_total), (2, 2, 4))
        # they follow the event's allowance when it changes, like any attendee
        self.event.ilri_drinks_allowance = 3
        self.assertEqual(comps.mapped('drinks_allowance'), [3, 3])
        self.event.ilri_drinks_allowance = 2
        # comps count toward the dashboard totals: 1 regular attendee (1 meal, 2 drinks) + 2 comps
        kpi = self.env['event.event'].with_user(self.manager).get_voucher_dashboard(self.event.id)['kpi']
        self.assertEqual((kpi['registered'], kpi['comps'], kpi['meals_allowed'], kpi['drinks_allowed']), (3, 2, 3, 6))
        # COMP badge on the ticket
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        html = report._render_qweb_html(report.report_name, comps[:1].ids)[0].decode()
        self.assertIn('o_ilri_comp_badge', html)

    def test_comp_batch_and_existing(self):
        wizard = self._comp_wizard(issue_mode='batch', batch_label='Band', batch_count=3)
        comps = self.env['event.registration'].browse(wizard.action_generate_print()['context']['active_ids'])
        self.assertEqual(comps.mapped('name'), ['Band #1', 'Band #2', 'Band #3'])
        wizard = self._comp_wizard(issue_mode='existing', registration_id=self.reg.id, meals_per_person=0,
                                   drinks_per_person=2)
        wizard.action_generate_print()
        self.assertFalse(self.reg.is_comp)
        self.assertEqual((self.reg.meal_allowance, self.reg.drinks_allowance), (1, 4))

    def test_remove_comp_added_by_mistake(self):
        tokens = self.reg.ilri_token_ids.read(['token', 'short_code'])
        self.assertFalse(self.reg.ilri_attendee_detail()['removable_comp'])
        self._comp_wizard(issue_mode='existing', registration_id=self.reg.id, meals_per_person=1,
                          drinks_per_person=1).action_generate_print()
        self._comp_wizard(issue_mode='existing', registration_id=self.reg.id, meals_per_person=0,
                          drinks_per_person=2).action_generate_print()
        self.assertEqual((self.reg.meal_allowance, self.reg.drinks_allowance), (2, 5))
        self.assertEqual(self.reg.ilri_attendee_detail()['removable_comp'], '+2 drinks')
        with self.assertRaises(AccessError):
            self.reg.with_user(self.desk).action_ilri_remove_comp()
        # the latest one goes; the earlier one stays
        self.reg.with_user(self.manager).action_ilri_remove_comp()
        self.assertEqual((self.reg.meal_allowance, self.reg.drinks_allowance), (2, 3))
        self.assertEqual(self.reg.comp_batch_id.drinks_per_person, 1)
        self.assertIn('Comp allowance removed', self.reg.message_ids[0].body)
        self.assertEqual(self.reg.ilri_attendee_detail()['removable_comp'], '+1 meal, +1 drink')
        self.reg.with_user(self.manager).action_ilri_remove_comp()
        self.assertEqual((self.reg.meal_allowance, self.reg.drinks_allowance), (1, 2))
        self.assertFalse(self.reg.comp_batch_id)
        self.assertFalse(self.env['ilri.voucher.comp.batch'].search([('registration_ids', 'in', self.reg.id)]))
        self.assertEqual(self.reg.ilri_token_ids.read(['token', 'short_code']), tokens, "same QR codes")
        with self.assertRaises(UserError):
            self.reg.with_user(self.manager).action_ilri_remove_comp()

    def test_only_managers_issue_comps(self):
        with self.assertRaises(AccessError):
            self.env['ilri.voucher.comp.wizard'].with_user(self.desk).create({
                'event_id': self.event.id, 'approved_by': self.manager.id})

    def test_comp_email(self):
        wizard = self._comp_wizard(issue_mode='named', line_ids=[(0, 0, {'name': 'DJ Kim', 'email': 'dj@example.org'})])
        action = wizard.action_generate_email()
        self.assertEqual(action['params']['type'], 'success')
        mail = self.env['mail.mail'].search([('email_to', 'ilike', 'dj@example.org')])
        self.assertTrue(mail)
        self.assertTrue(mail.attachment_ids)

    def test_allowances_are_for_managers(self):
        user = new_test_user(self.env, login='ilri_scan_user', groups='base.group_user,event.group_event_user')
        with self.assertRaises(AccessError):
            self.event.with_user(user).write({'ilri_drinks_allowance': 5})
        self.event.with_user(self.manager).write({'ilri_drinks_allowance': 5})
        self.assertEqual(self.reg.drinks_allowance, 5)

    def test_comp_batch_end_to_end(self):
        """Issue a batch, email it, serve its vouchers (drinks with the first-drink question), cancel it."""
        wizard = self._comp_wizard(issue_mode='named', line_ids=[
            (0, 0, {'name': 'DJ Kim', 'email': 'dj@example.org'}), (0, 0, {'name': 'MC Lee', 'email': 'mc@example.org'})])
        wizard.action_generate_email()
        comps = self.env['event.registration'].search([('event_id', '=', self.event.id), ('is_comp', '=', True)])
        batch = comps.comp_batch_id
        self.assertEqual((len(comps), len(batch), batch.state), (2, 1, 'sent'))
        dj = comps.filtered(lambda r: r.name == 'DJ Kim')
        self.assertTrue(dj.ilri_token_ids, "comps get QR links like everyone else")
        # the bar: first drink asks, then the second
        r = self._scan(dj._ilri_token('drinks').token)   # the QR link token: no answer yet
        self.assertEqual(r['status'], 'choose_drink')
        r = self.Scan.with_user(self.desk).redeem(dj._ilri_token('drinks').token, None, None,
                                                  beverage='beer', quantity=1)
        self.assertEqual(r['status'], 'drink_redeemed')
        self.assertTrue(r['attendee']['is_comp'])
        r = self.Scan.with_user(self.desk).redeem(dj._ilri_token('drinks').token, None, None, quantity=1)
        self.assertEqual(r['status'], 'drink_final')   # 2 drinks, like everyone
        self.assertEqual(self.Scan.browse(r['redemption_id']).is_comp, True)
        r = self._scan(dj.barcode + '-MEAL')
        self.assertEqual(r['status'], 'meal_redeemed')
        self.assertEqual((dj.meal_count, dj.drinks_count), (1, 2))
        # cancelling every guest of the batch cancels the batch
        comps.with_user(self.manager).action_ilri_cancel()
        self.assertEqual(batch.state, 'cancelled')
        r = self._scan(comps.filtered(lambda r: r.name == 'MC Lee').barcode + '-MEAL')
        self.assertEqual(r['status'], 'cancelled')
