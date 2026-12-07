"""5-digit short codes under the QR codes: give one to every existing token. The QR links do not
change, so tickets already sent keep working (their printed 10-character code is still accepted)."""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    count = env['ilri.voucher.token']._ilri_fill_short_codes()
    _logger.info("ilri_event_voucher: 5-digit short codes for %s QR tokens", count)
