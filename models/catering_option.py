import re

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .event_registration import DRINK_PREFERENCES, MEAL_PREFERENCES

BASE = {'meal': MEAL_PREFERENCES, 'drink': DRINK_PREFERENCES}
FIELD = {'meal': 'meal_preference', 'drink': 'drink_preference'}


class IlriCateringOption(models.Model):
    """A dietary or beverage choice offered to the guests of one event. The registration stores the
    option's code in meal_preference / drink_preference; the label shown is the event's."""
    _name = 'ilri.catering.option'
    _description = 'Catering Option'
    _order = 'kind, sequence, id'

    event_id = fields.Many2one('event.event', required=True, ondelete='cascade', index=True)
    kind = fields.Selection([('meal', 'Dietary'), ('drink', 'Beverage')], required=True)
    code = fields.Char(required=True, readonly=True)
    name = fields.Char('Label', required=True, translate=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    attendee_count = fields.Integer('Attendees', compute='_compute_attendee_count')

    _sql_constraints = [
        ('code_unique', 'UNIQUE(event_id, kind, code)', 'Each option code appears once per event.'),
    ]

    def _compute_attendee_count(self):
        for option in self:
            option.attendee_count = self.env['event.registration'].search_count([
                ('event_id', '=', option.event_id.id), ('state', 'in', ('open', 'done')),
                (FIELD[option.kind], '=', option.code)])

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if not vals.get('code'):
                vals['code'] = re.sub(r'[^a-z0-9]+', '_', (vals.get('name') or 'option').lower()).strip('_')[:30] \
                    or 'option'
        return super().create(vals_list)

    def unlink(self):
        for option in self:
            if option.attendee_count:
                raise UserError(_("%(option)s is chosen by %(n)s attendee(s): archive it instead.",
                                  option=option.name, n=option.attendee_count))
        return super().unlink()

    @api.model
    def _ilri_selection(self, kind):
        """All codes any event offers (the database must accept them), the built-in ones first."""
        selection = list(BASE[kind])
        known = {code for code, _label in selection}
        if 'ilri_catering_option' in self.env.registry.models and self.env.registry.ready:
            self.env.cr.execute("""SELECT DISTINCT ON (code) code, name->>'en_US' FROM ilri_catering_option
                                   WHERE kind = %s ORDER BY code, id""", [kind])
            selection += [(code, label) for code, label in self.env.cr.fetchall() if code not in known]
        return selection
