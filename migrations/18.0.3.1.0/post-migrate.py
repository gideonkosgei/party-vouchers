"""PIN sign-in: one scanner record per person who scanned (or was on a station's staff list) per event,
linked to their Odoo user, with no PIN yet; their past scans now point at it."""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    Scanner = env['ilri.voucher.scanner']
    Station = env['ilri.voucher.station']
    cr.execute("""
        SELECT DISTINCT r.event_id, r.user_id
          FROM ilri_voucher_redemption r
          JOIN res_users u ON u.id = r.user_id
         WHERE r.event_id IS NOT NULL AND r.user_id IS NOT NULL AND r.scanner_id IS NULL AND NOT u.share
    """)
    pairs = set(cr.fetchall())
    # people on a station's staff list, for the events that station serves (all running events if none)
    open_events = env['event.event'].search([('is_finished', '=', False)])
    for station in Station.search([('user_ids', '!=', False)]):
        for event in (station.event_id or open_events):
            pairs.update((event.id, user.id) for user in station.user_ids)
    created = 0
    for event_id, user_id in sorted(pairs):
        if Scanner.search_count([('event_id', '=', event_id), ('user_id', '=', user_id)]):
            continue
        event, user = env['event.event'].browse(event_id), env['res.users'].browse(user_id)
        stations = Station.search([('user_ids', 'in', user.id), ('event_id', 'in', [False, event.id])])
        scanner = Scanner.create({
            'name': user.name, 'event_id': event.id, 'user_id': user.id, 'station_ids': [(6, 0, stations.ids)],
        })
        cr.execute("""UPDATE ilri_voucher_redemption SET scanner_id = %s
                       WHERE event_id = %s AND user_id = %s AND scanner_id IS NULL""", [scanner.id, event.id, user.id])
        created += 1
    _logger.info("ilri_event_voucher: %s scanner record(s) created for existing scanning staff (PIN not set)", created)
