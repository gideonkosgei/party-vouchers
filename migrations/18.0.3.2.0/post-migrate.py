"""QR link tokens (admission, meal, drinks) for every registration that has none yet."""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    # tickets sent before this version carry the old plain QR codes
    cr.execute("UPDATE event_registration SET ilri_qr_ticket_sent = FALSE")
    registrations = env['event.registration'].with_context(active_test=False).search([])
    for start in range(0, len(registrations), 500):
        registrations[start:start + 500]._ilri_ensure_tokens()
    _logger.info("ilri_event_voucher: QR tokens for %s registrations (%s tokens)", len(registrations),
                 env['ilri.voucher.token'].search_count([]))
