from odoo import api, fields, models


class EventRegistrationWebsite(models.Model):
    _inherit = 'event.registration'

    def _get_website_registration_allowed_fields(self):
        return super()._get_website_registration_allowed_fields() | {'meal_preference', 'drink_preference'}


class EventEventWebsite(models.Model):
    _inherit = 'event.event'

    ilri_website_open = fields.Boolean('Website Registration Open', compute='_compute_ilri_website_open')

    @api.depends('ilri_website_registration', 'ilri_registration_deadline')
    def _compute_ilri_website_open(self):
        now = fields.Datetime.now()
        for event in self:
            event.ilri_website_open = event.ilri_website_registration and (
                not event.ilri_registration_deadline or now <= event.ilri_registration_deadline)
