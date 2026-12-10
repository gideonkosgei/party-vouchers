"""Dessert handling: the meal voucher keeps one QR; the event's dessert mode says what it covers.

none        food stations serve the plate; no dessert anywhere
with_plate  one scan serves plate and dessert together (one record, part plate_and_dessert)
separate    plate and dessert are each scanned once (never both in one scan): the station says which, and
            a counter serving both asks SERVE WHICH? while both are left
"""
import re
import shutil
from datetime import timedelta
from unittest import skipIf

from odoo import fields
from odoo.exceptions import UserError
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged
from odoo.tools import config


@tagged('post_install', '-at_install')
class TestDessert(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=5),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 2, 'ilri_voucher_layout': 'separate',
            'ilri_before_checkin': 'allow',
        })
        cls.reg = cls.env['event.registration'].create({
            'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'state': 'open', 'drink_preference': 'beer',
            'meal_preference': 'veg'})
        cls.desk = new_test_user(cls.env, login='ilri_dessert_desk',
                                 groups='base.group_user,event.group_event_registration_desk')
        Station = cls.env['ilri.voucher.station']
        cls.plate_a = Station.create({'name': 'Food counter A', 'station_type': 'food', 'serves': 'plate',
                                      'event_id': cls.event.id})
        cls.plate_c = Station.create({'name': 'Food counter C', 'station_type': 'food', 'serves': 'plate',
                                      'event_id': cls.event.id})
        cls.both = Station.create({'name': 'Food counter B', 'station_type': 'food', 'serves': 'plate_and_dessert',
                                   'event_id': cls.event.id})
        cls.dessert = Station.create({'name': 'Dessert table', 'station_type': 'food', 'serves': 'dessert',
                                      'event_id': cls.event.id})
        cls.Scan = cls.env['ilri.voucher.redemption'].with_user(cls.desk)

    def scan(self, station, code=None, **kw):
        return self.Scan.redeem(code or self.reg.barcode + '-MEAL', None, station.id, event_id=self.event.id, **kw)

    def meal_scans(self):
        return self.env['ilri.voucher.redemption'].search(
            [('registration_id', '=', self.reg.id), ('kind', '=', 'meal'), ('state', '=', 'valid')])

    def counts(self):
        self.reg.invalidate_recordset()
        return self.reg.meal_count, self.reg.dessert_count

    # ------------------------------------------------------------ the three modes
    def test_default_mode_and_dessert_station(self):
        self.assertEqual(self.event.ilri_dessert_mode, 'separate')
        self.assertEqual(self.reg.dessert_allowance, 1)
        self.assertTrue(self.env['ilri.voucher.station'].search_count(
            [('serves', '=', 'dessert'), ('event_id', 'in', [False, self.event.id])]),
            "separate mode: some station serves dessert")
        self.assertEqual(self.dessert._ilri_card_label(), 'Dessert table · Dessert')
        self.assertEqual(self.both._ilri_card_label(), 'Food counter B · Plate + dessert (asks)')

    def test_none_mode_no_dessert_anywhere(self):
        self.event.ilri_dessert_mode = 'none'
        self.assertEqual(self.reg.dessert_allowance, 0)
        r = self.scan(self.dessert)
        self.assertEqual((r['status'], r['title']), ('meal_redeemed', 'MEAL SERVED'), "the plate, whatever the station")
        self.assertEqual(r['items']['mode'], 'none')
        self.assertEqual(self.meal_scans().part, 'plate')
        self.assertEqual(self.counts(), (1, 0))
        self.assertEqual(self.scan(self.both)['title'], 'MEAL ALREADY SERVED')

    def test_with_plate_one_scan_serves_both(self):
        self.event.ilri_dessert_mode = 'with_plate'
        r = self.scan(self.plate_a)
        self.assertEqual((r['status'], r['title']), ('meal_redeemed', 'MEAL SERVED'))
        self.assertTrue(r['subtitle'].startswith('Serve ') and r['subtitle'].endswith('plate + dessert'), r['subtitle'])
        scans = self.meal_scans()
        self.assertEqual((len(scans), scans.part), (1, 'plate_and_dessert'), "one record for both")
        self.assertEqual(self.counts(), (1, 1))
        self.assertTrue(self.reg.plate_used and self.reg.dessert_used)
        self.assertEqual(self.scan(self.dessert)['title'], 'MEAL ALREADY SERVED')
        self.assertEqual(len(self.meal_scans()), 1)

    # ------------------------------------------------------------ separate: the station decides
    def test_separate_plate_station_then_dessert_station(self):
        r = self.scan(self.plate_a)
        self.assertEqual((r['status'], r['title']), ('meal_redeemed', 'PLATE SERVED'))
        self.assertTrue(r['subtitle'].endswith('plate · dessert later'), r['subtitle'])
        self.assertEqual(self.counts(), (1, 0), "a plate station never serves dessert")
        self.assertEqual([row for row in ('meal', 'dessert') if r['items'][row]['used']], ['meal'])
        r = self.scan(self.plate_a)
        self.assertEqual(r['title'], 'PLATE ALREADY SERVED')
        self.assertRegex(r['subtitle'], r"^Served \d\d:\d\d · Food counter A\. Don't serve another plate\.$")
        self.assertEqual(r['items']['dessert']['used'], 0, "the dessert row: still available")
        self.assertEqual(r['items']['dessert']['where'], 'the dessert table')
        r = self.scan(self.dessert)
        self.assertEqual((r['status'], r['title']), ('dessert_redeemed', 'DESSERT SERVED'))
        self.assertRegex(r['subtitle'], r'^Enjoy! Plate was served at \d\d:\d\d$')
        self.assertEqual(self.meal_scans().mapped('part'), ['dessert', 'plate'])
        r = self.scan(self.dessert)
        self.assertEqual(r['title'], 'MEAL FULLY USED')
        self.assertEqual(r['subtitle'], "Plate and dessert both served. Don't serve anything.")
        self.reg.invalidate_recordset()
        self.assertTrue(self.reg.plate_used and self.reg.dessert_used)
        self.assertTrue(self.reg.plate_used_at and self.reg.dessert_used_at)

    def test_dessert_before_plate_and_already_served(self):
        r = self.scan(self.dessert)
        self.assertEqual((r['title'], r['subtitle']), ('DESSERT SERVED', 'Plate not collected yet'))
        self.assertEqual(self.counts(), (0, 1))
        r = self.scan(self.dessert)
        self.assertEqual(r['title'], 'DESSERT ALREADY SERVED')
        self.assertRegex(r['subtitle'], r"^Collected at \d\d:\d\d\. Don't serve another dessert\.$")
        self.assertEqual(self.scan(self.plate_a)['title'], 'PLATE SERVED')

    def test_combined_station_asks_then_serves_what_is_left(self):
        r = self.scan(self.both)
        self.assertEqual((r['status'], r['severity'], r['title']), ('choose_part', 'question', 'SERVE WHICH?'))
        self.assertEqual(r['part_choice']['default'], 'plate')
        self.assertEqual([(o['key'], o['button']) for o in r['part_choice']['options']],
                         [('plate', 'Serve plate'), ('dessert', 'Serve dessert')])
        self.assertIn('Vegetarian', r['part_choice']['options'][0]['detail'], "the plate shows the meal preference")
        self.assertFalse(self.meal_scans(), "asking records nothing (Cancel redeems nothing)")
        r = self.scan(self.both, part='dessert')
        self.assertEqual(r['status'], 'dessert_redeemed')
        self.assertEqual(self.counts(), (0, 1), "one scan never serves both")
        r = self.scan(self.both)
        self.assertEqual((r['status'], r['title']), ('meal_redeemed', 'PLATE SERVED'), "one part left: served directly")
        r = self.scan(self.both)
        self.assertEqual(r['title'], 'MEAL FULLY USED')
        self.assertEqual(self.counts(), (1, 1))

    def test_combined_station_plate_choice(self):
        r = self.scan(self.both, part='plate')
        self.assertEqual((r['status'], r['title']), ('meal_redeemed', 'PLATE SERVED'))
        self.assertEqual(self.scan(self.both)['status'], 'dessert_redeemed')

    # ------------------------------------------------------------ dessert time, undo, two stations
    def test_dessert_opens_at_blocks_early_dessert(self):
        self.event.ilri_dessert_opens_at = fields.Datetime.now() + timedelta(hours=1)
        r = self.scan(self.dessert)
        self.assertEqual((r['status'], r['severity'], r['title']),
                         ('dessert_not_open', 'attention', 'DESSERT NOT OPEN YET'))
        self.assertRegex(r['subtitle'], r'^Opens at \d\d:\d\d\.$')
        self.assertEqual(self.counts(), (0, 0))
        r = self.scan(self.both)
        self.assertEqual(r['status'], 'meal_redeemed', "before the dessert time a combined counter serves the plate")
        self.event.ilri_dessert_opens_at = fields.Datetime.now() - timedelta(minutes=1)
        self.assertEqual(self.scan(self.dessert)['status'], 'dessert_redeemed')

    def test_undo_restores_only_the_served_part(self):
        self.scan(self.plate_a)
        r = self.scan(self.dessert)
        self.Scan.undo(r['redemption_id'])
        self.assertEqual(self.counts(), (1, 0), "the plate stays served")
        self.assertEqual(self.meal_scans().part, 'plate')
        self.assertEqual(self.scan(self.dessert)['status'], 'dessert_redeemed', "the dessert is back")
        r = self.scan(self.plate_c)
        self.assertEqual(r['title'], 'MEAL FULLY USED')

    def test_two_stations_same_part(self):
        """The registration row is locked for every food scan: the second station sees the first scan."""
        first = self.scan(self.plate_a)
        second = self.scan(self.plate_c)
        self.assertEqual(first['severity'], 'success')
        self.assertEqual((second['severity'], second['title']), ('rejected', 'PLATE ALREADY SERVED'))
        self.assertEqual(len(self.meal_scans()), 1)

    def test_mode_locked_after_first_meal(self):
        self.event.ilri_dessert_mode = 'with_plate'
        self.event.ilri_dessert_mode = 'separate'
        self.scan(self.plate_a)
        with self.assertRaisesRegex(UserError, 'Meals have already been served. Change the dessert mode before the event.'):
            self.event.ilri_dessert_mode = 'none'
        self.event.ilri_dessert_mode = 'separate'   # unchanged: allowed

    def test_admission_qr_and_combined_voucher_carry_both_parts(self):
        self.event.ilri_voucher_layout = 'one_qr'
        code = self.reg._ilri_token('admit').short_code
        self.assertEqual(self.scan(self.plate_a, code)['status'], 'meal_redeemed')
        self.assertEqual(self.scan(self.dessert, code)['status'], 'dessert_redeemed')
        self.event.ilri_voucher_layout = 'combined'
        reg2 = self.env['event.registration'].create({'event_id': self.event.id, 'name': 'Jo Kamau', 'state': 'open'})
        self.assertEqual(self.scan(self.dessert, reg2.barcode + '-ALL')['status'], 'dessert_redeemed')

    def test_drinks_voucher_never_serves_food(self):
        r = self.scan(self.dessert, self.reg.barcode + '-DRINKS')
        self.assertNotEqual(r['severity'], 'success')
        self.assertEqual(self.counts(), (0, 0))

    # ------------------------------------------------------------ what people see
    def test_attendee_timeline_and_log_show_the_part(self):
        self.scan(self.plate_a)
        self.scan(self.dessert)
        titles = [a['title'] for a in self.reg.ilri_attendee_detail()['activity']]
        self.assertIn('Plate served', titles)
        self.assertIn('Dessert served', titles)
        labels = self.meal_scans().mapped(lambda s: s._ilri_voucher_label())
        self.assertEqual(sorted(labels), ['Dessert', 'Plate'])

    def test_simultaneous_scans_are_serialised(self):
        """Two stations scanning the same part at once: the attendee row is locked before the scans are read
        and before the new one is written, so the second station waits and then sees the first scan."""
        from unittest.mock import patch
        cr = self.env.cr
        queries = []
        original = type(cr).execute

        def spy(this, query, *args, **kwargs):
            queries.append(str(query))
            return original(this, query, *args, **kwargs)

        with patch.object(type(cr), 'execute', spy):
            first = self.scan(self.plate_a)
        self.assertEqual(first['title'], 'PLATE SERVED')
        lock = next(i for i, q in enumerate(queries) if 'FOR UPDATE' in q and 'event_registration' in q)
        read = next(i for i, q in enumerate(queries) if i > lock and 'SELECT' in q
                    and 'FROM "ilri_voucher_redemption"' in q)
        insert = next(i for i, q in enumerate(queries) if 'INSERT INTO "ilri_voucher_redemption"' in q)
        self.assertLess(lock, read, "the scans are read after the lock")
        self.assertLess(lock, insert, "the scan is written under the lock")
        second = self.scan(self.plate_c)   # the other counter, right after
        self.assertEqual((second['severity'], second['title']), ('rejected', 'PLATE ALREADY SERVED'))
        self.assertEqual(len(self.meal_scans().filtered(lambda r: r.part == 'plate')), 1)

    def test_switching_modes_before_the_event_updates_everything(self):
        """Scanner rows, ticket strip, dashboard and catering follow the mode until the first meal is served."""
        expected = {
            'separate': ('MEAL & DESSERT', 1),
            'with_plate': ('MEAL & DESSERT', 1),
            'none': ('MEAL', 0),
        }
        self.event.ilri_voucher_layout = 'one_qr'
        for mode, (label, desserts) in expected.items():
            with self.subTest(mode=mode):
                self.event.ilri_dessert_mode = mode
                self.reg.invalidate_recordset()
                items = self.reg._ilri_scan_items(self.event)
                self.assertEqual(items['mode'], mode)
                self.assertEqual(self.reg._ilri_ticket_values()['includes'][1]['label'], label)
                kpi = self.event._ilri_dashboard()['kpi']
                self.assertEqual((kpi['dessert_mode'], kpi['desserts_allowed']), (mode, desserts))
                food = self.event._ilri_catering(self.event.registration_ids)['food']
                self.assertEqual(food['mode'], mode)
                self.assertEqual(food['desserts_needed'], desserts)
        # the mode the scanners use is the one saved last
        self.event.ilri_dessert_mode = 'separate'
        self.assertEqual(self.scan(self.both)['status'], 'choose_part')

    def test_ticket_strip_per_mode(self):
        expected = {
            'separate': ('Entry, dinner, dessert & drinks', 'MEAL & DESSERT',
                         'Plate at the food counter, dessert at the dessert table'),
            'with_plate': ('Entry, dinner, dessert & drinks', 'MEAL & DESSERT', 'Dessert included'),
            'none': ('Entry, dinner & drinks', 'MEAL', None),
        }
        for mode, (title, label, line) in expected.items():
            with self.subTest(mode=mode):
                self.event.write({'ilri_dessert_mode': mode, 'ilri_voucher_layout': 'one_qr'})
                values = self.reg._ilri_ticket_values()
                self.assertEqual(values['includes_title'], title)
                meal = values['includes'][1]
                self.assertEqual(meal['label'], label)
                self.assertTrue(meal['lines'][0].startswith('Serve: '))
                if line:
                    self.assertEqual(meal['lines'][1], line)
                else:
                    self.assertEqual(len(meal['lines']), 1)

    def test_dashboard_and_catering(self):
        self.scan(self.plate_a)
        self.scan(self.dessert)
        data = self.event._ilri_dashboard()
        kpi = data['kpi']
        self.assertEqual((kpi['dessert_mode'], kpi['meals_served'], kpi['meals_allowed'],
                          kpi['desserts_served'], kpi['desserts_allowed']), ('separate', 1, 1, 1, 1))
        rows = {r['station']: r for r in data['staff']['rows']}
        self.assertEqual((rows['Food counter A']['meals'], rows['Food counter A']['desserts']), (1, 0))
        self.assertEqual((rows['Dessert table']['meals'], rows['Dessert table']['desserts']), (0, 1))
        self.assertEqual(data['redemption_series']['dessert'][-1], 1)
        self.assertEqual(data['redemption_series']['meal'][-1], 1)
        food = self.event._ilri_catering(self.event.registration_ids)['food']
        self.assertEqual((food['plates_planned'], food['desserts_needed'], food['dessert_buffer'],
                          food['desserts_planned'], food['plates_served'], food['desserts_served']),
                         (1, 1, 10, 2, 1, 1))


@tagged('post_install', '-at_install')
class TestDessertTicketPage(HttpCase):
    """/v/<token>: Plate and Dessert rows (separate), "Meal & dessert" (with the plate), "Meal" (none)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        now = fields.Datetime.now()
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party', 'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=5),
            'ilri_voucher_layout': 'one_qr', 'ilri_dessert_opens_at': now + timedelta(hours=2),
        })
        cls.reg = cls.env['event.registration'].create({
            'event_id': cls.event.id, 'name': 'Amina Wanjiru', 'state': 'open'})

    def rows(self):
        html = self.url_open('/v/%s' % self.reg._ilri_token('admit').token).text
        return html

    def test_rows_per_mode(self):
        html = self.rows()
        self.assertIn('Plate', html)
        self.assertIn('Dessert', html)
        self.assertRegex(html, r'From \d\d:\d\d', "the dessert row shows when it opens")
        self.event.ilri_dessert_mode = 'with_plate'
        html = self.rows()
        self.assertIn('Meal &amp; dessert', html)
        self.event.ilri_dessert_mode = 'none'
        html = self.rows()
        self.assertNotIn('Dessert', html)
        self.assertNotIn('Meal &amp; dessert', html)

    @skipIf(not shutil.which('wkhtmltopdf'), "wkhtmltopdf is not installed")
    def test_ticket_with_dessert_fits_one_a4_page(self):
        self.env['ir.config_parameter'].sudo().set_param('report.url', 'http://127.0.0.1:%s' % config['http_port'])
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        html = report._render_qweb_html(report.report_name, self.reg.ids)[0].decode()
        self.assertIn('Entry, dinner, dessert &amp; drinks', html)
        pdf, _kind = report.with_context(force_report_rendering=True)._render_qweb_pdf(report.report_name, self.reg.ids)
        self.assertEqual(len(re.findall(rb'/Type\s*/Page[^s]', pdf)), 1)
