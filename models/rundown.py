"""The rundown (run of show): the evening as an ordered list of segments, each with its steps.

The presenter drives it with one button: Next does exactly one thing, named on the button ("Next: Meet the
nominees"), and says what else it does ("this closes voting"). Where a segment is comes from what the big
screen shows (the same server state the display renders), so the presenter and the display never disagree:

    scene_loop      one step: the loop's scenes rotate on the big screen
    title_card      one step: the segment's title and line, full screen (also announcement, custom)
    vote_category   Voting begins (opens voting) · Close voting · Meet the nominees · Nominee spotlight ·
                    3rd · 2nd · Reveal winner · Full results (the reveal steps that apply)
    raffle          per prize: title card · draw (draws the winner now) · winner
    long_service    the long service steps (title, tiers, honorees, together, top honoree, closing)
    winners         the full results of every presented category

Next during an animation, the nominee spotlight or the long service spotlights first finishes or moves within
the step, as before. Steps never run a side effect when reached with Back or Restart.
"""
import json
import time

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .screen_scenes import INTERVALS, SCENE_KEYS

SEGMENT_TYPES = [
    ('scene_loop', 'Scene loop'),
    ('title_card', 'Title card'),
    ('vote_category', 'Voting'),
    ('raffle', 'Raffle'),
    ('long_service', 'Long service awards'),
    ('winners', 'Winners'),
    ('announcement', 'Announcement'),
    ('custom', 'Custom'),
]
CARD_TYPES = ('title_card', 'announcement', 'custom')
SEGMENT_STATES = [('pending', 'Pending'), ('live', 'Live'), ('done', 'Done'), ('skipped', 'Skipped')]
DEFAULT_LOOP = ['idle', 'programme', 'photos', 'thanks', 'greetings', 'numbers']
PHOTO_LOOP = ['photos', 'collage', 'thanks']
UNDO_SECONDS = 10


class EventRundownSegment(models.Model):
    _name = 'event.rundown.segment'
    _description = 'Rundown Segment'
    _order = 'sequence, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=10)
    planned_time = fields.Float('Planned time', help="In the event's time zone (East African Time), e.g. 19.5 = 19:30.")
    title = fields.Char('Title', required=True)
    line = fields.Char('Line on screen', help="Title cards and announcements: the line under the title.")
    type = fields.Selection(SEGMENT_TYPES, 'Type', required=True, default='scene_loop')
    category_id = fields.Many2one('event.vote.category', 'Vote category', ondelete='cascade',
                                  domain="[('event_id', '=', event_id)]")
    raffle_id = fields.Many2one('event.raffle', 'Raffle', ondelete='cascade', domain="[('event_id', '=', event_id)]")
    ref = fields.Reference([('event.vote.category', 'Vote category'), ('event.raffle', 'Raffle'),
                            ('event.event', 'Long service awards')], 'Item', compute='_compute_ref')
    scenes = fields.Char('Scenes', default=lambda self: ','.join(DEFAULT_LOOP),
                         help="Scene loops: the scenes that rotate, in order.")
    interval = fields.Selection(INTERVALS, 'Seconds per scene', default='20')
    presenter_user_id = fields.Many2one('res.users', 'Presenter', help="Who presents this segment (optional).")
    mc_notes = fields.Text('Notes for the MC')
    state = fields.Selection(SEGMENT_STATES, 'Status', default='pending', required=True, copy=False)
    step_index = fields.Integer('Last step', default=-1, copy=False,
                                help="The step last put on the big screen (-1: not started).")

    @api.depends('type', 'category_id', 'raffle_id', 'event_id')
    def _compute_ref(self):
        for segment in self:
            segment.ref = (segment.category_id if segment.type == 'vote_category' and segment.category_id else
                           segment.raffle_id if segment.type == 'raffle' and segment.raffle_id else
                           segment.event_id if segment.type == 'long_service' else False)

    @api.constrains('type', 'category_id', 'raffle_id')
    def _check_ref(self):
        for segment in self:
            if segment.type == 'vote_category' and not segment.category_id:
                raise UserError(_("Pick the vote category of %s.", segment.title))
            if segment.type == 'raffle' and not segment.raffle_id:
                raise UserError(_("Pick the raffle of %s.", segment.title))

    def _check_manager(self):
        if not self.env.su and not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can change the rundown."))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_manager()
        return super().create(vals_list)

    def write(self, vals):
        if set(vals) - {'state', 'step_index'}:
            self._check_manager()
        return super().write(vals)

    def unlink(self):
        self._check_manager()
        return super().unlink()

    # ------------------------------------------------------------ steps

    def _ilri_scene_keys(self):
        return [s for s in (self.scenes or '').split(',') if s in SCENE_KEYS] or list(DEFAULT_LOOP)

    def _ilri_steps(self):
        """[{key, label, effect, confirm, verb}]: effect, the side effect pressing Next on it has ('' none);
        confirm, it needs a second tap; verb, the second tap's word ("Tap again to draw")."""
        self.ensure_one()
        event = self.event_id.sudo()
        kind = self.type
        if kind == 'scene_loop':
            scenes = ', '.join([event._ilri_scene_label(s) for s in self._ilri_scene_keys()])
            return [{'key': 'loop', 'label': scenes}]
        if kind in CARD_TYPES:
            return [{'key': 'card', 'label': self.title}]
        if kind == 'vote_category':
            category = self.category_id.sudo()
            phase = category._ilri_phase()
            steps = [{'key': 'live', 'label': _("Voting begins") if phase == 'draft' else _("Live results"),
                      'effect': _("This opens voting") if phase == 'draft' else (
                          _("Voting stays open") if phase == 'open' else ''),
                      'confirm': phase == 'draft', 'verb': _("open voting")},
                     {'key': 'title', 'label': _("Close voting") if phase in ('draft', 'open') else _("Title card"),
                      'effect': _("This closes voting") if phase in ('draft', 'open') else '',
                      'confirm': phase in ('draft', 'open'), 'verb': _("close voting")}]
            if phase in ('closed', 'presented'):
                reveal = [(key, label) for key, label in event._ilri_vote_steps(category) if key != 'title']
            else:
                from .presenter import VOTE_STEPS
                finalists = category.nominee_mode == 'selected' or category.finalist_count
                reveal = []
                for key, label in VOTE_STEPS:
                    if key != 'title' and (finalists or key not in ('finalists', 'spotlight')):
                        reveal.append((key, _(label)))  # noqa: listed in VOTE_STEPS
            for key, label in reveal:
                steps.append({'key': key, 'label': label,
                              'effect': _("Reveals the winner · it can't be taken back") if key == 'winner' else '',
                              'confirm': key == 'winner', 'verb': _("reveal the winner")})
            return steps
        if kind == 'raffle':
            raffle = self.raffle_id.sudo()
            won = {d.prize_id.id: d for d in raffle.draw_ids.filtered(lambda d: d.state == 'winner')}
            steps = []
            for prize in raffle.prize_ids.sorted(lambda p: (p.sequence, p.id)):
                drawn = prize.id in won
                steps += [
                    {'key': 'title:%s' % prize.id, 'label': _("Prize: %s", prize.name)},
                    {'key': 'draw:%s' % prize.id, 'label': _("Draw · %s", prize.name),
                     'effect': '' if drawn else _("Draws the winner now"), 'confirm': not drawn, 'verb': _("draw")},
                    {'key': 'winner:%s' % prize.id, 'label': _("Winner · %s", prize.name)},
                ]
            return steps
        if kind == 'long_service':
            return [{'key': '%s:%s' % (step, ref), 'label': label} for step, ref, label in event._ilri_service_steps()]
        if kind == 'winners':
            return [{'key': 'results:%s' % c.id, 'label': _("Results · %s", c.name)}
                    for c in self._ilri_winner_categories()]
        return []

    def _ilri_winner_categories(self):
        return self.event_id.sudo().ilri_vote_category_ids.filtered(lambda c: c._ilri_phase() == 'presented')

    def _ilri_summary(self, steps=None):
        """The rundown row's one line: "Step 1 of 9 · Voting begins", "3 prizes", "5 tiers · 31 honourees"."""
        self.ensure_one()
        steps = self._ilri_steps() if steps is None else steps
        if self.state == 'live' and steps:
            index = max(self.event_id._ilri_segment_position(self), self.step_index, 0)
            index = min(index, len(steps) - 1)
            return _("Step %(n)s of %(count)s · %(label)s", n=index + 1, count=len(steps), label=steps[index]['label'])
        if self.type == 'scene_loop':
            return _("%(count)s scenes · %(seconds)s s each", count=len(self._ilri_scene_keys()), seconds=self.interval)
        if self.type == 'raffle':
            count = len(self.raffle_id.prize_ids)
            return _("1 prize") if count == 1 else _("%s prizes", count)
        if self.type == 'vote_category':
            category = self.category_id.sudo()
            phase = dict(category._fields['state']._description_selection(self.env)).get(category._ilri_phase(), '')
            return _("%(phase)s · %(count)s nominees", phase=phase, count=len(category._ilri_nominees()))
        if self.type == 'long_service':
            event = self.event_id.sudo()
            tiers = len([t for t in event.ilri_service_tier_ids if t._ilri_shown()])
            return _("%(tiers)s tiers · %(people)s honourees", tiers=tiers, people=len(event._ilri_service_honorees()))
        if self.type == 'winners':
            return _("%s categories", len(steps))
        return self.line or dict(SEGMENT_TYPES).get(self.type, '')


class EventEventRundown(models.Model):
    _inherit = 'event.event'

    ilri_rundown_ids = fields.One2many('event.rundown.segment', 'event_id', 'Rundown')
    ilri_live_segment_id = fields.Many2one('event.rundown.segment', 'Live segment', copy=False, ondelete='set null')
    ilri_screen_frozen = fields.Boolean('Frozen', copy=False,
                                        help="The presenter froze the big screen: Next waits until it is unfrozen.")
    ilri_freeze_paused = fields.Boolean(copy=False)
    ilri_screen_back = fields.Char('Before the interruption', copy=False,
                                   help="The screen state before Blank, Announce or the photo loop.")
    ilri_undo = fields.Char('Undo', copy=False, help="The state before the last step, for 10 seconds (JSON).")
    ilri_rundown_made = fields.Boolean(copy=False, help="The default rundown was made (once).")

    # ------------------------------------------------------------ default rundown

    def _ilri_rundown_ensure(self):
        """The default rundown, made once: the programme's items, the vote categories, the raffles and the long
        service awards in time order, with a Welcome loop between them."""
        self.ensure_one()
        event = self.sudo()
        if event.ilri_rundown_made:
            return
        event.ilri_rundown_made = True
        if not event.ilri_rundown_ids:
            event._ilri_rundown_generate()

    def _ilri_rundown_generate(self):
        self.ensure_one()
        event = self.sudo()
        local = lambda value: (lambda d: d.hour + d.minute / 60.0)(event._ilri_local_now(value)) if value else False  # noqa: E731
        items = event.ilri_programme_ids.sorted(lambda p: (p.sequence, p.time_start, p.id))
        used = set()

        def match(*words):
            for item in items:
                name = (item.name or '').lower()
                if item.id not in used and any(w and w.lower() in name for w in words):
                    used.add(item.id)
                    return item.time_start
            return False

        segments = []
        for category in event.ilri_vote_category_ids:
            segments.append({'type': 'vote_category', 'title': category.name, 'category_id': category.id,
                             'planned_time': match(category.name) or local(category.opens_at)})
        for raffle in event.ilri_raffle_ids:
            segments.append({'type': 'raffle', 'title': raffle.name, 'raffle_id': raffle.id,
                             'planned_time': match(raffle.name, 'raffle') or local(raffle.draw_at)})
        if len(event._ilri_service_steps()) > 1:
            segments.append({'type': 'long_service', 'title': _("Long service awards"),
                             'planned_time': match('long service')})
        for item in items:
            if item.id not in used:
                segments.append({'type': 'title_card', 'title': item.name, 'planned_time': item.time_start,
                                 'line': ' · '.join(filter(None, [item.location, item.note]))})
        timed = sorted((s for s in segments if s['planned_time'] is not False), key=lambda s: s['planned_time'])
        segments = timed + [s for s in segments if s['planned_time'] is False]
        if event.ilri_vote_category_ids:
            segments.append({'type': 'winners', 'title': _("Tonight's winners"), 'planned_time': False})
        rows = [{'type': 'scene_loop', 'title': _("Welcome loop"), 'planned_time': False}]
        for segment in segments:
            rows += [segment, {'type': 'scene_loop', 'title': _("Welcome loop"), 'planned_time': False}]
        self.env['event.rundown.segment'].sudo().create([
            dict(row, event_id=event.id, sequence=(i + 1) * 10, planned_time=row['planned_time'] or 0.0)
            for i, row in enumerate(rows)])

    def action_ilri_rundown(self):
        """Show › Rundown: the event's segments (the default rundown is made the first time)."""
        self.ensure_one()
        self.env['event.rundown.segment']._check_manager()
        self._ilri_rundown_ensure()
        return {
            'type': 'ir.actions.act_window', 'name': _("Rundown · %s", self.name), 'res_model': 'event.rundown.segment',
            'view_mode': 'list,form', 'views': [(False, 'list'), (False, 'form')],
            'domain': [('event_id', '=', self.id)], 'context': {'default_event_id': self.id},
        }

    def action_ilri_presenter_log(self):
        self.ensure_one()
        self.env['event.rundown.segment']._check_manager()
        return {
            'type': 'ir.actions.act_window', 'name': _("Presenter log · %s", self.name), 'res_model': 'ilri.presenter.log',
            'view_mode': 'list', 'views': [(False, 'list')], 'domain': [('event_id', '=', self.id)],
        }

    # ------------------------------------------------------------ where the live segment is

    def _ilri_segment_position(self, segment, screen=None):
        """The index of the step the big screen shows, or -1 when it shows something else (an announcement, the
        blank screen) or the segment did not start."""
        event = self.sudo()
        screen = screen or event._ilri_screen_now()
        keys = [s['key'] for s in segment._ilri_steps()]
        kind = segment.type
        if event.ilri_live_segment_id != segment:
            return -1
        if kind == 'scene_loop':
            return 0 if screen['kind'] in ('idle', 'scene') and segment.step_index >= 0 else -1
        if kind in CARD_TYPES:
            return 0 if screen['kind'] == 'announce' and segment.step_index >= 0 and \
                event.ilri_screen_announce_title == segment.title else -1
        if kind == 'vote_category':
            if screen['kind'] == 'vote' and screen['id'] == segment.category_id.id and screen['step'] in keys:
                return keys.index(screen['step'])
            return -1
        if kind == 'raffle':
            if screen['kind'] != 'raffle' or screen['id'] != segment.raffle_id.id:
                return -1
            draw = self.env['event.raffle.draw'].sudo().browse(screen['draw'] or []).exists()
            if screen['step'] == 'title':
                prize = segment.raffle_id.sudo()._ilri_next_prize() if not draw else draw.prize_id
                key = 'title:%s' % prize.id if prize else None
            else:
                key = '%s:%s' % (screen['step'], draw.prize_id.id) if draw else None
            return keys.index(key) if key in keys else -1
        if kind == 'long_service':
            if screen['kind'] != 'service':
                return -1
            current = event._ilri_service_now(screen)
            key = '%s:%s' % (current['step'], current['id'])
            return keys.index(key) if key in keys else -1
        if kind == 'winners':
            key = 'results:%s' % screen['id'] if screen['kind'] == 'vote' and screen['step'] == 'results' else None
            return keys.index(key) if key in keys else -1
        return -1

    def _ilri_segment_substep(self, segment, position, screen=None):
        """A move within the current step (Next does it before moving on): (label, kind) or None."""
        if position < 0:
            return None
        event = self.sudo()
        screen = screen or event._ilri_screen_now()
        if segment.type == 'vote_category' and screen['kind'] == 'vote' and screen['step'] in ('finalists', 'spotlight'):
            category = segment.category_id.sudo()
            timing = event._ilri_vote_timing(category, screen['step'], screen['draw'])
            if screen['step'] == 'finalists' and not timing['settled']:
                return _("Skip to all nominees"), 'settle'
            if screen['step'] == 'spotlight' and timing['index'] + 1 < timing['count']:
                nominee = category._ilri_finalists()[timing['index'] + 1]
                return _("Next nominee · %s", nominee.name), 'spot'
        if segment.type == 'long_service' and screen['kind'] == 'service':
            from .presenter import service_duration
            current = event._ilri_service_now(screen)
            if not current['draw'] and current['elapsed'] < service_duration(
                    current['step'], event._ilri_screen_service_data(current['step'], current['id'])):
                return _("Finish the animation"), 'settle'
        return None

    def _ilri_next_segment(self, after=None):
        """The segment after this one that is still to come."""
        event = self.sudo()
        segments = event.ilri_rundown_ids.sorted(lambda s: (s.sequence, s.id))
        if after:
            index = list(segments).index(after) if after in segments else -1
            segments = segments[index + 1:]
        return segments.filtered(lambda s: s.state == 'pending')[:1]

    def _ilri_next_move(self):
        """What pressing Next does now: {action, label, effect, confirm, verb, segment, step} or None."""
        event = self.sudo()
        if event.ilri_screen_frozen:
            return {'action': 'frozen', 'label': _("Frozen"), 'effect': _("Unfreeze to go on"), 'confirm': False,
                    'disabled': True}
        segment = event.ilri_live_segment_id
        screen = event._ilri_screen_now()
        if segment:
            steps = segment._ilri_steps()
            position = self._ilri_segment_position(segment, screen)
            if position < 0 and segment.step_index >= 0 and steps:
                index = min(segment.step_index, len(steps) - 1)
                return {'action': 'resume', 'label': _("Back to %s", steps[index]['label']),
                        'effect': _("Ends the interruption"), 'confirm': False, 'segment': segment.id, 'step': index}
            sub = self._ilri_segment_substep(segment, position, screen)
            if sub:
                return {'action': 'sub', 'label': sub[0], 'effect': '', 'confirm': False, 'segment': segment.id,
                        'step': position}
            if position + 1 < len(steps):
                step = steps[position + 1]
                return dict(action='step', label=step['label'], effect=step.get('effect') or '',
                            confirm=bool(step.get('confirm')), verb=step.get('verb') or '', segment=segment.id,
                            step=position + 1)
        following = self._ilri_next_segment(segment) if segment else self._ilri_next_segment()
        if not following:
            if segment:
                return {'action': 'end', 'label': _("End of the rundown · Home screen"),
                        'effect': _("Ends this segment"), 'confirm': False, 'segment': segment.id}
            return None
        first = (following._ilri_steps() or [{}])[0]
        effects = [_("Ends this segment")] if segment else []
        if first.get('effect'):
            effects.append(first['effect'])
        single = following.type == 'scene_loop' or following.type in CARD_TYPES
        return {'action': 'segment', 'label': following.title + (
                    ' · %s' % first['label'] if not single and first.get('label') and first['label'] != following.title
                    else ''),
                'detail': first.get('label') if following.type == 'scene_loop' else (following.line or ''),
                'effect': ' · '.join(effects), 'confirm': bool(first.get('confirm')), 'verb': first.get('verb') or '',
                'segment': following.id, 'step': 0}

    # ------------------------------------------------------------ putting a step on screen

    def _ilri_segment_apply(self, segment, index, replay=False):
        """Put step index of the segment on the big screen. replay (Back, Restart, Back to...): never a side
        effect: no voting opened or closed, no draw."""
        event = self.sudo()
        steps = segment._ilri_steps()
        if not 0 <= index < len(steps):
            raise UserError(_("%s has no such step.", segment.title))
        key = steps[index]['key']
        kind = segment.type
        if kind == 'scene_loop':
            scenes = segment._ilri_scene_keys()
            event._ilri_screen_rotation_set({'auto': True, 'interval': segment.interval or '20', 'scenes': scenes})
            event.ilri_screen_paused = False
            event._ilri_screen_show_scene(scenes[0])
        elif kind in CARD_TYPES:
            event.write({'ilri_screen_announce_title': (segment.title or '')[:80],
                         'ilri_screen_announce_line': (segment.line or '')[:160]})
            event._ilri_screen_set('announce')
        elif kind == 'vote_category':
            category = segment.category_id
            phase = category.sudo()._ilri_phase()
            if key == 'live':
                if phase == 'draft' and not replay:
                    category.action_open()
                event._ilri_screen_set('vote', category.id, 'live')
            elif key == 'title':
                if phase == 'open' and not replay:
                    category.action_close()
                elif phase == 'draft' and not replay:
                    raise UserError(_("Open voting first."))
                event._ilri_screen_set('vote', category.id, 'title')
            else:
                if category.sudo()._ilri_phase() not in ('closed', 'presented'):
                    raise UserError(_("Close voting before presenting the winner."))
                if key in ('winner', 'results'):
                    category.sudo()._ilri_mark_presented()
                draw = 0
                if replay and key == 'finalists':
                    draw = 1
                elif replay and key == 'spotlight' and index < segment.step_index:
                    draw = max(len(category.sudo()._ilri_finalists()) - 1, 0)
                event._ilri_screen_set('vote', category.id, key, draw)
        elif kind == 'raffle':
            raffle = segment.raffle_id
            step, prize_id = key.split(':')
            draw = raffle.sudo().draw_ids.filtered(lambda d: d.state == 'winner' and d.prize_id.id == int(prize_id))[:1]
            if step == 'title':
                event._ilri_screen_set('raffle', raffle.id, 'title', draw.id or 0)
            elif step == 'draw':
                if not draw:
                    if replay:
                        return event._ilri_screen_set('raffle', raffle.id, 'title', 0)
                    if raffle.sudo()._ilri_next_prize().id != int(prize_id):
                        raise UserError(_("Draw the prizes in order."))
                    draw = raffle.action_draw_next()
                event._ilri_screen_set('raffle', raffle.id, 'draw', draw.id)
            else:
                if not draw:
                    raise UserError(_("Draw the winner first."))
                event._ilri_screen_set('raffle', raffle.id, 'winner', draw.id)
        elif kind == 'long_service':
            step, ref = key.split(':')
            event._ilri_screen_set('service', int(ref), step, 1 if replay else 0)
        elif kind == 'winners':
            category = self.env['event.vote.category'].sudo().browse(int(key.split(':')[1]))
            event._ilri_screen_set('vote', category.id, 'results')
        segment.write({'step_index': index, 'state': 'live'})
        if event.ilri_live_segment_id != segment:
            event.ilri_live_segment_id = segment
        return True

    def _ilri_segment_go_live(self, segment):
        """Make segment the live one: the previous live segment is done (or back to pending if it never
        started)."""
        event = self.sudo()
        previous = event.ilri_live_segment_id
        if previous and previous != segment:
            previous.state = 'done' if previous.step_index >= 0 else 'pending'
        if segment.state in ('done', 'skipped'):
            segment.write({'state': 'pending', 'step_index': -1})
        event.ilri_live_segment_id = segment

    # ------------------------------------------------------------ the presenter's commands

    def _ilri_undo_snapshot(self):
        event = self.sudo()
        segment = event.ilri_live_segment_id
        return {'screen': event._ilri_screen_memo(), 'live': segment.id or False,
                'segments': {str(s.id): [s.state, s.step_index] for s in event.ilri_rundown_ids
                             if s.state != 'pending' or s == segment},
                'label': event._ilri_screen_label(event._ilri_screen_now())}

    def _ilri_undo_save(self, snapshot, effect):
        event = self.sudo()
        event.ilri_undo = False if effect else json.dumps(dict(snapshot, at=time.time()))

    def _ilri_undo_state(self):
        event = self.sudo()
        if not event.ilri_undo:
            return None
        try:
            undo = json.loads(event.ilri_undo)
        except ValueError:
            return None
        left = UNDO_SECONDS - (time.time() - undo.get('at', 0))
        if left <= 0:
            return None
        return dict(undo, seconds=int(left) + 1)

    def _ilri_rundown_next(self, confirm=False):
        event = self.sudo()
        move = self._ilri_next_move()
        if not move:
            raise UserError(_("The rundown is empty. Add a segment first."))
        if move.get('disabled'):
            raise UserError(_("The big screen is frozen. Unfreeze it first."))
        if move['confirm'] and not confirm:
            raise UserError(_("Confirm first: %s.", move['effect'] or move['label']))
        snapshot = self._ilri_undo_snapshot()
        segment = event.ilri_live_segment_id
        if move['action'] == 'resume':
            self._ilri_segment_apply(segment, move['step'], replay=True)
        elif move['action'] == 'sub':
            screen = event._ilri_screen_now()
            if segment.type == 'vote_category':
                self._ilri_present_vote('next', segment.category_id.sudo())
            else:
                current = event._ilri_service_now(screen)
                event._ilri_screen_set('service', current['id'], current['step'], 1)
        elif move['action'] == 'step':
            self._ilri_segment_apply(segment, move['step'])
        elif move['action'] == 'segment':
            following = self.env['event.rundown.segment'].sudo().browse(move['segment'])
            self._ilri_segment_go_live(following)
            self._ilri_segment_apply(following, 0)
        elif move['action'] == 'end':
            segment.state = 'done'
            event.ilri_live_segment_id = False
            event._ilri_screen_show_scene('idle')
        self._ilri_undo_save(snapshot, move.get('confirm'))
        event.ilri_screen_back = False

    def _ilri_rundown_back(self):
        event = self.sudo()
        if event.ilri_screen_frozen:
            raise UserError(_("The big screen is frozen. Unfreeze it first."))
        segment = event.ilri_live_segment_id
        if not segment:
            raise UserError(_("Nothing to go back to."))
        screen = event._ilri_screen_now()
        position = self._ilri_segment_position(segment, screen)
        snapshot = self._ilri_undo_snapshot()
        if segment.type == 'vote_category' and screen['kind'] == 'vote' and screen['step'] == 'spotlight':
            timing = event._ilri_vote_timing(segment.category_id.sudo(), 'spotlight', screen['draw'])
            if timing['index'] > 0:
                event._ilri_screen_set('vote', segment.category_id.id, 'spotlight', timing['index'] - 1)
                return self._ilri_undo_save(snapshot, False)
        if position <= 0:
            raise UserError(_("This is the first step of %s.", segment.title))
        self._ilri_segment_apply(segment, position - 1, replay=True)
        self._ilri_undo_save(snapshot, False)

    def _ilri_rundown_restart(self):
        event = self.sudo()
        segment = event.ilri_live_segment_id
        if not segment or segment.step_index < 0:
            raise UserError(_("No step to restart."))
        position = self._ilri_segment_position(segment)
        self._ilri_segment_apply(segment, position if position >= 0 else segment.step_index, replay=True)

    def _ilri_rundown_skip(self):
        """The live segment is skipped; the next one becomes live (Next starts it)."""
        event = self.sudo()
        segment = event.ilri_live_segment_id or self._ilri_next_segment()
        if not segment:
            raise UserError(_("No segment to skip."))
        following = self._ilri_next_segment(segment)
        segment.state = 'skipped' if segment.step_index < 0 else 'done'
        event.ilri_live_segment_id = following or False
        event.ilri_undo = False

    def _ilri_rundown_goto(self, segment_id):
        segment = self._ilri_segment(segment_id)
        self._ilri_segment_go_live(segment)
        self._ilri_segment_apply(segment, 0)
        self.sudo().write({'ilri_undo': False, 'ilri_screen_back': False})

    def _ilri_rundown_undo(self):
        event = self.sudo()
        undo = self._ilri_undo_state()
        if not undo:
            raise UserError(_("Nothing to undo (it is available for %s seconds).", UNDO_SECONDS))
        Segment = self.env['event.rundown.segment'].sudo()
        for segment_id, (state, step_index) in undo['segments'].items():
            Segment.browse(int(segment_id)).exists().write({'state': state, 'step_index': step_index})
        for segment in event.ilri_rundown_ids.filtered(lambda s: str(s.id) not in undo['segments'] and s.state != 'pending'):
            segment.write({'state': 'pending', 'step_index': -1})
        event.ilri_live_segment_id = Segment.browse(undo['live'] or []).exists()
        event._ilri_screen_restore(undo['screen'])
        event.ilri_undo = False

    def _ilri_screen_memo(self):
        """What the screen shows now, to put back later (undo, back to where we were): the state, settled
        (the rotation's current scene), with the announcement's words."""
        event = self.sudo()
        screen = event._ilri_screen_settle()
        return {'state': event._ilri_screen_format(screen['kind'], screen['id'], screen['step'], screen['draw'],
                                                   screen.get('scene')),
                'title': event.ilri_screen_announce_title or '', 'line': event.ilri_screen_announce_line or ''}

    def _ilri_screen_restore(self, memo):
        event = self.sudo()
        memo = memo if isinstance(memo, dict) else {'state': memo or 'idle'}
        parsed = event._ilri_screen_parse(memo.get('state') or 'idle')
        if parsed['kind'] == 'announce':
            event.write({'ilri_screen_announce_title': memo.get('title') or '',
                         'ilri_screen_announce_line': memo.get('line') or ''})
        event._ilri_screen_set(parsed['kind'], parsed['id'], parsed['step'], parsed['draw'], parsed.get('scene'))

    def _ilri_segment(self, segment_id):
        segment = self.env['event.rundown.segment'].sudo().browse(int(segment_id or 0)).exists()
        if not segment or segment.event_id != self:
            raise UserError(_("This segment belongs to another event."))
        return segment

    # ------------------------------------------------------------ quick actions

    def _ilri_interrupt(self):
        """Remember what the screen showed before Blank, Announce or the photo loop (once)."""
        event = self.sudo()
        if event._ilri_screen_parse()['kind'] not in ('blank', 'announce') or not event.ilri_screen_back:
            event.ilri_screen_back = json.dumps(event._ilri_screen_memo())
        event.ilri_undo = False

    def _ilri_back_to_where_we_were(self):
        event = self.sudo()
        if not event.ilri_screen_back:
            raise UserError(_("Nothing to go back to."))
        try:
            memo = json.loads(event.ilri_screen_back)
        except ValueError:
            memo = {'state': 'idle'}
        event.ilri_screen_back = False
        event._ilri_screen_restore(memo)

    def _ilri_freeze(self, frozen):
        event = self.sudo()
        if frozen and not event.ilri_screen_frozen:
            event.write({'ilri_screen_frozen': True, 'ilri_freeze_paused': event.ilri_screen_paused})
            event._ilri_screen_pause(True)
        elif not frozen and event.ilri_screen_frozen:
            event.write({'ilri_screen_frozen': False})
            event._ilri_screen_pause(event.ilri_freeze_paused)

    def _ilri_photo_loop(self):
        event = self.sudo()
        self._ilri_interrupt()
        event._ilri_screen_rotation_set({'auto': True, 'scenes': PHOTO_LOOP})
        event.ilri_screen_paused = False
        event._ilri_screen_show_scene('photos')

    # ------------------------------------------------------------ editing

    def _ilri_segment_save(self, values):
        """Add or change a segment from the presenter (event managers)."""
        values = dict(values or {})
        allowed = {'title', 'line', 'type', 'category_id', 'raffle_id', 'scenes', 'interval', 'presenter_user_id',
                   'mc_notes', 'planned_time'}
        vals = {k: v for k, v in values.items() if k in allowed}
        for key in ('category_id', 'raffle_id', 'presenter_user_id'):
            if key in vals:
                vals[key] = int(vals[key] or 0) or False
        if 'scenes' in vals and isinstance(vals['scenes'], list):
            vals['scenes'] = ','.join(s for s in vals['scenes'] if s in SCENE_KEYS)
        if 'planned_time' in vals:
            vals['planned_time'] = float(vals['planned_time'] or 0)
        Segment = self.env['event.rundown.segment']
        if values.get('id'):
            segment = self._ilri_segment(values['id'])
            segment.with_env(self.env).write(vals)
            return segment
        last = max(self.sudo().ilri_rundown_ids.mapped('sequence') or [0])
        return Segment.create(dict(vals, event_id=self.id, sequence=last + 10,
                                   title=vals.get('title') or _("New segment")))

    def _ilri_segment_order(self, ids):
        Segment = self.env['event.rundown.segment']
        for index, segment_id in enumerate(ids or []):
            segment = self._ilri_segment(segment_id)
            if segment.sequence != (index + 1) * 10:
                segment.with_env(self.env).write({'sequence': (index + 1) * 10})
        return Segment

    # ------------------------------------------------------------ the presenter's calls

    def _ilri_rundown_action(self, action, record_id, value, confirm):
        """The driver's commands (presenter.py checked the session drives)."""
        event = self.sudo()
        value = value if isinstance(value, dict) else {}
        if action in ('step_next', 'step_back', 'step_restart', 'segment_skip', 'step_jump') and \
                event.ilri_screen_frozen:
            raise UserError(_("The big screen is frozen. Unfreeze it first."))
        if action == 'step_next':
            self._ilri_rundown_next(confirm=confirm)
        elif action == 'step_back':
            self._ilri_rundown_back()
        elif action == 'step_restart':
            self._ilri_rundown_restart()
        elif action == 'segment_skip':
            self._ilri_rundown_skip()
        elif action == 'segment_go':
            self._ilri_rundown_goto(record_id)
        elif action == 'undo':
            self._ilri_rundown_undo()
        elif action in ('freeze', 'unfreeze'):
            self._ilri_freeze(action == 'freeze')
        elif action == 'photo_loop':
            self._ilri_photo_loop()
        elif action == 'back_to':
            self._ilri_back_to_where_we_were()
        elif action in ('vote_extend', 'vote_close'):
            segment = event.ilri_live_segment_id
            category = segment.category_id if segment.type == 'vote_category' else False
            if not category:
                raise UserError(_("No voting in this segment."))
            if action == 'vote_close' and not confirm:
                raise UserError(_("Confirm first: this closes voting."))
            self.ilri_vote_action(category.id, 'extend' if action == 'vote_extend' else 'close')
        elif action == 'raffle_redraw':
            segment = event.ilri_live_segment_id
            if segment.type != 'raffle':
                raise UserError(_("No raffle in this segment."))
            if not confirm:
                raise UserError(_("Confirm first: the winner is marked absent and a new winner is drawn."))
            self._ilri_present_raffle('redraw', segment.raffle_id)
            event.ilri_undo = False
        elif action == 'service_absent':
            self._ilri_present_service('absent', value)
        elif action == 'service_auto':
            self._ilri_present_service('auto', value)
        elif action == 'step_jump':
            # any step of the live segment, as with Back: never a side effect
            segment = event.ilri_live_segment_id
            if not segment:
                raise UserError(_("Go to a segment first."))
            snapshot = self._ilri_undo_snapshot()
            self._ilri_segment_apply(segment, int(value.get('index') or 0), replay=True)
            self._ilri_undo_save(snapshot, False)
            event.ilri_screen_back = False
        else:
            raise UserError(_("Unknown action."))

    def _ilri_rundown_edit(self, action, record_id, value):
        """Editing the rundown (event managers, driving or not)."""
        value = value if isinstance(value, dict) else {}
        if action == 'segment_save':
            self._ilri_segment_save(dict(value, id=record_id or value.get('id')))
        elif action == 'segment_notes':
            self._ilri_segment(record_id).with_env(self.env).write({'mc_notes': (value.get('notes') or '')[:4000]})
        elif action == 'segment_order':
            self._ilri_segment_order(value.get('ids') or [])
        elif action == 'segment_delete':
            segment = self._ilri_segment(record_id)
            if segment.state == 'live' or self.sudo().ilri_live_segment_id == segment:
                raise UserError(_("This segment is on the big screen. Move on first."))
            segment.with_env(self.env).unlink()
        elif action == 'rundown_reset':
            self.env['event.rundown.segment']._check_manager()
            event = self.sudo()
            if not value.get('confirm'):
                raise UserError(_("Confirm first: every segment is replaced (notes included)."))
            event.ilri_live_segment_id = False
            event.ilri_rundown_ids.unlink()
            event._ilri_rundown_generate()

    def _ilri_owner_handover(self):
        """The segment Next starts (or the live one) belongs to another presenter who has the presenter
        open: "Hand over to <owner> for <segment>"."""
        event = self.sudo()
        move = self._ilri_next_move() or {}
        segment = self.env['event.rundown.segment'].sudo().browse(
            move['segment'] if move.get('action') == 'segment' else event.ilri_live_segment_id.id or []).exists()
        owner = segment.presenter_user_id
        if not owner or owner == self.env.user:
            return False
        if not self._ilri_sessions().filtered(lambda s: s.user_id == owner):
            return False
        return {'segment': segment.id, 'title': segment.title, 'name': owner.name, 'initials': _initials(owner.name)}

    # ------------------------------------------------------------ what the presenter shows

    def _ilri_rundown_rows(self):
        event = self.sudo()
        live = event.ilri_live_segment_id
        screen = event._ilri_screen_now()
        rows = []
        for segment in event.ilri_rundown_ids.sorted(lambda s: (s.sequence, s.id)):
            steps = segment._ilri_steps()
            position = self._ilri_segment_position(segment, screen) if segment == live else -1
            current = position if position >= 0 else (segment.step_index if segment == live else -1)
            owner = segment.presenter_user_id
            rows.append({
                'id': segment.id, 'title': segment.title, 'type': segment.type, 'state': segment.state,
                'live': segment == live, 'time': event._ilri_clock(segment.planned_time) if segment.planned_time else '',
                'planned_time': segment.planned_time, 'summary': segment._ilri_summary(steps),
                'owner': {'id': owner.id, 'name': owner.name, 'initials': _initials(owner.name)} if owner else False,
                'steps': [{'label': s['label'], 'status': 'current' if i == current else (
                    'done' if i < current else 'todo'), 'effect': s.get('effect') or ''} for i, s in enumerate(steps)],
                'notes': segment.mc_notes or '', 'line': segment.line or '',
                'category_id': segment.category_id.id, 'raffle_id': segment.raffle_id.id,
                'scenes': segment._ilri_scene_keys(), 'interval': segment.interval,
            })
        return rows

    def _ilri_my_segment(self):
        """The follower notice's "Your segment": the next segment this user presents."""
        segment = self.sudo().ilri_rundown_ids.filtered(
            lambda s: s.presenter_user_id == self.env.user and s.state in ('pending', 'live')).sorted(
            lambda s: (s.sequence, s.id))[:1]
        if not segment:
            return False
        return {'id': segment.id, 'title': segment.title,
                'time': self._ilri_clock(segment.planned_time) if segment.planned_time else ''}

    def _ilri_rundown_options(self):
        """The segment dialog's lists."""
        event = self.sudo()
        managers = self.env['res.users'].sudo().search(
            [('groups_id', 'in', self.env.ref('event.group_event_manager').id), ('share', '=', False)],
            order='name', limit=80)
        return {
            'types': [{'key': k, 'name': v} for k, v in SEGMENT_TYPES],
            'categories': [{'id': c.id, 'name': c.name} for c in event.ilri_vote_category_ids],
            'raffles': [{'id': r.id, 'name': r.name} for r in event.ilri_raffle_ids],
            'scenes': [{'key': k, 'name': event._ilri_scene_label(k)} for k in SCENE_KEYS],
            'intervals': [k for k, _label in INTERVALS],
            'presenters': [{'id': u.id, 'name': u.name} for u in managers],
            'suggestions': event._ilri_rundown_suggestions(),
        }

    def _ilri_rundown_suggestions(self):
        """Optional segments the Add segment dialog offers: 'Dessert is served' (an announcement at the
        event's dessert time) while the rundown has none."""
        event = self.sudo()
        opens = event.ilri_dessert_opens_at
        if event.ilri_dessert_mode != 'separate' or not opens:
            return []
        title = _("Dessert is served")
        if any((s.title or '').strip().lower() == title.lower() for s in event.ilri_rundown_ids):
            return []
        local = event._ilri_local_now(opens)
        return [{'title': title, 'type': 'announcement', 'line': _("Collect yours at the dessert table"),
                 'planned_time': local.hour + local.minute / 60.0}]

    def _ilri_context_card(self):
        """The right column's card for the live segment: the voting timer, the raffle's prize, the honoree."""
        event = self.sudo()
        segment = event.ilri_live_segment_id
        if not segment:
            return False
        screen = event._ilri_screen_now()
        if segment.type == 'vote_category':
            category = segment.category_id.sudo()
            phase = category._ilri_phase()
            seconds = int((category.closes_at - fields.Datetime.now()).total_seconds()) \
                if phase == 'open' and category.closes_at else False
            return {'kind': 'vote', 'id': category.id, 'phase': phase, 'name': category.name,
                    'closes_in': max(seconds, 0) if seconds is not False else False,
                    'closes': category._ilri_local(category.closes_at) if category.closes_at else '',
                    'votes': category.vote_count}
        if segment.type == 'raffle':
            raffle = segment.raffle_id.sudo()
            prizes = raffle.prize_ids.sorted(lambda p: (p.sequence, p.id))
            draw = self.env['event.raffle.draw'].sudo().browse(screen['draw'] or []).exists() \
                if screen['kind'] == 'raffle' and screen['id'] == raffle.id else False
            prize = draw.prize_id if draw else raffle._ilri_next_prize()
            index = list(prizes).index(prize) + 1 if prize in prizes else len(prizes)
            return {'kind': 'raffle', 'id': raffle.id, 'prize': prize.name if prize else '', 'index': index,
                    'count': len(prizes), 'winner': draw.registration_id.name if draw and draw.state == 'winner' else '',
                    'can_redraw': bool(draw and draw.state == 'winner' and screen['step'] in ('draw', 'winner'))}
        if segment.type == 'long_service':
            honoree = False
            if screen['kind'] == 'service':
                current = event._ilri_service_now(screen)
                if current['step'] in ('honoree', 'top'):
                    honoree = self.env['event.service.honoree'].sudo().browse(current['id']).exists()
            return {'kind': 'service', 'auto': event.ilri_service_auto,
                    'honoree': {'id': honoree.id, 'name': honoree.name, 'absent': honoree.absent,
                                'on_behalf': honoree.on_behalf or ''} if honoree else False}
        if segment.type == 'scene_loop':
            return {'kind': 'loop', 'scenes': [event._ilri_scene_label(s) for s in segment._ilri_scene_keys()],
                    'interval': segment.interval}
        return False


def _initials(name):
    parts = [p for p in (name or '').split() if p[:1].isalpha()]
    return ((parts[0][0] + (parts[-1][0] if len(parts) > 1 else '')) if parts else '?').upper()
