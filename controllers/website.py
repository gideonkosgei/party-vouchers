import re

from werkzeug.urls import url_encode

from odoo import http
from odoo.http import request
from odoo.tools import email_normalize

from odoo.addons.website_event.controllers.main import WebsiteEventController

EMAIL = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')


class IlriWebsiteEventController(WebsiteEventController):
    """Website registration asks the same four details as the backend dialog, and checks them the same way."""

    def _ilri_problem(self, event, registrations):
        meal_codes = {code for code, _label in event._ilri_options('meal')}
        drink_codes = {code for code, _label in event._ilri_options('drink')}
        Registration = request.env['event.registration'].sudo()
        seen = set()
        for values in registrations:
            name = (values.get('name') or '').strip()
            email = (values.get('email') or '').strip()
            if event.ilri_require_name and not name:
                return 'name'
            if event.ilri_require_email and not email:
                return 'email'
            if email and (not EMAIL.match(email) or not email_normalize(email)):
                return 'email'
            if event.ilri_require_meal and values.get('meal_preference') not in meal_codes:
                return 'meal'
            if event.ilri_require_drink and values.get('drink_preference') not in drink_codes:
                return 'drink'
            if email and event.ilri_duplicate_email_policy == 'block':
                normalized = email_normalize(email)
                if normalized in seen or Registration.new({'event_id': event.id, 'email': email})._ilri_find_duplicate():
                    return 'duplicate'
                seen.add(normalized)
        return None

    @http.route()
    def registration_confirm(self, event, **post):
        if not event.sudo().ilri_website_open:
            return request.redirect('/event/%s/register?%s' % (event.id, url_encode({'registration_error_code': 'ilri_closed'})))
        registrations = self._process_attendees_form(event, post)
        problem = self._ilri_problem(event.sudo(), registrations)
        if problem:
            return request.redirect('/event/%s/register?%s' % (
                event.id, url_encode({'registration_error_code': 'ilri_%s' % problem})))
        return super().registration_confirm(event, **post)

    def _create_attendees_from_registration_post(self, event, registration_data):
        for values in registration_data:
            values['ilri_source'] = 'website'
        return super()._create_attendees_from_registration_post(event, registration_data)
