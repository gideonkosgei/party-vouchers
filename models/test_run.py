"""Test runs: training for scanning staff that never touches the real event.

While a run is running, scans from the stations it includes run in TEST MODE:

* test tickets ("Test Guest 01"...), made when the run starts, behave exactly as on the day;
* a real ticket is evaluated against a test overlay: redeem() runs inside a savepoint that replays this
  run's earlier test scans of that ticket, the answer is kept, and the savepoint is rolled back. Only a
  test scan row (registration_id empty, test_registration_id = the real attendee) is written, so no real
  field (check-in, plate/dessert, drinks, drink choice, tokens...) ever changes.

Every record a run makes carries is_test = True and test_run_id. Searches leave test records out unless
the context asks for them (ilri_include_test), so dashboards, reports, exports, emails, raffle pools, vote
lists and the big screen never see them. Ending a run deletes them, hard-scoped by test_run_id AND
is_test = True; a one-line summary stays in the history.
"""
import logging
from datetime import timedelta

from psycopg2 import sql
from psycopg2.extras import Json

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.osv import expression
from odoo.tools import format_datetime

_logger = logging.getLogger(__name__)

INCLUDE_TEST = 'ilri_include_test'      # context: searches see test records too
TEST_RUN = 'ilri_test_run_id'           # context: the run a scan belongs to
TEST_OP = 'ilri_test_run_op'            # context: a test run operation (start / reset / clear): real records are off limits
LEAD_MINUTES = 30                       # no test run from 30 min before the event until it ends (without the override)
PRACTICE = "Practice only · "
# attendee fields never replayed or compared on the overlay
OVERLAY_SKIP = {'id', 'create_date', 'create_uid', 'write_date', 'write_uid', 'is_test', 'test_run_id', 'test_number'}
TEST_MODELS = ('ilri.voucher.redemption', 'event.vote', 'event.poll.answer', 'event.screen.post', 'event.raffle.draw')


def _mentions_test(domain):
    return any(isinstance(leaf, (list, tuple)) and leaf and isinstance(leaf[0], str)
               and leaf[0].split('.')[0] in ('is_test', 'test_run_id', 'id') for leaf in domain or [])


class IlriTestMixin(models.AbstractModel):
    """is_test / test_run_id, and searches that leave test records out by default."""
    _name = 'ilri.test.mixin'
    _description = 'Test Run Record'
    # the many2one to the attendee: a record made for a test ticket is a test record
    _ilri_test_source = 'registration_id'

    is_test = fields.Boolean('Test record', readonly=True, index=True, copy=False)
    test_run_id = fields.Many2one('event.test.run', 'Test run', readonly=True, index='btree_not_null',
                                  ondelete='set null', copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        run_id = self.env.context.get(TEST_RUN)
        Registration = self.env['event.registration'].sudo().with_context(**{INCLUDE_TEST: True})
        for vals in vals_list:
            if vals.get('is_test'):
                continue
            source = self._ilri_test_source and vals.get(self._ilri_test_source)
            reg = Registration.browse(source) if source else Registration
            if reg and reg.is_test:
                vals.update(is_test=True, test_run_id=reg.test_run_id.id)
            elif run_id and self._name == 'ilri.voucher.redemption':
                vals.update(is_test=True, test_run_id=run_id)
        return super().create(vals_list)

    @api.model
    def _search(self, domain, *args, **kwargs):
        if not self.env.context.get(INCLUDE_TEST) and not _mentions_test(domain):
            domain = expression.AND([list(domain or []), [('is_test', '=', False)]])
        return super()._search(domain, *args, **kwargs)


class EventTestRun(models.Model):
    _name = 'event.test.run'
    _description = 'Scanner Test Run'
    _order = 'started_at desc, id desc'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    name = fields.Char('Name', required=True, default=lambda self: _("Training run"))
    state = fields.Selection([('draft', 'Draft'), ('running', 'Running'), ('ended', 'Ended')], 'State',
                             default='draft', required=True, index=True)
    started_at = fields.Datetime('Started', readonly=True)
    started_by = fields.Many2one('res.users', 'Started By', readonly=True)
    ends_at = fields.Datetime('Ends (auto)', help="The run ends and its data is cleared at this time.")
    ended_at = fields.Datetime('Ended', readonly=True)
    ended_by = fields.Many2one('res.users', 'Ended By', readonly=True)
    allow_real_tickets = fields.Boolean('Allow real tickets', default=True,
                                        help="Real tickets are evaluated against a test overlay: nothing real is used up.")
    station_ids = fields.Many2many('ilri.voucher.station', 'event_test_run_station_rel', 'run_id', 'station_id',
                                   'Stations', help="Stations in training mode (empty: all).")
    test_ticket_count = fields.Integer('Test tickets', default=20)
    override_reason = fields.Char('Override reason', readonly=True,
                                  help="Why the run was started during the event window.")
    summary = fields.Text('Summary', readonly=True, help="What the run did, kept after its data is cleared.")
    overlay_vals = fields.Json('Test overlay', readonly=True, copy=False,
                               help="Per real attendee: the fields the run's test scans would have changed. "
                                    "Replayed inside a rolled-back savepoint only; never written to the attendee.")
    scan_count = fields.Integer('Scans', compute='_compute_counts')
    ticket_count = fields.Integer('Test tickets made', compute='_compute_counts')

    @api.depends('state')
    def _compute_counts(self):
        for run in self:
            counts = run._ilri_counts() if run.id else {}
            run.scan_count = counts.get('scans', 0)
            run.ticket_count = counts.get('tickets', 0)

    # ------------------------------------------------------------ rights and rules

    def _ilri_check_manager(self):
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can run test runs."))

    @api.model
    def _ilri_running(self, event):
        """The running test run of an event (one at most)."""
        if not event:
            return self.browse()
        return self.sudo().search([('event_id', '=', event.id), ('state', '=', 'running')], limit=1)

    def _ilri_covers(self, station):
        self.ensure_one()
        return not self.station_ids or (station and station in self.station_ids)

    @api.model
    def _ilri_for_scan(self, event, station):
        """The run a scan at this station belongs to, or an empty recordset (a real scan)."""
        run = self._ilri_running(event)
        if run and run.ends_at and fields.Datetime.now() >= run.ends_at:
            run._ilri_finish(auto=True)   # past its end: end it now, the scan is real
            return self.browse()
        return run if run and run._ilri_covers(station) else self.browse()

    @api.model
    def _ilri_window_blocked(self, event, now=None):
        now = now or fields.Datetime.now()
        if not event.date_begin or not event.date_end:
            return False
        return event.date_begin - timedelta(minutes=LEAD_MINUTES) <= now <= event.date_end

    # ------------------------------------------------------------ start

    @api.model
    def ilri_start(self, event_id, values):
        """Start a run: event managers only, one at a time, not during the event (unless overridden)."""
        self._ilri_check_manager()
        event = self.env['event.event'].browse(event_id).exists()
        if not event:
            raise UserError(_("Pick an event first."))
        if self._ilri_running(event):
            raise UserError(_("A test run is already running for this event. End it first."))
        values = dict(values or {})
        override = bool(values.get('override'))
        reason = (values.get('override_reason') or '').strip()
        if self._ilri_window_blocked(event):
            if not override:
                raise UserError(_("Test runs can't start from 30 minutes before the event until it ends. "
                                  "Tick \"Override: start during the event\" and give a reason."))
            if not reason:
                raise UserError(_("Give a reason for starting a test run during the event."))
        count = max(0, min(int(values.get('test_ticket_count') or 0), 200))
        hours = float(values.get('duration_hours') or 2)
        now = fields.Datetime.now()
        station_ids = [int(s) for s in values.get('station_ids') or []]
        run = self.sudo().create({
            'event_id': event.id,
            'name': (values.get('name') or '').strip() or _("Training run"),
            'state': 'running',
            'started_at': now,
            'started_by': self.env.uid,
            'ends_at': now + timedelta(hours=max(0.25, min(hours, 24))),
            'allow_real_tickets': bool(values.get('allow_real_tickets', True)),
            'station_ids': [(6, 0, station_ids)],
            'test_ticket_count': count,
            'override_reason': reason if override and self._ilri_window_blocked(event) else False,
        })
        run.with_context(**{TEST_OP: True})._ilri_make_test_tickets(count)
        body = _("Test run \"%(name)s\" started by %(user)s (%(count)s test tickets).", name=run.name,
                 user=self.env.user.name, count=count)
        if run.override_reason:
            body += ' ' + _("Started during the event window. Reason: %s", run.override_reason)
        event.sudo().message_post(body=body, subtype_xmlid='mail.mt_note')
        return run

    def _ilri_make_test_tickets(self, count):
        """Test Guest 01..N: test registrations with their own TEST- codes. No email is sent."""
        self.ensure_one()
        if not count:
            return self.env['event.registration']
        Registration = self.env['event.registration'].sudo().with_context(
            ilri_skip_mail_schedulers=True, mail_create_nolog=True, mail_create_nosubscribe=True,
            tracking_disable=True, **{INCLUDE_TEST: True, TEST_RUN: self.id})
        width = max(2, len(str(count)))
        return Registration.create([{
            'event_id': self.event_id.id,
            'name': _("Test Guest %s", str(n).zfill(width)),
            'state': 'open',
            'is_test': True,
            'test_run_id': self.id,
        } for n in range(1, count + 1)])

    # ------------------------------------------------------------ what a run holds

    def _ilri_records(self):
        """Everything this run made, per model: only records with test_run_id = this run AND is_test."""
        self.ensure_one()
        domain = [('test_run_id', '=', self.id), ('is_test', '=', True)]
        records = {}
        for model in TEST_MODELS + ('event.registration',):
            records[model] = self.env[model].sudo().with_context(**{INCLUDE_TEST: True, 'active_test': False}) \
                .search(domain)
        return records

    def _ilri_counts(self):
        self.ensure_one()
        recs = self._ilri_records()
        scans = recs['ilri.voucher.redemption'].filtered(lambda s: s.state != 'undo')
        by_type = {}
        for scan in scans:
            key = scan._ilri_item() or 'other'
            by_type[key] = by_type.get(key, 0) + 1
        posts = recs['event.screen.post']
        return {
            'scans': len(scans),
            'scans_by_type': by_type,
            'tickets': len(recs['event.registration']),
            'votes': len(recs['event.vote']),
            'poll_answers': len(recs['event.poll.answer']),
            'photos': len(posts.filtered(lambda p: p.kind == 'photo')),
            'messages': len(posts.filtered(lambda p: p.kind not in ('photo', 'culture'))),
            'cultures': len(posts.filtered(lambda p: p.kind == 'culture')),
            'draws': len(recs['event.raffle.draw']),
        }

    # ------------------------------------------------------------ reset, end and clear

    def ilri_reset_scans(self):
        """Delete this run's test scans, votes, answers, posts and draws; keep the test tickets (fresh again)."""
        self._ilri_check_manager()
        self.ensure_one()
        if self.state != 'running':
            raise UserError(_("Only a running test run can be reset."))
        recs = self.with_context(**{TEST_OP: True})._ilri_records()
        count = len(recs['ilri.voucher.redemption'])
        self._ilri_delete(recs, keep_tickets=True)
        self.sudo().overlay_vals = False
        tickets = recs['event.registration']
        if tickets:
            tickets.with_context(**{TEST_OP: True, INCLUDE_TEST: True}).write({
                'state': 'open', 'drink_choice': False, 'drink_choice_locked': False, 'drink_choice_at': False,
                'drink_choice_by': False, 'drink_choice_station_id': False, 'drink_choice_changed': False})
            tickets.with_context(**{INCLUDE_TEST: True}).invalidate_recordset()
            tickets.with_context(**{INCLUDE_TEST: True})._compute_redemptions()
        return count

    def ilri_end(self, confirm_text=None):
        """End & clear, from the dialog: the manager types CLEAR."""
        self._ilri_check_manager()
        self.ensure_one()
        if (confirm_text or '').strip() != 'CLEAR':
            raise UserError(_("Type CLEAR to end the test run and delete its data."))
        return self._ilri_finish()

    def _ilri_finish(self, auto=False):
        """End the run and delete everything it made, in this transaction."""
        self.ensure_one()
        run = self.sudo().with_context(**{TEST_OP: True})
        if run.state != 'running':
            return run
        counts = run._ilri_counts()
        run._ilri_delete(run._ilri_records())
        user = self.env.user
        who = _("auto-ended") if auto else _("cleared by %s", user.name)
        run.write({
            'state': 'ended',
            'ended_at': fields.Datetime.now(),
            'ended_by': False if auto else user.id,
            'summary': _("%(scans)s scans · %(who)s", scans=counts['scans'], who=who),
            'overlay_vals': False,
        })
        if auto and run.started_by:
            run.event_id.message_post(
                body=_("Test run \"%(name)s\" ended automatically at its end time; its test data was cleared "
                       "(%(summary)s).", name=run.name, summary=run.summary),
                partner_ids=run.started_by.partner_id.ids, subtype_xmlid='mail.mt_note')
        return run

    def _ilri_delete(self, recs, keep_tickets=False):
        """Hard-scoped delete: every record must carry this run AND is_test, or nothing is deleted."""
        self.ensure_one()
        order = list(TEST_MODELS) + ([] if keep_tickets else ['event.registration'])
        for model in order:
            records = recs[model]
            bad = records.filtered(lambda r: not r.is_test or r.test_run_id != self)
            if bad:
                raise UserError(_("Refusing to delete records that are not this test run's."))
            if not records:
                continue
            if model == 'event.registration':
                tokens = self.env['ilri.voucher.token'].sudo().with_context(active_test=False).search(
                    [('registration_id', 'in', records.ids)])
                if tokens.registration_id.filtered(lambda r: not r.is_test):
                    raise UserError(_("Refusing to delete QR codes of real tickets."))
                self.env['ir.attachment'].sudo().search(
                    [('res_model', '=', 'event.registration'), ('res_id', 'in', records.ids)]).unlink()
                tokens.with_context(**{TEST_OP: True}).unlink()
            elif model in ('event.screen.post', 'event.poll.answer'):
                self.env['ir.attachment'].sudo().search(
                    [('res_model', '=', model), ('res_id', 'in', records.ids)]).unlink()
            records.with_context(ilri_reset_test_scans=True, **{TEST_OP: True}).unlink()

    @api.model
    def _cron_auto_end(self):
        for run in self.sudo().search([('state', '=', 'running'), ('ends_at', '<=', fields.Datetime.now())]):
            try:
                with self.env.cr.savepoint():
                    run._ilri_finish(auto=True)
            except Exception:
                _logger.exception("Could not end test run %s", run.id)

    # ------------------------------------------------------------ what screens show

    def _ilri_card(self):
        """The Configuration › Test runs card and the scanners' banner."""
        self.ensure_one()
        tz = self.event_id._ilri_tz()

        def when(dt, pattern='HH:mm'):
            return format_datetime(self.env, dt, tz=tz, dt_format=pattern) if dt else ''

        counts = self._ilri_counts() if self.state == 'running' else {}
        return {
            'id': self.id, 'name': self.name, 'state': self.state,
            'started': when(self.started_at), 'started_by': self.started_by.name or '',
            'ends': when(self.ends_at), 'date': when(self.started_at, 'd MMM y'),
            'span': '%s–%s' % (when(self.started_at), when(self.ended_at)) if self.ended_at else '',
            'scans': counts.get('scans', 0), 'tickets': counts.get('tickets', 0), 'counts': counts,
            'stations': self.station_ids.mapped('name'),
            'allow_real_tickets': self.allow_real_tickets,
            'summary': self.summary or '',
            'override_reason': self.override_reason or '',
        }

    def _ilri_banner(self):
        """The scanners' TRAINING MODE banner."""
        self.ensure_one()
        ends = format_datetime(self.env, self.ends_at, tz=self.event_id._ilri_tz(), dt_format='HH:mm') \
            if self.ends_at else ''
        return {'run_id': self.id, 'name': self.name, 'ends': ends,
                'top': _("TRAINING MODE · NOTHING IS REALLY SERVED"), 'bottom': _("TRAINING MODE")}

    def action_print_test_tickets(self):
        """All of this run's test tickets in one PDF (with the TEST watermark)."""
        self.ensure_one()
        tickets = self._ilri_records()['event.registration']
        if not tickets:
            raise UserError(_("This test run has no test tickets."))
        return self.env.ref('event.action_report_event_registration_full_page_ticket').with_context(
            **{INCLUDE_TEST: True}).report_action(tickets.ids, config=False)


# ---------------------------------------------------------------- the records a run can make

class EventRegistration(models.Model):
    _name = 'event.registration'
    _inherit = ['event.registration', 'ilri.test.mixin']
    _ilri_test_source = None

    # test tickets see their own test scans
    ilri_redemption_ids = fields.One2many('ilri.voucher.redemption', 'registration_id', 'Voucher Scans',
                                          context={INCLUDE_TEST: True})
    test_number = fields.Integer('Test ticket no.', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        for index, vals in enumerate(vals_list, 1):
            if vals.get('is_test') and not vals.get('test_number'):
                vals['test_number'] = index
        return super().create(vals_list)

    def _ilri_guard_real(self, action):
        """A test run operation never changes or deletes a real attendee."""
        if self.env.context.get(TEST_OP) and self.with_context(**{INCLUDE_TEST: True}).filtered(
                lambda r: not r.is_test):
            raise UserError(_("A test run can't %s a real attendee.", action))

    def write(self, vals):
        self._ilri_guard_real(_("change"))
        return super().write(vals)

    def unlink(self):
        self._ilri_guard_real(_("delete"))
        return super().unlink()

    def _update_mail_schedulers(self):
        # test tickets never get an email
        real = self.filtered(lambda r: not r.is_test)
        if real:
            return super(EventRegistration, real)._update_mail_schedulers()

    def _ilri_send_ticket(self):
        real = self.filtered(lambda r: not r.is_test)
        return super(EventRegistration, real)._ilri_send_ticket() if real else None

    def _ilri_ticket_code(self):
        self.ensure_one()
        if self.is_test:
            return 'TEST-%04d' % (self.test_number or self.id)
        return super()._ilri_ticket_code()


class IlriVoucherToken(models.Model):
    _inherit = 'ilri.voucher.token'

    @api.model_create_multi
    def create(self, vals_list):
        # test tickets get their own codes, TEST-0001...: never a real 5-digit code, never reassigned
        Registration = self.env['event.registration'].sudo().with_context(**{INCLUDE_TEST: True})
        test_vals = [vals for vals in vals_list if not vals.get('short_code') and vals.get('registration_id')
                     and Registration.browse(vals['registration_id']).is_test]
        if test_vals:
            self.env.cr.execute("SELECT short_code FROM ilri_voucher_token WHERE short_code LIKE 'TEST-%%'")
            taken = {row[0] for row in self.env.cr.fetchall()}
            number = max([int(code[5:]) for code in taken if code[5:].isdigit()] or [0])
            for vals in test_vals:
                number += 1
                while 'TEST-%04d' % number in taken:
                    number += 1
                vals['short_code'] = 'TEST-%04d' % number
        return super().create(vals_list)

    def _ilri_guard_real(self, action):
        if self.env.context.get(TEST_OP) and self.sudo().registration_id.with_context(
                **{INCLUDE_TEST: True}).filtered(lambda r: not r.is_test):
            raise UserError(_("A test run can't %s the QR codes of a real ticket.", action))
        if self.env.context.get(TEST_OP) and self.sudo().filtered(lambda t: not t.registration_id):
            raise UserError(_("A test run can't %s the QR codes of a real ticket.", action))

    def write(self, vals):
        self._ilri_guard_real(_("change"))
        return super().write(vals)

    def unlink(self):
        self._ilri_guard_real(_("delete"))
        return super().unlink()

    @api.model
    def _ilri_find_short_code(self, code):
        code = (code or '').strip()
        if code.upper().startswith('TEST-'):
            return self.sudo().with_context(active_test=False).search([('short_code', '=', code.upper())], limit=1)
        return super()._ilri_find_short_code(code)


class IlriVoucherRedemption(models.Model):
    _name = 'ilri.voucher.redemption'
    _inherit = ['ilri.voucher.redemption', 'ilri.test.mixin']

    test_registration_id = fields.Many2one(
        'event.registration', 'Real attendee (test overlay)', readonly=True, index='btree_not_null',
        ondelete='cascade', help="A test scan of a real ticket: what it would have done. Nothing real changed.")

    # ------------------------------------------------------------ scanning in test mode

    @api.model
    def _ilri_scan_event(self, station, event_id=None):
        Event = self.env['event.event'].sudo()
        event = station.event_id or Event.browse(event_id or []).exists()
        scanner_id = self.env.context.get('ilri_scanner_id')
        if not event and scanner_id:
            event = self.env['ilri.voucher.scanner'].sudo().browse(scanner_id).event_id
        if not event:
            event = Event.browse(Event.ilri_dashboard_events().get('default_id') or []).exists()
        return event

    @api.model
    def _ilri_scan_run(self, station, event_id=None):
        """The test run this scan belongs to: the caller's (context), else the event's running run."""
        TestRun = self.env['event.test.run'].sudo()
        if TEST_RUN in self.env.context:   # the PIN scanner resolved it with the session
            return TestRun.browse(self.env.context[TEST_RUN] or []).exists().filtered(lambda r: r.state == 'running')
        return TestRun._ilri_for_scan(self._ilri_scan_event(station, event_id), station)

    @api.model
    def redeem(self, code, voucher_type=None, station_id=None, event_id=None, *args, **kwargs):
        station = self.env['ilri.voucher.station'].sudo().browse(station_id or []).exists()
        run = self._ilri_scan_run(station, event_id)
        back_office = kwargs.get('beverage') == 'registered'   # comps and manual serves: never training
        if not run or back_office:
            return super(IlriVoucherRedemption, self.with_context(**{TEST_RUN: False})).redeem(
                code, voucher_type, station_id, event_id, *args, **kwargs)
        result = self._ilri_overlay_call(run, lambda rec: super(IlriVoucherRedemption, rec).redeem(
            code, voucher_type, station_id, event_id, *args, **kwargs))
        return self._ilri_practice(result, run)

    def undo(self, redemption_id):
        scan = self.sudo().browse(redemption_id).exists()
        if not scan.is_test:
            return super().undo(redemption_id)
        run = scan.test_run_id
        if run.state != 'running':
            raise UserError(_("This test run has ended."))
        result = self._ilri_overlay_call(run, lambda rec: super(IlriVoucherRedemption, rec).undo(redemption_id))
        return self._ilri_practice(result, run)

    @api.model
    def get_scanner_state(self, event_id=None):
        state = super().get_scanner_state(event_id=event_id)
        station = self.env['ilri.voucher.station'].sudo().browse(state.get('station_id') or [])
        run = self._ilri_scan_run(station, state.get('event_id'))
        state['test_mode'] = run._ilri_banner() if run else False
        if run:
            state['recent'] = self._ilri_recent(test_run=run)
        return state

    @api.model
    def _ilri_practice(self, result, run):
        """Same titles as on the day; the subtitle says it is practice; the scanner shows its banner."""
        if not isinstance(result, dict):
            return result
        subtitle = result.get('subtitle') or ''
        if not subtitle.startswith(PRACTICE):
            result['subtitle'] = PRACTICE + subtitle if subtitle else PRACTICE.rstrip(' ·')
        result['test_mode'] = run._ilri_banner()
        attendee = result.get('attendee')
        if isinstance(attendee, dict) and attendee.get('id'):
            reg = self.env['event.registration'].sudo().with_context(**{INCLUDE_TEST: True}).browse(attendee['id'])
            attendee['is_test'] = bool(reg.exists() and reg.is_test)
        return result

    # ------------------------------------------------------------ the overlay for real tickets

    @api.model
    def _ilri_overlay_fields(self):
        Registration = self.env['event.registration']
        return [name for name, field in Registration._fields.items()
                if field.store and field.column_type and name not in OVERLAY_SKIP
                and field.type not in ('binary', 'one2many', 'many2many', 'json', 'properties')
                and (not field.compute or not field.readonly)]

    @api.model
    def _ilri_overlay_snapshot(self, registration, names):
        values = {}
        for name in names:
            field, value = registration._fields[name], registration[name]
            if field.type == 'many2one':
                value = value.id or False
            elif field.type == 'datetime':
                value = fields.Datetime.to_string(value) if value else False
            elif field.type == 'date':
                value = fields.Date.to_string(value) if value else False
            values[name] = value
        return values

    def _ilri_overlay_replay(self, run, names):
        """Inside the savepoint: the run's earlier test scans of real tickets, and what they changed, as if real."""
        cr = self.env.cr
        cr.execute("""UPDATE ilri_voucher_redemption SET registration_id = test_registration_id
                       WHERE test_run_id = %s AND is_test AND test_registration_id IS NOT NULL
                   RETURNING id, test_registration_id""", [run.id])
        rows = cr.fetchall()
        self.env.invalidate_all()
        Registration = self.env['event.registration'].sudo().with_context(
            tracking_disable=True, mail_notrack=True, **{INCLUDE_TEST: True})
        overlay = run.overlay_vals or {}
        for reg_id, values in overlay.items():
            reg = Registration.browse(int(reg_id)).exists()
            values = {k: v for k, v in (values or {}).items() if k in names}
            if reg and values:
                reg.write(values)
        regs = Registration.browse({reg_id for _id, reg_id in rows}).exists()
        if regs:
            regs.invalidate_recordset()
            regs._compute_redemptions()
        self.env.flush_all()
        return [row_id for row_id, _reg in rows]

    def _ilri_overlay_call(self, run, call):
        """call(records) in test mode. A real ticket is evaluated on the overlay inside a savepoint that is
        rolled back; only test scan rows are kept, so no real field changes. Test tickets scan normally."""
        test_env = self.sudo().with_context(**{TEST_RUN: run.id, INCLUDE_TEST: True}) if self.env.su else \
            self.with_context(**{TEST_RUN: run.id, INCLUDE_TEST: True})
        cr = self.env.cr
        names = self._ilri_overlay_fields()
        Registration = self.env['event.registration'].sudo().with_context(**{INCLUDE_TEST: True})

        class _Rollback(Exception):
            pass

        captured = {}
        try:
            with cr.savepoint():
                cr.execute("SELECT COALESCE(max(id), 0) FROM ilri_voucher_redemption")
                max_id = cr.fetchone()[0]
                prior = self._ilri_overlay_replay(run, names)
                result = call(test_env)
                self.env.flush_all()
                cr.execute("SELECT * FROM ilri_voucher_redemption WHERE id > %s ORDER BY id", [max_id])
                new_rows = cr.dictfetchall()
                touched = {row['registration_id'] for row in new_rows if row['registration_id']}
                real = {reg_id for reg_id in touched if not Registration.browse(reg_id).is_test}
                if real:
                    states = {}
                    if prior:
                        cr.execute("SELECT id, state FROM ilri_voucher_redemption WHERE id = ANY(%s)", [prior])
                        states = dict(cr.fetchall())
                    captured.update(result=result, rows=new_rows, real=real, states=states, snapshots={
                        reg_id: self._ilri_overlay_snapshot(Registration.browse(reg_id), names) for reg_id in real})
                raise _Rollback()
        except _Rollback:
            pass
        self.env.invalidate_all()
        if not captured:
            return call(test_env)   # a test ticket (or not a ticket): scanned in test mode, nothing real involved
        if not run.allow_real_tickets:
            return self._ilri_real_refused(captured['result'])
        return self._ilri_overlay_keep(run, captured, names)

    @api.model
    def _ilri_real_refused(self, result):
        result = dict(result, status='invalid_code', severity='error', title=_("NOT A TEST TICKET"),
                      subtitle=_("Real tickets aren't used in this test run. Scan a test ticket."),
                      redemption_id=False, actions=['scan_again'])
        result.pop('question', None)
        return result

    def _ilri_overlay_keep(self, run, captured, names):
        """After the rollback: keep the scan rows as test rows of the run, and what they changed in the overlay."""
        cr = self.env.cr
        for scan_id, state in captured['states'].items():
            cr.execute("UPDATE ilri_voucher_redemption SET state = %s WHERE id = %s AND test_run_id = %s AND is_test",
                       [state, scan_id, run.id])
        id_map = {}
        for row in captured['rows']:
            old_id = row.pop('id')
            if row.get('registration_id') in captured['real']:
                row['test_registration_id'], row['registration_id'] = row['registration_id'], None
            row.update(is_test=True, test_run_id=run.id)
            if row.get('undo_of_id') in id_map:
                row['undo_of_id'] = id_map[row['undo_of_id']]
            columns = list(row)
            cr.execute(sql.SQL("INSERT INTO ilri_voucher_redemption ({}) VALUES ({}) RETURNING id").format(
                sql.SQL(', ').join(map(sql.Identifier, columns)),
                sql.SQL(', ').join(sql.Placeholder() * len(columns))),
                [Json(v) if isinstance(v, (dict, list)) else v for v in row.values()])
            id_map[old_id] = cr.fetchone()[0]
        Registration = self.env['event.registration'].sudo().with_context(**{INCLUDE_TEST: True})
        overlay = dict(run.overlay_vals or {})
        for reg_id, after in captured['snapshots'].items():
            real = self._ilri_overlay_snapshot(Registration.browse(reg_id), names)
            changed = {k: v for k, v in after.items() if real.get(k) != v}
            if changed:
                overlay[str(reg_id)] = changed
            else:
                overlay.pop(str(reg_id), None)
        run.sudo().overlay_vals = overlay
        self.env.invalidate_all()
        result = captured['result']
        if isinstance(result, dict) and result.get('redemption_id') in id_map:
            result['redemption_id'] = id_map[result['redemption_id']]
        return result


class EventVote(models.Model):
    _name = 'event.vote'
    _inherit = ['event.vote', 'ilri.test.mixin']
    _ilri_test_source = 'voter_registration_id'


class EventPollAnswer(models.Model):
    _name = 'event.poll.answer'
    _inherit = ['event.poll.answer', 'ilri.test.mixin']


class EventScreenPost(models.Model):
    _name = 'event.screen.post'
    _inherit = ['event.screen.post', 'ilri.test.mixin']


class EventRaffleDraw(models.Model):
    _name = 'event.raffle.draw'
    _inherit = ['event.raffle.draw', 'ilri.test.mixin']


class IlriScannerSession(models.Model):
    _inherit = 'ilri.voucher.scanner.session'

    test_run_id = fields.Many2one('event.test.run', 'Test run', ondelete='set null',
                                  help="The test run this phone is scanning in (joined or left on its next scan).")

    def _ilri_sync_test_run(self, station):
        """Join or leave the running test run; returns (run, notice) where notice says the run has ended."""
        self.ensure_one()
        run = self.env['event.test.run'].sudo()._ilri_for_scan(self.event_id, station)
        notice = False
        if self.test_run_id and not run:
            notice = _("Test run ended. You're now scanning for real.")
        if self.test_run_id != run:
            self.sudo().test_run_id = run
        return run, notice


class EventEvent(models.Model):
    _inherit = 'event.event'

    ilri_test_run_ids = fields.One2many('event.test.run', 'event_id', 'Test runs')

    # ------------------------------------------------------------ Configuration › Test runs

    def _ilri_config_test_runs(self):
        self.ensure_one()
        runs = self.env['event.test.run'].sudo().search([('event_id', '=', self.id)])
        running = runs.filtered(lambda r: r.state == 'running')[:1]
        stations = self.env['ilri.voucher.station'].sudo().search(
            [('event_id', 'in', [False, self.id]), ('active', '=', True)])
        blocked = self.env['event.test.run']._ilri_window_blocked(self)
        return {
            'running': running._ilri_card() if running else False,
            'history': [run._ilri_card() for run in runs.filtered(lambda r: r.state == 'ended')[:20]],
            'stations': [{'id': st.id, 'name': st.name} for st in stations],
            'window_blocked': blocked,
            'window_note': _("The event starts within 30 minutes or is on: starting a test run needs the override.")
            if blocked else '',
        }

    def _ilri_test_run(self, run_id):
        self.ensure_one()
        run = self.env['event.test.run'].browse(int(run_id or 0)).exists()
        if not run or run.event_id != self:
            raise UserError(_("This test run no longer exists."))
        return run

    def ilri_config_test_run_start(self, values):
        self.ensure_one()
        self.env['event.test.run'].ilri_start(self.id, values or {})
        return self.ilri_config_load(self.id)

    def ilri_config_test_run_reset(self, run_id):
        self.ensure_one()
        count = self._ilri_test_run(run_id).ilri_reset_scans()
        data = self.ilri_config_load(self.id)
        data['reset_count'] = count
        return data

    def ilri_config_test_run_counts(self, run_id):
        """The end dialog's live counts."""
        self.ensure_one()
        run = self._ilri_test_run(run_id)
        run._ilri_check_manager()
        return run._ilri_card()

    def ilri_config_test_run_end(self, run_id, confirm_text):
        self.ensure_one()
        run = self._ilri_test_run(run_id).ilri_end(confirm_text)
        data = self.ilri_config_load(self.id)
        data['ended'] = run.summary
        return data

    def ilri_config_test_run_print(self, run_id):
        self.ensure_one()
        run = self._ilri_test_run(run_id)
        run._ilri_check_manager()
        return run.action_print_test_tickets()

    def _ilri_dashboard(self):
        data = super()._ilri_dashboard()
        data['test_banner'] = self._ilri_test_banner()
        return data

    def ilri_present_state(self, *args, **kwargs):
        data = super().ilri_present_state(*args, **kwargs)
        if isinstance(data, dict):
            data['test_banner'] = self._ilri_test_banner()
        return data

    def _ilri_test_banner(self):
        """'TEST RUN ACTIVE · ends 21:30' for the dashboard and the presenter, or False."""
        self.ensure_one()
        run = self.env['event.test.run']._ilri_running(self)
        if not run:
            return False
        ends = format_datetime(self.env, run.ends_at, tz=self._ilri_tz(), dt_format='HH:mm') if run.ends_at else ''
        return {'id': run.id, 'name': run.name, 'ends': ends,
                'label': _("TEST RUN ACTIVE · ends %s", ends) if ends else _("TEST RUN ACTIVE")}
