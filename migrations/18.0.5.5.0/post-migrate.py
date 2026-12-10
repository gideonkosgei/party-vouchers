"""Dessert is the dessert part of the meal voucher. Every event starts in the 'separate' mode (plate and
dessert each scanned once), already printed tickets included: the meal voucher keeps its one QR. Meals
served before parts existed count as the plate. Food stations serve the plate unless set otherwise, and a
shared 'Dessert table' station is added. Meal and drink allowances are not touched."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    cr.execute("UPDATE event_event SET ilri_dessert_mode = 'separate' WHERE ilri_dessert_mode IS NULL")
    cr.execute("UPDATE event_event SET ilri_dessert_buffer = 10 WHERE ilri_dessert_buffer IS NULL")
    cr.execute("UPDATE ilri_voucher_redemption SET part = 'plate' WHERE kind = 'meal' AND part IS NULL")
    cr.execute("UPDATE ilri_voucher_station SET serves = 'plate' WHERE serves IS NULL")
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    env.invalidate_all()
    events = env['event.event'].search([])
    events._ilri_ensure_dessert_station()
    attendees = env['event.registration'].search([])
    attendees._ilri_set_dessert_allowance()
    attendees._compute_redemptions()
    attendees._compute_progress()
    attendees.flush_recordset()
