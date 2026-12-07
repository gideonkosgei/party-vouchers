"""Scanner PINs kept the expiry of the event's first dates: after the event was moved they expired early.
Every scanner whose PIN expires before its event's default (the day after the event ends) gets that default."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    for event in env['event.event'].search([('date_end', '!=', False)]):
        expiry = event._ilri_pin_expiry()
        event.ilri_scanner_ids.filtered(lambda s: s.pin_expires_at and s.pin_expires_at < expiry).write(
            {'pin_expires_at': expiry})
