from datetime import datetime

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestNavigation(TransactionCase):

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
        })
        cls.env['event.registration'].create([
            {'event_id': cls.event.id, 'name': name, 'department': dept}
            for name, dept in [('Zed', 'Genetics'), ('Amy', 'Health'), ('Bob', 'Genetics'), ('Cat', 'Health')]
        ])
        cls.dashboard = cls.env.ref('ilri_event_voucher.action_ilri_voucher_dashboard')

    def test_new_event_staff_land_on_dashboard(self):
        desk = new_test_user(self.env, login='ilri_desk_nav', groups='base.group_user,event.group_event_registration_desk')
        plain = new_test_user(self.env, login='ilri_plain_nav', groups='base.group_user')
        self.assertEqual(desk.action_id.id, self.dashboard.id)
        self.assertFalse(plain.action_id)

    def test_existing_home_action_is_replaced(self):
        other = self.env.ref('event.action_event_view')
        user = new_test_user(self.env, login='ilri_home_nav', groups='base.group_user', action_id=other.id)
        self.assertEqual(user.action_id.id, other.id)
        user.groups_id = [(4, self.env.ref('event.group_event_registration_desk').id)]
        self.assertEqual(user.action_id.id, self.dashboard.id)
        user.action_id = other.id
        self.env['res.users']._ilri_set_dashboard_home()
        self.assertEqual(user.action_id.id, self.dashboard.id)

    def _print_wizard(self, **values):
        return self.env['ilri.event.ticket.print'].with_context(default_event_id=self.event.id).create(
            dict({'event_id': self.event.id}, **values))

    def test_print_batches_sorted_by_name(self):
        wizard = self._print_wizard(range_from=1, range_to=2)
        self.assertEqual(wizard.match_count, 4)
        action = wizard.action_print()
        printed = self.env['event.registration'].browse(action['context']['active_ids'])
        self.assertEqual(printed.mapped('name'), ['Amy', 'Bob'])
        wizard.action_next_batch()
        self.assertEqual((wizard.range_from, wizard.range_to), (3, 4))

    def test_print_not_checked_in(self):
        self.event.registration_ids.filtered(lambda r: r.name == 'Amy').action_set_done()
        wizard = self._print_wizard(scope='not_checked_in', range_from=1, range_to=0)
        action = wizard.action_print()
        printed = self.env['event.registration'].browse(action['context']['active_ids'])
        self.assertEqual(printed.mapped('name'), ['Bob', 'Cat', 'Zed'])
        self.assertEqual(action['report_name'], 'event.event_registration_report_template_full_page_ticket')

    def test_print_individual_ticket(self):
        bob = self.event.registration_ids.filtered(lambda r: r.name == 'Bob')
        action_ref = self.env.ref('ilri_event_voucher.action_ilri_print_single_ticket')
        wizard = self.env['ilri.event.ticket.print'].with_context(default_scope='attendees').create({
            'event_id': self.event.id, 'registration_ids': [(6, 0, bob.ids)]})
        self.assertEqual(wizard.scope, 'attendees')
        self.assertIn('ilri_single_print', action_ref.context)
        action = wizard.action_print()
        self.assertEqual(action['context']['active_ids'], bob.ids)
        # an attendee of another event is never printed
        other = self.event.copy({'name': 'Other'})
        stranger = self.env['event.registration'].create({'event_id': other.id, 'name': 'Eve'})
        wizard.registration_ids = [(4, stranger.id)]
        self.assertEqual(wizard.action_print()['context']['active_ids'], bob.ids)
        wizard.registration_ids = [(6, 0, [])]
        with self.assertRaisesRegex(UserError, 'Choose the attendee'):
            wizard.action_print()

    def test_dashboard_catering(self):
        data = self.env['event.event'].get_voucher_dashboard(self.event.id)
        self.assertEqual(data['catering']['meal'][-1], {'name': 'Not specified', 'count': 4, 'muted': True})
        self.assertEqual(data['catering']['missing'], 4)

    def test_large_ticket_runs_are_chunked(self):
        from unittest.mock import patch
        from odoo.addons.ilri_event_voucher.models import ir_actions_report as mod
        regs = self.env['event.registration'].search([('event_id', '=', self.event.id)])
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        calls = []
        original = type(self.env['ir.actions.report'])._render_qweb_pdf

        def fake_super(self_, report_ref, res_ids=None, data=None):
            if self_.env.context.get('ilri_ticket_chunk'):
                calls.append(list(res_ids))
                return b'%PDF-chunk', 'pdf'
            return original(self_, report_ref, res_ids=res_ids, data=data)

        with patch.object(mod, 'CHUNK_SIZE', 3), \
             patch.object(mod, 'merge_pdf', side_effect=lambda parts: b''.join(parts)), \
             patch.object(type(self.env['ir.actions.report']), '_render_qweb_pdf', fake_super):
            pdf, kind = mod.IrActionsReport._render_qweb_pdf(self.env['ir.actions.report'], report.report_name, regs.ids)
        self.assertEqual(kind, 'pdf')
        self.assertEqual([len(c) for c in calls], [3, 1])
        self.assertEqual(sum(calls, []), regs.ids)
