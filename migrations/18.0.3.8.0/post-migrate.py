"""Complimentary guests are now served like everyone (the event's meal and drinks). Comp guests issued
before held the comp numbers as their whole allowance (comp_extra_*): reset those, or they would get
both."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    comps = env['event.registration'].search([('is_comp', '=', True), ('ilri_allowance_fixed', '=', False)])
    comps.write({'comp_extra_meals': 0, 'comp_extra_drinks': 0})
    comps._compute_allowances()
