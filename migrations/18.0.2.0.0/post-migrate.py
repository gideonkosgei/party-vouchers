"""18.0.2.0.0: scan log with results and stations, complimentary vouchers, per-attendee meal allowance.

Existing data is kept: every earlier voucher scan becomes a valid scan, and the allowances and
redemption counts of existing attendees are recomputed with the new rules (no comp extras yet,
so their values are unchanged).
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

# Registrations created in one go (same user, same minute, same event, at least this many)
# came from the attendee import, which only started flagging its records in this version.
IMPORT_BURST = 10


def migrate(cr, version):
    if not version:
        return
    cr.execute("UPDATE ilri_voucher_redemption SET state = 'valid' WHERE state IS NULL")
    cr.execute("""
        UPDATE ilri_voucher_redemption scan
           SET event_id = reg.event_id
          FROM event_registration reg
         WHERE scan.registration_id = reg.id AND scan.event_id IS NULL
    """)
    cr.execute("""
        UPDATE event_registration reg
           SET ilri_imported = TRUE
          FROM (SELECT create_uid, event_id, date_trunc('minute', create_date) AS minute
                  FROM event_registration
              GROUP BY 1, 2, 3
                HAVING count(*) >= %s) burst
         WHERE reg.create_uid = burst.create_uid
           AND reg.event_id = burst.event_id
           AND date_trunc('minute', reg.create_date) = burst.minute
           AND reg.ilri_imported IS NOT TRUE
    """, [IMPORT_BURST])
    _logger.info("ilri_event_voucher: flagged %s registrations as imported", cr.rowcount)

    env = api.Environment(cr, SUPERUSER_ID, {})
    registrations = env['event.registration'].with_context(active_test=False).search([])
    fields = registrations._fields
    env.add_to_compute(fields['meal_allowance'], registrations)
    env.add_to_compute(fields['drinks_allowance'], registrations)
    env.add_to_compute(fields['meal_count'], registrations)
    registrations.flush_recordset()
    env.flush_all()
    _logger.info("ilri_event_voucher: recomputed allowances of %s registrations", len(registrations))
