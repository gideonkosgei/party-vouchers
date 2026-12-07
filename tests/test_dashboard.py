from datetime import datetime
from unittest.mock import patch

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestVoucherDashboard(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        # scans in a test run share one timestamp (no repeat-scan window), and test events lie in the future
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        cls.event = cls.env['event.event'].create({
            'name': 'ILRI Staff Party',
            'date_begin': datetime(2030, 12, 13, 13, 0),
            'date_end': datetime(2030, 12, 13, 20, 0),
            'date_tz': 'Africa/Nairobi',  # UTC+3
        })
        Registration = cls.env['event.registration']
        cls.regs = Registration.create([
            {'event_id': cls.event.id, 'name': f'Guest {i}', 'email': f'guest{i}@example.org',
             'meal_preference': 'veg' if i < 2 else False, 'drink_preference': 'beer'}
            for i in range(5)
        ])
        Registration.create({'event_id': cls.event.id, 'name': 'Gone', 'state': 'cancel'})
        cls.regs[4].action_set_done()
        cls.scanner = cls.env['res.users'].create({
            'name': 'Bar Person', 'login': 'ilri_bar_dash',
            'groups_id': [(6, 0, [cls.env.ref('base.group_user').id,
                                  cls.env.ref('event.group_event_registration_desk').id])],
        })
        cls.bar = cls.env['ilri.voucher.station'].create({'name': 'Bar 1', 'station_type': 'bar'})
        # meal at 16:05 and 16:40 local, drink at 16:20 local (13:xx UTC), one rejected scan
        Redemption = cls.env['ilri.voucher.redemption'].with_context(ilri_voucher_scan=True)
        Redemption.create([dict(vals, event_id=cls.event.id) for vals in [
            {'registration_id': cls.regs[0].id, 'kind': 'meal', 'redeemed_at': datetime(2030, 12, 13, 13, 5)},
            {'registration_id': cls.regs[1].id, 'kind': 'meal', 'redeemed_at': datetime(2030, 12, 13, 13, 40)},
            {'registration_id': cls.regs[1].id, 'kind': 'drinks', 'redeemed_at': datetime(2030, 12, 13, 13, 20),
             'user_id': cls.scanner.id, 'station_id': cls.bar.id},
            {'registration_id': cls.regs[1].id, 'kind': 'meal', 'redeemed_at': datetime(2030, 12, 13, 13, 45),
             'state': 'rejected', 'reject_reason': 'already_redeemed'},
        ]])

    def _data(self, now=datetime(2030, 12, 13, 14, 0)):
        with patch.object(fields.Datetime, 'now', return_value=now):
            return self.env['event.event'].get_voucher_dashboard(self.event.id)

    def test_hero(self):
        event = self._data()['event']
        self.assertEqual(event['name_parts'], ['ILRI', 'Staff', 'Party'])
        self.assertEqual(event['date'], 'Fri, 13 Dec 2030')
        self.assertEqual(event['start'], '4:00 PM')
        self.assertEqual(event['phase'], 'live')
        upcoming = self._data(now=datetime(2030, 12, 5, 9, 0))['event']
        self.assertEqual((upcoming['phase'], upcoming['days']), ('upcoming', 8))
        self.assertEqual(self._data(now=datetime(2030, 12, 14, 9, 0))['event']['phase'], 'ended')

    def test_kpis(self):
        kpi = self._data()['kpi']
        self.assertEqual((kpi['registered'], kpi['checked_in'], kpi['cancelled']), (5, 1, 1))
        self.assertEqual((kpi['meals_served'], kpi['meals_allowed']), (2, 5))
        self.assertEqual((kpi['drinks_served'], kpi['drinks_allowed']), (1, 5))
        self.assertEqual(kpi['rejected'], 1)

    def test_redemption_series_is_cumulative_in_event_tz(self):
        series = self._data()['redemption_series']
        # buckets end at 16:15, 16:30, 16:45 local time; the rejected scan does not count
        self.assertEqual(series['labels'], ['16:15', '16:30', '16:45'])
        self.assertEqual(series['meal'], [1, 1, 2])
        self.assertEqual(series['drinks'], [0, 1, 1])

    def test_latest_scans_include_rejected(self):
        latest = self._data()['latest']
        self.assertEqual([(r['time'], r['kind'], r['state']) for r in latest], [
            ('16:45:00', 'meal', 'rejected'), ('16:40:00', 'meal', 'valid'),
            ('16:20:00', 'drinks', 'valid'), ('16:05:00', 'meal', 'valid')])
        self.assertEqual(latest[0]['reason'], 'Already redeemed')

    def test_staff_rows(self):
        staff = self._data()['staff']
        bar = next(r for r in staff['rows'] if r['user_id'] == self.scanner.id)
        self.assertEqual((bar['station'], bar['station_type'], bar['drinks'], bar['total']), ('Bar 1', 'bar', 1, 1))
        self.assertEqual(sum(bar['spark']), 1)
        self.assertEqual(len(staff['buckets']), 16)

    def test_catering_and_registrations(self):
        data = self._data()
        # every option is listed (the caterer plans for each), then the guests who did not choose
        self.assertEqual(data['catering']['meal'], [
            {'name': 'Non-vegetarian', 'count': 0, 'muted': False},
            {'name': 'Vegetarian', 'count': 2, 'muted': False},
            {'name': 'Not specified', 'count': 3, 'muted': True}])
        self.assertEqual(data['catering']['missing'], 3)
        self.assertEqual(sum(day['count'] for day in data['registrations']), 5)

    def test_empty_event(self):
        event = self.env['event.event'].create({
            'name': 'Empty', 'date_begin': datetime(2030, 1, 1, 8), 'date_end': datetime(2030, 1, 1, 9),
        })
        data = self.env['event.event'].get_voucher_dashboard(event.id)
        self.assertEqual(data['kpi']['registered'], 0)
        self.assertEqual(data['redemption_series']['labels'], [])
        self.assertEqual(data['latest'], [])
        self.assertEqual(data['staff']['rows'], [])

    def test_default_event_prefers_ongoing(self):
        with patch.object(fields.Datetime, 'now', return_value=datetime(2030, 12, 13, 15, 0)):
            result = self.env['event.event'].ilri_dashboard_events()
        self.assertEqual(result['default_id'], self.event.id)
