"""Nominee lines: one per nominee of a vote category (the category's nominee_ids), with the display order,
a short blurb for the big screen's spotlight and an optional photo with its crop.

The photo is a manager's upload. It is resized to 1200 px and stripped of EXIF. Only event managers can
read it in the backend (field groups); the big screen reads it with its display key, and voters read it
on the voting page with their ticket token. The crop is a focal point and a zoom: {x, y} in percent of
the picture and zoom >= 1. Every shape (the circle, the portrait card) shows the same point at the same
relative place: object-position x% y%, scaled by zoom around that point.
"""
import base64

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .screen_content import clean_photo

NOMINEE_PHOTO_SIDE = 1200
BLURB_MAX = 200
DEFAULT_CROP = {'x': 50, 'y': 50, 'zoom': 1}


def clean_crop(crop):
    """{x, y, zoom} within bounds (x, y: 0-100; zoom: 1-3), whatever the client sent."""
    crop = crop if isinstance(crop, dict) else {}

    def number(key, low, high, default):
        try:
            value = float(crop.get(key, default))
        except (TypeError, ValueError):
            value = default
        return round(min(max(value, low), high), 2)
    return {'x': number('x', 0, 100, 50), 'y': number('y', 0, 100, 50), 'zoom': number('zoom', 1, 3, 1)}


def clean_nominee_photo(value):
    """A base64 photo (str or bytes) made safe: upright, at most 1200 px, JPEG without metadata."""
    raw = value if isinstance(value, bytes) else value.encode()
    return base64.b64encode(clean_photo(base64.b64decode(raw), NOMINEE_PHOTO_SIDE))


class IlriCroppedPhoto(models.AbstractModel):
    """An optional manager-only photo (1200 px, no EXIF) with its crop: nominees, long service honorees."""
    _name = 'ilri.cropped.photo.mixin'
    _description = 'Photo with crop'

    photo = fields.Image('Photo', max_width=NOMINEE_PHOTO_SIDE, max_height=NOMINEE_PHOTO_SIDE,
                         groups='event.group_event_manager')
    photo_crop = fields.Json('Photo crop', help="Focal point and zoom: {x, y, zoom}.")
    has_photo = fields.Boolean('Has photo', compute='_compute_has_photo')
    photo_unique = fields.Char('Photo version', readonly=True, copy=False,
                               help="Changes with the photo or its crop: caches load the new one.")

    @api.depends('photo_unique')
    def _compute_has_photo(self):
        for record in self:
            record.has_photo = bool(record.photo_unique)

    def _check_manager(self):
        if not self.env.su and not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can change this."))

    def _prepare_photo_vals(self, vals):
        vals = dict(vals)
        if 'photo' in vals:
            if vals['photo'] and not self.env.context.get('ilri_photo_clean'):
                vals['photo'] = clean_nominee_photo(vals['photo'])
            if 'photo_crop' not in vals:
                vals['photo_crop'] = dict(DEFAULT_CROP) if vals['photo'] else False
            vals['photo_unique'] = fields.Datetime.now().strftime('%Y%m%d%H%M%S%f') if vals['photo'] else False
        if vals.get('photo_crop'):
            vals['photo_crop'] = clean_crop(vals['photo_crop'])
            vals.setdefault('photo_unique', fields.Datetime.now().strftime('%Y%m%d%H%M%S%f'))
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        self._check_manager()
        vals_list = [self._prepare_photo_vals(vals) for vals in vals_list]
        # the photo is already at most 1200 px: Odoo's attachment resize leaves it alone
        return super(IlriCroppedPhoto, self.with_context(image_no_postprocess=True)).create(vals_list)

    def write(self, vals):
        self._check_manager()
        return super(IlriCroppedPhoto, self.with_context(image_no_postprocess=True)).write(
            self._prepare_photo_vals(vals))

    def unlink(self):
        self._check_manager()
        return super().unlink()

    def _ilri_crop(self):
        self.ensure_one()
        return clean_crop(self.photo_crop) if self.photo_crop else dict(DEFAULT_CROP)


class EventVoteNominee(models.Model):
    _name = 'event.vote.nominee'
    _inherit = ['ilri.cropped.photo.mixin']
    _description = 'Vote Nominee'
    _order = 'category_id, sequence, id'
    _rec_name = 'registration_id'

    category_id = fields.Many2one('event.vote.category', 'Category', required=True, index=True, ondelete='cascade')
    event_id = fields.Many2one(related='category_id.event_id', store=True, index=True)
    registration_id = fields.Many2one('event.registration', 'Nominee', required=True, index=True, ondelete='cascade')
    department = fields.Char(related='registration_id.department')
    sequence = fields.Integer('Order', default=10, help="Display order on the big screen (then by name).")
    blurb = fields.Char('Blurb', help="One or two lines for the big screen's nominee spotlight.")

    _sql_constraints = [('category_registration_unique', 'UNIQUE(category_id, registration_id)',
                         'A person is a nominee once per category.')]

    @api.constrains('blurb')
    def _check_blurb(self):
        for line in self:
            if len(line.blurb or '') > BLURB_MAX:
                raise ValidationError(_("Blurbs are at most %s characters.", BLURB_MAX))

    def write(self, vals):
        if vals.get('blurb'):
            vals = dict(vals, blurb=' '.join(vals['blurb'].split()))
        res = super().write(vals)
        if {'photo', 'photo_crop', 'sequence', 'blurb'} & set(vals):
            self.event_id._ilri_screen_touch()
        return res


class EventVoteCategory(models.Model):
    _inherit = 'event.vote.category'

    nominee_line_ids = fields.One2many('event.vote.nominee', 'category_id', 'Nominee lines')

    @api.model_create_multi
    def create(self, vals_list):
        categories = super().create(vals_list)
        categories._ilri_sync_nominee_lines()
        return categories

    def write(self, vals):
        res = super().write(vals)
        if 'nominee_ids' in vals:
            self._ilri_sync_nominee_lines()
        return res

    def _ilri_sync_nominee_lines(self):
        """One line per nominee: new nominees get a line, removed ones lose theirs (and its photo)."""
        Line = self.env['event.vote.nominee'].sudo()
        for category in self.sudo():
            lines = {line.registration_id.id: line for line in category.nominee_line_ids}
            wanted = set(category.nominee_ids.ids)
            Line.browse([line.id for rid, line in lines.items() if rid not in wanted]).unlink()
            missing = [rid for rid in category.nominee_ids.ids if rid not in lines]
            if missing:
                Line.create([{'category_id': category.id, 'registration_id': rid} for rid in missing])

    @api.model
    def _ilri_sync_all_nominee_lines(self):
        """On install and upgrade: categories made before nominee lines existed get theirs."""
        self.sudo().search([('nominee_ids', '!=', False)])._ilri_sync_nominee_lines()

    def _ilri_nominee_lines(self):
        """{registration id: line} of this category."""
        self.ensure_one()
        return {line.registration_id.id: line for line in self.sudo().nominee_line_ids}

    def _ilri_display_order(self, registrations):
        """Nominees in display order: the lines' order, then by name."""
        self.ensure_one()
        lines = self._ilri_nominee_lines()
        return registrations.sorted(lambda r: (lines[r.id].sequence if r.id in lines else 10, (r.name or '').lower()))
