"""Big screen content: what attendees send from their ticket page (photos, thank-you notes, cultures, poll
answers) and what the committee enters (programme, greetings, milestones, colleague spotlights, polls).

Nothing an attendee sends reaches the big screen before a manager approves it. The scenes that show this
content, the rotation between them and the payload the big screen polls are in screen_scenes.py.
"""
import io
import re

from PIL import Image, ImageOps

try:  # HEIC/HEIF photos (iPhones) when pillow-heif is installed on the server
    from pillow_heif import register_heif_opener
    register_heif_opener()
    HEIC = True
except ImportError:
    HEIC = False

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

POST_KINDS = [('photo', 'Photo'), ('message', 'Thank-you'), ('culture', 'Culture')]
POST_STATES = [('pending', 'Waiting for approval'), ('approved', 'Approved'), ('hidden', 'Hidden')]
CAPTION_MAX = 80
MESSAGE_MAX = 140
CULTURE_MAX = 40
QUOTE_MAX = 160
PHOTO_MAX_BYTES = 10 * 1024 * 1024
PHOTO_MAX_SIDE = 2000
PHOTO_MAX_PIXELS = 60_000_000          # a bigger picture is not a phone photo (decompression bombs)
LIMITS = {'photo': 10, 'message': 5, 'culture': 2}   # per attendee and event, whatever their state


def public_name(name):
    """'Amina W.': first name and the initial of the last one; never the full name or anything else."""
    parts = (name or '').split()
    if not parts:
        return ''
    return parts[0] if len(parts) == 1 else '%s %s.' % (parts[0], parts[-1][0].upper())


def normalise_culture(text):
    """'  kikuyu   ' -> 'Kikuyu' (shown), 'kikuyu' (grouped): case and spacing never make two cultures."""
    words = ' '.join((text or '').split()).split(' ')
    shown = ' '.join(w[:1].upper() + w[1:] for w in words if w)
    return shown, shown.lower()


def is_heic(data):
    return data[4:12] in (b'ftypheic', b'ftypheix', b'ftyphevc', b'ftypmif1', b'ftypmsf1', b'ftypheif')


def clean_photo(data, max_side=PHOTO_MAX_SIDE):
    """A phone photo made safe for the big screen: turned upright, at most max_side px on the long edge,
    re-encoded as JPEG without any metadata (EXIF location, camera, owner...). Raises UserError when it is
    not a picture."""
    if not data:
        raise UserError(_("Choose a photo."))
    if len(data) > PHOTO_MAX_BYTES:
        raise UserError(_("This photo is larger than 10 MB."))
    try:
        image = Image.open(io.BytesIO(data))
        if image.width * image.height > PHOTO_MAX_PIXELS:
            raise UserError(_("This photo is too large."))
        image.load()
        image = ImageOps.exif_transpose(image)
    except UserError:
        raise
    except Exception:  # noqa: BLE001 - PIL raises many kinds of errors on bad files
        if not HEIC and is_heic(data):
            raise UserError(_("HEIC photos cannot be read on this server. Save it as JPG and try again."))
        raise UserError(_("This file is not a photo."))
    image.thumbnail((max_side, max_side), Image.LANCZOS)
    if image.mode in ('RGBA', 'LA', 'P'):
        image = image.convert('RGBA')
        flat = Image.new('RGB', image.size, (255, 255, 255))
        flat.paste(image, mask=image.split()[-1])
        image = flat
    elif image.mode != 'RGB':
        image = image.convert('RGB')
    out = io.BytesIO()
    image.save(out, 'JPEG', quality=86, optimize=True)   # no exif=..., no comment: nothing but pixels
    return out.getvalue()


class EventScreenPost(models.Model):
    """A photo, thank-you note or culture sent for the big screen."""
    _name = 'event.screen.post'
    _description = 'Big Screen Post'
    _order = 'create_date desc, id desc'
    _rec_name = 'display_text'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    registration_id = fields.Many2one('event.registration', 'Attendee', index=True, ondelete='set null')
    kind = fields.Selection(POST_KINDS, required=True, index=True)
    image = fields.Image('Photo', max_width=PHOTO_MAX_SIDE, max_height=PHOTO_MAX_SIDE)
    image_1024 = fields.Image('Photo (screen)', related='image', max_width=1024, max_height=1024, store=True)
    image_256 = fields.Image('Photo (thumbnail)', related='image', max_width=256, max_height=256, store=True)
    text = fields.Char('Text', help="The caption of a photo, the thank-you note or the culture.")
    culture_key = fields.Char('Culture Key', index=True, readonly=True,
                              help="The culture in lower case: entries with the same key are one culture.")
    state = fields.Selection(POST_STATES, 'Status', required=True, index=True, default='pending')
    approved_by = fields.Many2one('res.users', 'Approved By', readonly=True)
    approved_at = fields.Datetime('Approved At', readonly=True)
    is_profile = fields.Boolean('Profile photo', help="The attendee's picture on the big screen when they are a "
                                "nominee without an uploaded nominee photo (approved photos only).")
    author = fields.Char('By', compute='_compute_author')
    display_text = fields.Char('Post', compute='_compute_display_text')

    @api.depends('registration_id.name', 'create_uid.name')
    def _compute_author(self):
        for post in self:
            post.author = public_name(post.registration_id.name if post.registration_id else post.create_uid.name)

    @api.depends('kind', 'text')
    def _compute_display_text(self):
        kinds = dict(POST_KINDS)
        for post in self:
            post.display_text = post.text or kinds.get(post.kind, '')

    @api.constrains('kind', 'text', 'image')
    def _check_text(self):
        for post in self:
            text = post.text or ''
            if post.kind == 'photo':
                if not post.image:
                    raise ValidationError(_("A photo post needs a photo."))
                if len(text) > CAPTION_MAX:
                    raise ValidationError(_("Captions are at most %s characters.", CAPTION_MAX))
            elif post.kind == 'message':
                if not text.strip():
                    raise ValidationError(_("Write a thank-you note."))
                if len(text) > MESSAGE_MAX:
                    raise ValidationError(_("Thank-you notes are at most %s characters.", MESSAGE_MAX))
            elif post.kind == 'culture':
                if not text.strip():
                    raise ValidationError(_("Name a culture."))
                if len(text) > CULTURE_MAX:
                    raise ValidationError(_("A culture is at most %s characters.", CULTURE_MAX))

    def _check_manager(self):
        if not self.env.su and not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can approve big screen content."))

    @api.model_create_multi
    def create(self, vals_list):
        manager = self.env.user.has_group('event.group_event_manager')
        for vals in vals_list:
            vals['text'] = ' '.join((vals.get('text') or '').split()) or False
            if vals.get('kind') == 'culture' and vals.get('text'):
                vals['text'], vals['culture_key'] = normalise_culture(vals['text'])
            if vals.get('kind') == 'photo' and vals.get('image') and not self.env.context.get('ilri_photo_clean'):
                import base64
                raw = vals['image'] if isinstance(vals['image'], bytes) else vals['image'].encode()
                vals['image'] = base64.b64encode(clean_photo(base64.b64decode(raw)))
            # a manager's own upload (not on behalf of an attendee) is approved straight away
            if 'state' not in vals:
                vals['state'] = 'approved' if manager and not vals.get('registration_id') else 'pending'
            if vals['state'] == 'approved':
                vals.setdefault('approved_by', self.env.user.id)
                vals.setdefault('approved_at', fields.Datetime.now())
        # the photo is already at most 2000 px: Odoo's attachment resize (1920 px by default) leaves it alone
        return super(EventScreenPost, self.with_context(image_no_postprocess=True)).create(vals_list)

    def write(self, vals):
        if {'state', 'text', 'is_profile'} & set(vals):
            self._check_manager()
        if vals.get('text') and any(p.kind == 'culture' for p in self):
            shown, key = normalise_culture(vals['text'])
            vals = dict(vals, text=shown, culture_key=key)
        return super().write(vals)

    # ------------------------------------------------------------ approval

    def action_approve(self):
        self._check_manager()
        self.sudo().write({'state': 'approved', 'approved_by': self.env.user.id,
                           'approved_at': fields.Datetime.now()})
        self.event_id._ilri_screen_touch()
        return True

    def action_hide(self):
        self._check_manager()
        self.sudo().write({'state': 'hidden'})
        self.event_id._ilri_screen_touch()
        return True

    def action_merge_cultures(self):
        """Duplicate cultures ('Kikuyu', 'Agikuyu') become one: the most shared spelling wins."""
        self._check_manager()
        cultures = self.filtered(lambda p: p.kind == 'culture')
        if len(set(cultures.mapped('culture_key'))) < 2:
            raise UserError(_("Select at least two different cultures to merge."))
        if len(cultures.event_id) > 1:
            raise UserError(_("Merge cultures of one event at a time."))
        keys = set(cultures.mapped('culture_key'))
        group = self.sudo().search([('event_id', '=', cultures.event_id.id), ('kind', '=', 'culture'),
                                    ('culture_key', 'in', list(keys))])
        counts = {}
        for post in group:
            counts.setdefault(post.culture_key, [0, post])
            counts[post.culture_key][0] += 1
        target = max(counts.values(), key=lambda c: (c[0], -c[1].id))[1]
        group.sudo().with_context(ilri_merge=True).write({'text': target.text})
        self.event_id._ilri_screen_touch()
        return True


class EventProgrammeItem(models.Model):
    """A line of the evening's programme. Times are in the event's time zone (East African Time) on the
    event's first day: 19.5 is 19:30."""
    _name = 'event.programme.item'
    _description = 'Programme Item'
    _order = 'sequence, time_start, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    time_start = fields.Float('Start', required=True, help="In the event's time zone (East African Time).")
    time_end = fields.Float('End', help="In the event's time zone (East African Time).")
    name = fields.Char('Title', required=True)
    location = fields.Char('Location')
    note = fields.Char('Note')

    @api.constrains('time_start', 'time_end')
    def _check_times(self):
        for item in self:
            if not 0 <= item.time_start < 24 or (item.time_end and not 0 < item.time_end <= 24):
                raise ValidationError(_("Use times between 00:00 and 24:00."))
            if item.time_end and item.time_end <= item.time_start:
                raise ValidationError(_("%s ends before it starts.", item.name))


class EventScreenGreeting(models.Model):
    _name = 'event.screen.greeting'
    _description = 'Big Screen Greeting'
    _order = 'sequence, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    word = fields.Char('Greeting', required=True)
    language = fields.Char('Language', required=True)
    meaning = fields.Char('Meaning', help="In English, e.g. 'Welcome'.")
    active = fields.Boolean(default=True)


class EventScreenMilestone(models.Model):
    _name = 'event.screen.milestone'
    _description = 'Year Milestone'
    _order = 'sequence, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    month = fields.Char('Month', required=True, help="As shown, e.g. 'March'.")
    name = fields.Char('Title', required=True)
    description = fields.Char('One line')


class EventScreenSpotlight(models.Model):
    """A colleague celebrated on the big screen (long service). Shown only once the colleague agreed."""
    _name = 'event.screen.spotlight'
    _description = 'Colleague Spotlight'
    _order = 'sequence, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    registration_id = fields.Many2one('event.registration', 'Attendee', ondelete='set null',
                                      domain="[('event_id', '=', event_id)]")
    name = fields.Char('Name', help="Leave empty to use the attendee's name.")
    department = fields.Char('Department')
    image = fields.Image('Photo', max_width=1200, max_height=1200)
    quote = fields.Char('Quote')
    years_at_ilri = fields.Integer('Years at ILRI')
    colleague_approved = fields.Boolean('Approved by the colleague',
                                        help="Required before it can show: the colleague agreed to the text and photo.")
    active = fields.Boolean(default=True)
    display_name_shown = fields.Char('Shown Name', compute='_compute_display_name_shown')

    @api.depends('name', 'registration_id.name')
    def _compute_display_name_shown(self):
        for spot in self:
            spot.display_name_shown = (spot.name or spot.registration_id.name or '').strip()

    @api.constrains('quote')
    def _check_quote(self):
        for spot in self:
            if len(spot.quote or '') > QUOTE_MAX:
                raise ValidationError(_("The quote is at most %s characters.", QUOTE_MAX))

    @api.constrains('name', 'registration_id')
    def _check_name(self):
        for spot in self:
            if not spot.display_name_shown:
                raise ValidationError(_("Pick the attendee or type a name."))

    @api.onchange('registration_id')
    def _onchange_registration_id(self):
        if self.registration_id and not self.department:
            self.department = self.registration_id.department


class EventPoll(models.Model):
    _name = 'event.poll'
    _description = 'Live Poll'
    _order = 'sequence, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    question = fields.Char('Question', required=True)
    option_ids = fields.One2many('event.poll.option', 'poll_id', 'Options', copy=True)
    state = fields.Selection([('draft', 'Draft'), ('open', 'Open'), ('closed', 'Closed')], default='draft',
                             required=True, index=True)
    show_live = fields.Boolean('Show live results', default=True,
                               help="On: the big screen shows the answers while the poll is open. Off: 'Results soon'.")
    answer_ids = fields.One2many('event.poll.answer', 'poll_id', 'Answers')
    answer_count = fields.Integer('Answer Count', compute='_compute_answer_count')

    @api.depends('answer_ids')
    def _compute_answer_count(self):
        counts = dict(self.env['event.poll.answer']._read_group(
            [('poll_id', 'in', self.ids)], ['poll_id'], ['__count']))
        for poll in self:
            poll.answer_count = counts.get(poll, 0)

    @api.constrains('option_ids', 'state')
    def _check_options(self):
        for poll in self:
            if poll.state != 'draft' and not 2 <= len(poll.option_ids) <= 6:
                raise ValidationError(_("A poll has 2 to 6 options."))
            if len(poll.option_ids) > 6:
                raise ValidationError(_("A poll has 2 to 6 options."))

    def _check_manager(self):
        if not self.env.su and not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can open and close polls."))

    def action_open(self):
        """Open for answers. Attendees answer on their ticket page only, so opening also turns on
        'Attendees answer polls' for the event: an open poll nobody can see helps no one."""
        self._check_manager()
        self.sudo().write({'state': 'open'})
        self.event_id.sudo().filtered(lambda e: not e.ilri_share_polls).write({'ilri_share_polls': True})
        self.event_id._ilri_screen_touch()
        return True

    def action_close(self):
        self._check_manager()
        self.sudo().write({'state': 'closed'})
        self.event_id._ilri_screen_touch()
        return True

    def action_draft(self):
        self._check_manager()
        self.sudo().write({'state': 'draft'})
        self.event_id._ilri_screen_touch()
        return True

    def _ilri_results(self):
        """[{'id', 'letter', 'label', 'votes', 'pct'}] in the options' order, and the number of answers."""
        self.ensure_one()
        counts = dict(self.env['event.poll.answer'].sudo()._read_group(
            [('poll_id', '=', self.id)], ['option_id'], ['__count']))
        total = sum(counts.values())
        rows = []
        for index, option in enumerate(self.option_ids.sorted(lambda o: (o.sequence, o.id))):
            votes = counts.get(option, 0)
            rows.append({'id': option.id, 'letter': 'ABCDEF'[index] if index < 6 else '', 'label': option.name,
                         'votes': votes, 'pct': round(100 * votes / total) if total else 0})
        return rows, total


class EventPollOption(models.Model):
    _name = 'event.poll.option'
    _description = 'Poll Option'
    _order = 'sequence, id'

    poll_id = fields.Many2one('event.poll', 'Poll', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    name = fields.Char('Option', required=True)


class EventPollAnswer(models.Model):
    """One answer per attendee and poll (the database guarantees it)."""
    _name = 'event.poll.answer'
    _description = 'Poll Answer'

    poll_id = fields.Many2one('event.poll', 'Poll', required=True, index=True, ondelete='cascade')
    option_id = fields.Many2one('event.poll.option', 'Option', required=True, ondelete='cascade')
    registration_id = fields.Many2one('event.registration', 'Attendee', required=True, index=True,
                                      ondelete='cascade')

    _sql_constraints = [('one_answer', 'UNIQUE(poll_id, registration_id)', 'One answer per attendee and poll.')]


class EventRaffle(models.Model):
    _inherit = 'event.raffle'

    draw_at = fields.Datetime('Draw time', help="Shown as a countdown on the 'Up for grabs' screen.")


class EventRafflePrize(models.Model):
    _inherit = 'event.raffle.prize'

    image = fields.Image('Picture', max_width=1200, max_height=1200)
    description = fields.Char('Short description')


class EventVoteCategory(models.Model):
    _inherit = 'event.vote.category'

    hide_live_results = fields.Boolean(
        'Hidden until presented',
        help="The big screen shows only the number of votes and the turnout until the presenter reveals the results.")
