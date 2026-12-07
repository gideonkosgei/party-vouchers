"""'Check-in required' (on/off) became 'Meals and drinks before check-in' (allowed / check in at the bar
or food counter / refused). Events that required check-in keep the one-tap 'Check in & serve'."""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    cr.execute("""SELECT 1 FROM information_schema.columns
                  WHERE table_name = 'event_event' AND column_name = 'ilri_require_checkin'""")
    if not cr.fetchone():
        return
    cr.execute("""UPDATE event_event SET ilri_before_checkin = 'check_in_here'
                  WHERE ilri_require_checkin IS TRUE""")
    _logger.info("ilri_event_voucher: %s event(s) keep check-in before meals and drinks", cr.rowcount)
