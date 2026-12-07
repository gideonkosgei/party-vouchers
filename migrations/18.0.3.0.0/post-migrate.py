"""18.0.3.0.0: four-field registration, attendee status, scan statuses, per-event configuration.

- dietary/beverage free text becomes the meal_preference / drink_preference selections
  (unrecognised or empty values stay "Not specified"); the text columns are kept
- every event gets its catering options
- earlier scans get a status code; registrations get their attendee status, check-in details,
  last activity, ticket email state (from the event's 'after registration' emails) and source
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    from odoo.addons.ilri_event_voucher.models.event_registration import ilri_parse_drink, ilri_parse_meal

    env = api.Environment(cr, SUPERUSER_ID, {})
    env['event.event'].with_context(active_test=False).search([])._ilri_ensure_options()

    cr.execute("""SELECT id, dietary_preference, beverage_preference FROM event_registration
                   WHERE meal_preference IS NULL OR drink_preference IS NULL""")
    mapped = unknown = 0
    for reg_id, diet, drink in cr.fetchall():
        meal_key, drink_key = ilri_parse_meal(diet), ilri_parse_drink(drink)
        unknown += bool(diet and not meal_key) + bool(drink and not drink_key)
        cr.execute("""UPDATE event_registration
                         SET meal_preference = COALESCE(meal_preference, %s),
                             drink_preference = COALESCE(drink_preference, %s)
                       WHERE id = %s""", [meal_key or None, drink_key or None, reg_id])
        mapped += 1
    _logger.info("ilri_event_voucher: mapped preferences of %s registrations (%s unrecognised values)",
                 mapped, unknown)

    # scan statuses
    cr.execute("""
        UPDATE ilri_voucher_redemption SET status = CASE
            WHEN state = 'valid' AND kind = 'checkin' THEN 'checked_in'
            WHEN state = 'valid' AND kind = 'meal' THEN 'meal_redeemed'
            WHEN state = 'valid' THEN 'drink_redeemed'
            WHEN reject_reason = 'already_redeemed' AND kind = 'checkin' THEN 'already_checked_in'
            WHEN reject_reason IN ('not_checked_in', 'wrong_station') THEN reject_reason
            ELSE COALESCE(reject_reason, 'invalid_code') END
         WHERE status IS NULL""")
    cr.execute("""UPDATE ilri_voucher_redemption SET state = 'attention'
                   WHERE state = 'rejected' AND status IN ('not_checked_in', 'wrong_station')""")

    # source, ticket email, cancellation
    cr.execute("UPDATE event_registration SET ilri_source = 'import' WHERE ilri_imported AND ilri_source IS NULL")
    cr.execute("UPDATE event_registration SET ilri_source = 'comp' WHERE comp_batch_id IS NOT NULL AND ilri_source IS NULL")
    cr.execute("""
        UPDATE event_registration reg
           SET ticket_email_state = 'sent', ticket_sent_at = sub.sent
          FROM (SELECT mr.registration_id, max(COALESCE(mr.write_date, mr.create_date)) AS sent
                  FROM event_mail_registration mr JOIN event_mail m ON m.id = mr.scheduler_id
                 WHERE m.interval_type = 'after_sub' AND mr.mail_sent
              GROUP BY 1) sub
         WHERE reg.id = sub.registration_id""")
    _logger.info("ilri_event_voucher: %s tickets marked as emailed", cr.rowcount)
    cr.execute("UPDATE event_registration SET ticket_email_state = 'not_sent' WHERE ticket_email_state IS NULL")
    cr.execute("""UPDATE event_registration SET ilri_cancelled_at = write_date, ilri_cancelled_by = write_uid
                   WHERE state = 'cancel' AND ilri_cancelled_at IS NULL""")

    registrations = env['event.registration'].with_context(active_test=False).search([])
    for name in ('meal_allowance', 'drinks_allowance', 'meal_count', 'ilri_preferences_missing'):
        env.add_to_compute(registrations._fields[name], registrations)
    scans = env['ilri.voucher.redemption'].search([])
    env.add_to_compute(scans._fields['severity'], scans)
    env.flush_all()
    _logger.info("ilri_event_voucher: recomputed the status of %s registrations", len(registrations))
