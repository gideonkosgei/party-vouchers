"""Big screen scenes and their rotation.

Rotation scenes (shown in turn, at the event's interval): idle (home screen), programme, photos, collage,
numbers, thanks, greetings, cultures, poll, milestones, prizes, spotlight. The screen state stores the scene
on screen ('idle' or 'scene:<key>') and ilri_screen_anchor, when it started; the scene shown at any moment
is computed from them (no write on every poll, so any number of displays can poll):

    scene = included[(index(stored) + elapsed // interval) % len(included)]

Interrupts (a raffle draw, a vote reveal, an announcement, the blank screen) replace the scene and keep it
in ilri_screen_resume; "Resume rotation" (or Next scene) returns to it.

Each scene's payload carries only approved content and never a result before the presenter reveals it.
"""
import random
from datetime import datetime, timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_datetime

from .screen_content import public_name

SCENES = [
    ('idle', 'Home screen'),
    ('programme', 'Programme'),
    ('photos', 'Photo slideshow'),
    ('collage', 'Photo collage'),
    ('numbers', 'The day in numbers'),
    ('thanks', 'Thank-you wall'),
    ('greetings', 'Greetings'),
    ('cultures', 'Cultures in the room'),
    ('poll', 'Live poll'),
    ('milestones', 'Our year together'),
    ('prizes', 'Up for grabs'),
    ('spotlight', 'Colleague spotlight'),
]
SCENE_KEYS = [key for key, _label in SCENES]
STATS = [
    ('checked_in', 'Checked in'),
    ('votes', 'Votes cast (all categories)'),
    ('votes_category', 'Votes cast in one category'),
    ('photos', 'Photos shared'),
    ('raffle_winners', 'Raffle winners'),
    ('cultures', 'Cultures shared'),
    ('poll_answers', 'Poll answers'),
]
INTERVALS = [('10', '10 s'), ('20', '20 s'), ('30', '30 s'), ('60', '60 s')]
ORDINALS = ['1st', '2nd', '3rd']


def split_words(text, italic_last=1):
    """('Cultural', 'parade'): the roman words and the italic accent (the last italic_last words)."""
    words = (text or '').split()
    if len(words) <= 1:
        return ' '.join(words), ''
    cut = max(1, len(words) - italic_last)
    return ' '.join(words[:cut]), ' '.join(words[cut:])


class EventEvent(models.Model):
    _inherit = 'event.event'

    ilri_programme_ids = fields.One2many('event.programme.item', 'event_id', 'Programme', copy=True)
    ilri_greeting_ids = fields.One2many('event.screen.greeting', 'event_id', 'Greetings', copy=True)
    ilri_milestone_ids = fields.One2many('event.screen.milestone', 'event_id', 'Milestones', copy=True)
    ilri_spotlight_ids = fields.One2many('event.screen.spotlight', 'event_id', 'Spotlights')
    ilri_poll_ids = fields.One2many('event.poll', 'event_id', 'Polls')
    ilri_screen_post_ids = fields.One2many('event.screen.post', 'event_id', 'Big Screen Posts')
    # what attendees can send from their ticket page (each separate)
    ilri_share_photos = fields.Boolean('Attendees share photos')
    ilri_share_messages = fields.Boolean('Attendees send thank-you notes')
    ilri_share_cultures = fields.Boolean('Attendees add their culture')
    ilri_share_polls = fields.Boolean('Attendees answer polls')
    ilri_share_require_checkin = fields.Boolean('Must be checked in to share', default=True)
    # the day in numbers: four stats
    ilri_stat_1 = fields.Selection(STATS, 'Number 1', default='checked_in')
    ilri_stat_2 = fields.Selection(STATS, 'Number 2', default='votes')
    ilri_stat_3 = fields.Selection(STATS, 'Number 3', default='photos')
    ilri_stat_4 = fields.Selection(STATS, 'Number 4', default='cultures')
    ilri_stat_category_id = fields.Many2one('event.vote.category', 'Category for "Votes cast in one category"',
                                            domain="[('event_id', '=', id)]")
    # rotation
    ilri_screen_auto = fields.Boolean('Rotate scenes', default=True, copy=False)
    ilri_screen_interval = fields.Selection(INTERVALS, 'Seconds per scene', default='20', required=True)
    ilri_screen_scenes = fields.Char('Scenes in rotation', default=','.join(SCENE_KEYS))
    ilri_screen_paused = fields.Boolean('Rotation paused', copy=False)
    ilri_screen_anchor = fields.Datetime('Scene shown since', copy=False)
    ilri_screen_resume = fields.Char('Scene after the interruption', copy=False)
    ilri_screen_poll_id = fields.Many2one('event.poll', 'Poll on screen', copy=False)
    ilri_screen_announce_title = fields.Char('Announcement title', copy=False)
    ilri_screen_announce_line = fields.Char('Announcement line', copy=False)
    ilri_screen_link = fields.Char('Big screen link', compute='_compute_ilri_screen_link')

    def _compute_ilri_screen_link(self):
        for event in self:
            event.ilri_screen_link = event.id and event.get_base_url() + event._ilri_screen_url()

    def action_ilri_screen_regenerate(self):
        """A new big screen link from the event form: the old one stops working."""
        self._ilri_check_manager()
        import secrets
        for event in self:
            event.sudo().ilri_screen_token = secrets.token_urlsafe(24)
        return True

    @api.model
    def _ilri_content_event(self):
        """The user's current event (see Show): the one the dashboard last showed them."""
        return self._ilri_current_event()

    @api.model
    def action_ilri_screen_content(self, model):
        """A Big screen content list for the dashboard's event (every event when there is none)."""
        event = self._ilri_content_event()
        names = {'event.screen.post': _("Approval queue"), 'event.programme.item': _("Programme"),
                 'event.screen.greeting': _("Greetings"), 'event.screen.milestone': _("Our year together"),
                 'event.screen.spotlight': _("Colleague spotlights"), 'event.poll': _("Polls"),
                 'event.raffle.prize': _("Raffle prizes"), 'event.vote.nominee': _("Nominees")}
        field = 'raffle_id.event_id' if model == 'event.raffle.prize' else 'event_id'
        context = {'default_event_id': event.id} if event and model not in ('event.raffle.prize',
                                                                             'event.vote.nominee') else {}
        if model == 'event.vote.nominee':
            context['search_default_group_category'] = 1
        if model == 'event.screen.post':
            context['search_default_pending'] = 1
        return {
            'type': 'ir.actions.act_window', 'name': names[model] + (' · %s' % event.name if event else ''),
            'res_model': model, 'view_mode': 'list,form', 'domain': [(field, '=', event.id)] if event else [],
            'context': context,
        }

    @api.model
    def action_ilri_screen_settings(self):
        event = self._ilri_content_event()
        action = {'type': 'ir.actions.act_window', 'name': _("Big screen settings"), 'res_model': 'event.event',
                  'views': [(False, 'list'), (self.env.ref('ilri_event_voucher.view_event_screen_settings_form').id,
                                              'form')]}
        if event:
            action.update(res_id=event.id, view_mode='form',
                          views=[(self.env.ref('ilri_event_voucher.view_event_screen_settings_form').id, 'form')])
        return action

    def _ilri_screen_touch(self):
        """Content changed (approval, poll...): bump the counter so presenters refresh their tiles."""
        for event in self.sudo():
            event.ilri_screen_seq += 1

    # ------------------------------------------------------------ rotation

    def _ilri_rotation(self):
        keys = [k.strip() for k in (self.ilri_screen_scenes or '').split(',')]
        seen = []
        for key in keys:
            if key in SCENE_KEYS and key not in seen:
                seen.append(key)
        return seen

    def _ilri_interval(self):
        return int(self.ilri_screen_interval or 20)

    def _ilri_screen_now(self, now=None):
        """The screen state as it is right now: the stored one, moved on by the rotation. Adds 'scene' (the
        rotation scene: 'idle', 'photos'...) and 'started' (when that scene came up)."""
        self.ensure_one()
        event = self.sudo()
        now = now or fields.Datetime.now()
        screen = event._ilri_screen_parse()
        screen['started'] = event.ilri_screen_anchor or now
        if screen['kind'] not in ('idle', 'scene'):
            return screen
        keys = event._ilri_rotation()
        if not event.ilri_screen_auto or event.ilri_screen_paused or not keys or not event.ilri_screen_anchor:
            return screen
        interval = event._ilri_interval()
        steps = int((now - event.ilri_screen_anchor).total_seconds() // interval)
        if steps <= 0:
            return screen
        current = screen['scene']
        if current in keys:
            if len(keys) == 1:
                return screen
            scene = keys[(keys.index(current) + steps) % len(keys)]
        else:   # shown by hand, not in the rotation: the rotation picks up at its first scene
            scene = keys[(steps - 1) % len(keys)]
        screen = self._ilri_screen_parse('idle' if scene == 'idle' else 'scene:' + scene)
        screen['started'] = event.ilri_screen_anchor + timedelta(seconds=steps * interval)
        return screen

    def _ilri_screen_settle(self):
        """Store the rotation's current scene (before the presenter moves it)."""
        self.ensure_one()
        screen = self._ilri_screen_now()
        if screen['kind'] in ('idle', 'scene'):
            stored = self._ilri_screen_parse()
            if stored.get('scene') != screen['scene']:
                self.sudo().write({'ilri_screen_state': self._ilri_screen_format(screen['kind'], scene=screen['scene']),
                                   'ilri_screen_anchor': screen['started']})
        return screen

    def _ilri_screen_show_scene(self, scene):
        """Put a rotation scene on screen now; the rotation goes on from it."""
        self.ensure_one()
        if scene not in SCENE_KEYS:
            raise UserError(_("Unknown scene."))
        self._ilri_screen_set('idle' if scene == 'idle' else 'scene', scene=scene)

    def _ilri_screen_step_scene(self, delta):
        """Next / previous scene of the rotation; after an interruption, back to the scene it replaced."""
        self.ensure_one()
        screen = self._ilri_screen_settle()
        if screen['kind'] not in ('idle', 'scene'):
            return self._ilri_screen_resume()
        keys = self._ilri_rotation() or SCENE_KEYS
        current = screen['scene']
        if current in keys:
            scene = keys[(keys.index(current) + delta) % len(keys)]
        else:
            scene = keys[0] if delta > 0 else keys[-1]
        return self._ilri_screen_show_scene(scene)

    def _ilri_screen_resume(self):
        """Back to the rotation after a draw, a reveal or an announcement, where it was."""
        self.ensure_one()
        event = self.sudo()
        resume = event._ilri_screen_parse(event.ilri_screen_resume or 'idle')
        if resume['kind'] not in ('idle', 'scene'):
            resume = event._ilri_screen_parse('idle')
        event.ilri_screen_paused = False
        self._ilri_screen_show_scene(resume['scene'])

    def _ilri_next_scene(self, screen=None):
        """The scene the rotation shows next (the presenter's dashed tile), or False."""
        self.ensure_one()
        screen = screen or self._ilri_screen_now()
        if screen['kind'] not in ('idle', 'scene'):
            resume = self._ilri_screen_parse(self.sudo().ilri_screen_resume or 'idle')
            return resume.get('scene') or 'idle'
        keys = self._ilri_rotation()
        if not self.ilri_screen_auto or self.ilri_screen_paused or len(keys) < 2:
            return False
        current = screen['scene']
        return keys[(keys.index(current) + 1) % len(keys)] if current in keys else keys[0]

    def _ilri_screen_rotation_set(self, values):
        self.ensure_one()
        self._ilri_screen_settle()
        vals = {}
        if 'auto' in values:
            vals['ilri_screen_auto'] = bool(values['auto'])
        if 'interval' in values:
            if str(values['interval']) not in dict(INTERVALS):
                raise UserError(_("Pick 10, 20, 30 or 60 seconds."))
            vals['ilri_screen_interval'] = str(values['interval'])
        if 'scenes' in values:
            scenes = [s for s in (values['scenes'] or []) if s in SCENE_KEYS]
            vals['ilri_screen_scenes'] = ','.join(dict.fromkeys(scenes))
        vals['ilri_screen_anchor'] = fields.Datetime.now()
        vals['ilri_screen_seq'] = self.sudo().ilri_screen_seq + 1
        self.sudo().write(vals)

    def _ilri_screen_pause(self, paused):
        self.ensure_one()
        self._ilri_screen_settle()
        self.sudo().write({'ilri_screen_paused': bool(paused), 'ilri_screen_anchor': fields.Datetime.now(),
                           'ilri_screen_seq': self.sudo().ilri_screen_seq + 1})

    # ------------------------------------------------------------ helpers

    def _ilri_local_now(self, now=None):
        tz = pytz.timezone(self._ilri_tz())
        return pytz.utc.localize(now or fields.Datetime.now()).astimezone(tz)

    def _ilri_hhmm(self, value):
        return format_datetime(self.env, value, tz=self._ilri_tz(), dt_format='HH:mm') if value else ''

    @staticmethod
    def _ilri_clock(hours):
        hours = hours or 0.0
        minutes = int(round(hours * 60))
        return '%02d:%02d' % (minutes // 60 % 24 if minutes < 1440 else 24, minutes % 60)

    def _ilri_photo_of(self, registration, allow_profile=True, profile_only=False):
        """A person's picture: their approved photo post marked as profile (else, unless profile_only, their
        latest approved photo), else their contact picture, else False."""
        domain = [('event_id', '=', self.id), ('registration_id', '=', registration.id), ('kind', '=', 'photo'),
                  ('state', '=', 'approved')]
        if profile_only:
            domain.append(('is_profile', '=', True))
        post = self.env['event.screen.post'].sudo().search(domain, order='is_profile desc, create_date desc, id desc',
                                                           limit=1)
        if post:
            return 'post/%s' % post.id
        image = allow_profile and registration.partner_id.image_512
        if image:
            return 'data:image/png;base64,%s' % (image.decode() if isinstance(image, bytes) else image)
        return False

    def _ilri_approved(self, kind, limit=None):
        return self.env['event.screen.post'].sudo().search(
            [('event_id', '=', self.id), ('kind', '=', kind), ('state', '=', 'approved')],
            order='create_date desc, id desc', limit=limit)

    # ------------------------------------------------------------ scenes

    def _ilri_scene_data(self, scene, now):
        builder = getattr(self, '_ilri_scene_%s' % scene, None)
        return builder(now) if builder else {}

    def _ilri_scene_programme(self, now):
        local = self._ilri_local_now(now)
        hours = local.hour + local.minute / 60 + local.second / 3600
        if self.date_begin:
            first_day = self._ilri_local_now(self.date_begin).date()
            if local.date() < first_day:
                hours = -1          # before the event's day: everything is still to come
            elif local.date() > first_day:
                hours = 25          # the day after: everything is over
        items = self.ilri_programme_ids.sorted(lambda i: (i.time_start, i.sequence, i.id))
        current = items.filtered(lambda i: i.time_start <= hours < (i.time_end or i.time_start + 0.25))[-1:]
        later = items.filtered(lambda i: i.time_start > hours and i != current)
        data = {'now': False, 'next': []}
        if current:
            title, accent = split_words(current.name)
            end = current.time_end or current.time_start + 0.25
            data['now'] = {
                'title': title, 'accent': accent, 'location': current.location or '', 'note': current.note or '',
                'start': self._ilri_clock(current.time_start), 'end': self._ilri_clock(current.time_end)
                if current.time_end else '',
                'pct': max(0, min(100, round(100 * (hours - current.time_start) / (end - current.time_start)))),
            }
        data['next'] = [{'time': self._ilri_clock(i.time_start), 'title': i.name, 'note': i.note or '',
                         'location': i.location or ''} for i in later[:4]]
        return data

    def _photo_rows(self, posts):
        return [{'id': p.id, 'img': 'post/%s' % p.id, 'caption': p.text or '', 'by': p.author or '',
                 'time': self._ilri_hhmm(p.create_date)} for p in posts]

    def _ilri_scene_photos(self, now):
        posts = self._ilri_approved('photo', limit=200)
        return {'photos': self._photo_rows(posts), 'total': len(posts), 'venue': self._ilri_venue_short()}

    def _ilri_scene_collage(self, now):
        posts = self._ilri_approved('photo', limit=60)
        total = self.env['event.screen.post'].sudo().search_count(
            [('event_id', '=', self.id), ('kind', '=', 'photo'), ('state', '=', 'approved')])
        return {'photos': self._photo_rows(posts), 'total': total, 'motto': self._ilri_motto_lines()}

    def _ilri_motto_lines(self):
        home = self._ilri_home_values()
        return home['theme_lines'] if self.ilri_theme else [_('One ILRI,'), _('Many Cultures!')]

    def _ilri_stat_value(self, stat):
        Post = self.env['event.screen.post'].sudo()
        if stat == 'checked_in':
            return self.env['event.registration'].sudo().search_count(
                [('event_id', '=', self.id), ('state', '=', 'done')])
        if stat == 'votes':
            return self.env['event.vote'].sudo().search_count([('category_id.event_id', '=', self.id)])
        if stat == 'votes_category':
            category = self.ilri_stat_category_id
            return self.env['event.vote'].sudo().search_count([('category_id', '=', category.id)]) if category else 0
        if stat == 'photos':
            return Post.search_count([('event_id', '=', self.id), ('kind', '=', 'photo'), ('state', '=', 'approved')])
        if stat == 'raffle_winners':
            return self.env['event.raffle.draw'].sudo().search_count(
                [('event_id', '=', self.id), ('state', '=', 'winner')])
        if stat == 'cultures':
            return len(set(Post.search([('event_id', '=', self.id), ('kind', '=', 'culture'),
                                        ('state', '=', 'approved')]).mapped('culture_key')))
        if stat == 'poll_answers':
            return self.env['event.poll.answer'].sudo().search_count([('poll_id.event_id', '=', self.id)])
        return 0

    def _ilri_scene_numbers(self, now):
        words = {
            'checked_in': (_("colleagues"), _("checked in and celebrating")),
            'votes': (_("votes"), _("cast for our colleagues")),
            'votes_category': (_("votes"), _("for %s", self.ilri_stat_category_id.name or _("one category"))),
            'photos': (_("moments"), _("shared from our phones")),
            'raffle_winners': (_("winners"), _("lucky draws so far")),
            'cultures': (_("cultures"), _("shared in the room")),
            'poll_answers': (_("answers"), _("to our quick questions")),
        }
        stats = []
        for index, stat in enumerate((self.ilri_stat_1, self.ilri_stat_2, self.ilri_stat_3, self.ilri_stat_4)):
            if stat in words:
                stats.append({'key': stat, 'value': self._ilri_stat_value(stat), 'word': words[stat][0],
                              'line': words[stat][1], 'accent': index == 0})
        return {'stats': stats}

    def _ilri_scene_thanks(self, now):
        posts = self._ilri_approved('message', limit=30)
        return {'messages': [{'id': p.id, 'text': p.text or '', 'by': p.author or ''} for p in posts]}

    def _ilri_scene_greetings(self, now):
        return {'greetings': [{'id': g.id, 'word': g.word, 'language': g.language, 'meaning': g.meaning or ''}
                              for g in self.ilri_greeting_ids]}

    def _ilri_scene_cultures(self, now):
        posts = self._ilri_approved('culture')
        groups = {}
        for post in posts.sorted('id'):
            group = groups.setdefault(post.culture_key, {'name': post.text, 'count': 0})
            group['count'] += 1
        counts = [g['count'] for g in groups.values()]
        low, high = (min(counts), max(counts)) if counts else (0, 0)
        words = []
        for key, group in groups.items():
            size = 3 if high == low else 1 + round(4 * (group['count'] - low) / (high - low))
            words.append({'name': group['name'], 'count': group['count'], 'size': size})
        # a stable shuffle: the cloud mixes big and small names, and does not jump on every poll
        random.Random(self.id).shuffle(words)
        people = len(posts.registration_id) + len(posts.filtered(lambda p: not p.registration_id))
        return {'cultures': words, 'people': people}

    def _ilri_screen_poll(self):
        poll = self.ilri_screen_poll_id
        if poll and poll.event_id == self and poll.state != 'draft':
            return poll
        polls = self.ilri_poll_ids.filtered(lambda p: p.state == 'open')
        return polls[-1:] or self.ilri_poll_ids.filtered(lambda p: p.state == 'closed')[-1:]

    def _ilri_scene_poll(self, now):
        poll = self._ilri_screen_poll()
        if not poll:
            return {'poll': False}
        rows, total = poll._ilri_results()
        live = poll.state == 'closed' or poll.show_live
        title, accent = split_words(poll.question, 2)
        return {'poll': {
            'id': poll.id, 'title': title, 'accent': accent, 'state': poll.state, 'total': total, 'live': live,
            'options': [dict(row, votes=row['votes'] if live else False, pct=row['pct'] if live else False)
                        for row in rows],
        }}

    def _ilri_scene_milestones(self, now):
        return {'milestones': [{'id': m.id, 'month': m.month, 'title': m.name, 'line': m.description or ''}
                               for m in self.ilri_milestone_ids[:5]]}

    def _ilri_scene_prizes(self, now):
        raffles = self.ilri_raffle_ids.filtered(lambda r: r.state in ('ready', 'live'))
        prizes = []
        for raffle in raffles:
            won = raffle.draw_ids.filtered(lambda d: d.state == 'winner').prize_id
            for index, prize in enumerate(raffle.prize_ids.sorted(lambda p: (p.sequence, p.id))):
                if prize in won:
                    continue
                prizes.append({'id': prize.id, 'name': prize.name, 'description': prize.description or '',
                               'img': 'prize/%s' % prize.id if prize.image else False,
                               'label': _("%s prize", ORDINALS[index] if index < 3 else '%sth' % (index + 1)),
                               'raffle': raffle.name})
        upcoming = raffles.filtered(lambda r: r.draw_at and r.draw_at > now).sorted('draw_at')[:1]
        return {'prizes': prizes, 'countdown': int((upcoming.draw_at - now).total_seconds()) if upcoming else False,
                'raffle': upcoming.name or ''}

    def _ilri_scene_spotlight(self, now):
        spots = self.ilri_spotlight_ids.filtered(lambda s: s.colleague_approved)
        rows = []
        for spot in spots:
            first, last = split_words(spot.display_name_shown)
            rows.append({'id': spot.id, 'first': first, 'last': last, 'department': spot.department or '',
                         'quote': spot.quote or '', 'years': spot.years_at_ilri or 0,
                         'img': 'spot/%s' % spot.id if spot.image else False})
        return {'spotlights': rows}

    # ------------------------------------------------------------ the presenter's tiles

    def _ilri_scene_status(self, key, now):
        """The tile's line: what the scene has to show."""
        Post = self.env['event.screen.post'].sudo()

        def approved(kind):
            return Post.search_count([('event_id', '=', self.id), ('kind', '=', kind), ('state', '=', 'approved')])

        if key == 'idle':
            return _("Theme, date, time, venue")
        if key == 'programme':
            data = self._ilri_scene_programme(now)
            if data['now']:
                return _("Now: %s %s", data['now']['title'], data['now']['accent']).strip()
            return _("Next: %s", data['next'][0]['title']) if data['next'] else _("No programme")
        if key in ('photos', 'collage'):
            n = approved('photo')
            return _("1 photo") if n == 1 else _("%s photos", n)
        if key == 'thanks':
            n = approved('message')
            return _("1 note") if n == 1 else _("%s notes", n)
        if key == 'cultures':
            return _("%s approved", approved('culture'))
        if key == 'greetings':
            return _("%s languages", len(self.ilri_greeting_ids))
        if key == 'poll':
            poll = self._ilri_screen_poll()
            if not poll:
                return _("No poll open")
            return _("%(state)s · %(n)s answers", state=dict(poll._fields['state']._description_selection(self.env))[
                poll.state], n=poll.answer_count)
        if key == 'milestones':
            return _("%s milestones", len(self.ilri_milestone_ids[:5]))
        if key == 'prizes':
            data = self._ilri_scene_prizes(now)
            if data['raffle']:
                return _("To: %s", data['raffle'])
            return _("%s prizes", len(data['prizes']))
        if key == 'spotlight':
            return _("%s colleagues", len(self.ilri_spotlight_ids.filtered('colleague_approved')))
        if key == 'numbers':
            return _("4 numbers")
        return ''

    def _ilri_scene_tiles(self, screen, now):
        labels = dict(SCENES)
        rotation = self._ilri_rotation()
        following = self._ilri_next_scene(screen)
        on = screen.get('scene') if screen['kind'] in ('idle', 'scene') else False
        tiles = []
        for key in SCENE_KEYS:
            status = self._ilri_scene_status(key, now)
            if key == on:
                status = _("On screen")
            elif key == following:
                status = _("Next · %s", status)
            tiles.append({'key': key, 'name': _(labels[key]), 'status': status,  # noqa: listed in SCENES
                          'current': key == on, 'next': key == following, 'included': key in rotation})
        return tiles

    def _ilri_approval_queue(self):
        posts = self.env['event.screen.post'].sudo().search(
            [('event_id', '=', self.id), ('state', '=', 'pending')], order='create_date asc, id asc', limit=40)
        count = self.env['event.screen.post'].sudo().search_count(
            [('event_id', '=', self.id), ('state', '=', 'pending')])
        kinds = dict(self.env['event.screen.post']._fields['kind']._description_selection(self.env))
        return {'count': count, 'items': [{
            'id': p.id, 'kind': p.kind, 'kind_label': kinds[p.kind], 'text': p.text or '', 'author': p.author or '',
            'thumb': '/web/image/event.screen.post/%s/image_256' % p.id if p.kind == 'photo' else False,
            'time': self._ilri_hhmm(p.create_date)} for p in posts]}

    @api.model
    def _ilri_scene_label(self, key):
        return _(dict(SCENES).get(key, key))  # noqa: listed in SCENES
