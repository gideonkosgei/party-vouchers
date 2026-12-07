"""The drinks allowance now follows the drink chosen at the bar (Wine: 1 holds for a guest registered
for beer). Recompute it for every attendee whose drink choice is already locked."""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    Reg = env['event.registration'].with_context(active_test=False)
    regs = Reg.search([('drink_choice_locked', '=', True)])
    before = {reg.id: reg.drinks_allowance for reg in regs}
    env.add_to_compute(Reg._fields['drinks_allowance'], regs)
    env.add_to_compute(Reg._fields['meal_allowance'], regs)
    regs.flush_recordset()
    changed = [reg for reg in regs if reg.drinks_allowance != before[reg.id]]
    _logger.info("ilri_event_voucher: drinks allowance follows the chosen drink: %s of %s attendees changed",
                 len(changed), len(regs))
    for reg in changed:
        if reg.drinks_count > reg.drinks_allowance:
            _logger.warning("ilri_event_voucher: registration %s already had %s drinks; allowance is now %s",
                            reg.id, reg.drinks_count, reg.drinks_allowance)
