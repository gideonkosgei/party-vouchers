from odoo import api, fields, models


class IlriVoucherStation(models.Model):
    _name = 'ilri.voucher.station'
    _description = 'Voucher Scanning Station'
    _order = 'sequence, name, id'

    name = fields.Char('Station', required=True)
    sequence = fields.Integer(default=10)
    event_id = fields.Many2one('event.event', 'Event', ondelete='cascade', index='btree_not_null',
                               help="Leave empty to use this station at every event.")
    station_type = fields.Selection([
        ('gate', 'Gate'),
        ('bar', 'Bar'),
        ('food', 'Food'),
        ('roaming', 'Roaming'),
    ], 'Type', required=True, default='bar',
        help="Gate checks attendees in, Bar redeems drinks, Food redeems meals (see Serves), Roaming can do all of them.")
    serves = fields.Selection([
        ('plate', 'Plate'),
        ('dessert', 'Dessert'),
        ('plate_and_dessert', 'Plate + dessert (asks)'),
    ], 'Serves', default='plate', required=True,
        help="Food stations, when the event's dessert is scanned apart from the plate: what this counter "
             "serves. A counter serving both asks which part while both are available.")
    active = fields.Boolean(default=True)
    service_start = fields.Float('Service From', help="Local time the station opens (empty: when the event opens).")
    service_end = fields.Float('Service Until', help="Local time the station closes (empty: when the event closes).")
    scanner_ids = fields.Many2many('ilri.voucher.scanner', 'ilri_voucher_scanner_station_rel', 'station_id',
                                   'scanner_id', 'Assigned Scanners',
                                   help="PIN scanners assigned to this station (a scanner without stations works at all).")
    user_ids = fields.Many2many('res.users', 'ilri_voucher_station_user_rel', 'station_id', 'user_id',
                                'Staff', domain=[('share', '=', False)],
                                help="Who may scan at this station. Leave empty to let any registration desk user scan here.")

    @api.depends('name', 'event_id')
    def _compute_display_name(self):
        for station in self:
            station.display_name = station.name

    def _ilri_serves(self):
        """What a meal scan here serves in the 'separate' dessert mode: plate, dessert or plate_and_dessert
        (no station or a roaming one: either part, asking while both are left)."""
        return (self.serves or 'plate') if self.station_type == 'food' else 'plate_and_dessert'

    def _ilri_card_label(self):
        """'Food counter A · Plate', 'Dessert table · Dessert' on the station cards."""
        self.ensure_one()
        if self.station_type != 'food':
            return self.name
        return '%s · %s' % (self.name, dict(self._fields['serves']._description_selection(self.env))[self.serves or 'plate'])

    def _ilri_allows(self, user):
        self.ensure_one()
        return not self.user_ids or user in self.user_ids

    @api.model
    def _ilri_available(self, event=None):
        """Active stations the current user may scan at (for one event, or all events)."""
        domain = [('active', '=', True)]
        if event:
            domain.append(('event_id', 'in', [False, event.id]))
        else:
            domain.append(('event_id', 'in', [False] + self.env['event.event'].search([('is_finished', '=', False)]).ids))
        return self.sudo().search(domain).filtered(lambda s: s._ilri_allows(self.env.user)).with_env(self.env)
