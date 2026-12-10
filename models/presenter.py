"""The presenter (/event/<slug>/present) and what the big screen shows.

The big screen shows exactly one thing, stored on the event as ilri_screen_state:

    idle                              the event details (theme, date, time, venue)
    scene:<key>                       a rotation scene (programme, photos...: see screen_scenes.py)
    announce                          an announcement typed by the presenter
    blank                             logo and sand band only
    raffle:<id>:<step>:<draw id>      step: title, draw (shuffle, then the stored winner), winner
    vote:<id>:<step>                  step: live, title, finalists, third, second, winner, results

The screen's payload is built from the step: a step only sends what it reveals, so the winner of a
category never reaches the screen (or its network traffic) before the "Reveal winner" step.
One presenter session drives at a time; the others follow (presenter_control.py). The evening runs as a
rundown of segments (rundown.py): Next does exactly one step.
"""
import base64
import secrets
import time
from datetime import datetime, timedelta, timezone

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_datetime

from .screen_scenes import SCENE_KEYS, split_words

VOTE_STEPS = [
    ('title', 'Title card'),
    ('finalists', 'Meet the nominees'),
    ('spotlight', 'Nominee spotlight'),
    ('third', 'Reveal 3rd place'),
    ('second', 'Reveal 2nd place'),
    ('winner', 'Reveal winner'),
    ('results', 'Full results'),
]
RAFFLE_STEPS = [
    ('title', 'Title card'),
    ('draw', 'Shuffle & draw'),
    ('winner', 'Winner'),
    ('next', 'Next prize'),
]
PLACE_INDEX = {'third': 2, 'second': 1, 'winner': 0}
SERVICE_STEPS = ('title', 'tier', 'honoree', 'together', 'top', 'closing')
SPOTLIGHT_DWELL = 8       # seconds per nominee in the nominee spotlight (it moves on by itself)


def precise_now():
    """Now in naive UTC with milliseconds (fields.Datetime.now() drops them): timed steps need them."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def service_duration(step, data):
    """Seconds a long service step's entrance takes (keep in line with screen.scss .s-ls-*): Next during it
    first finishes it."""
    if step == 'title':
        return 1.0 + 0.6 + 0.25 * len(data.get('tiers') or []) + 0.4
    if step == 'tier':
        return 1.2
    if step in ('honoree', 'top'):
        words = len((data.get('person') or {}).get('tribute', '').split())
        return 2.2 + 0.06 * words + (0.8 if step == 'top' else 0)
    if step == 'together':
        return 0.6 + 0.15 * len(data.get('people') or [])
    if step == 'closing':
        return 2.2 + 0.08 * len(data.get('names') or [])
    return 0


def meet_duration(count):
    """Seconds the "Meet the nominees" entrance takes with count cards: the headline (0.9 s), the cards
    350 ms apart, the last card's photo settling (0.9 s), the gold underline (0.8 s). Keep in line with
    screen.scss (.s-meet)."""
    return 0.9 + 0.35 * max(count - 1, 0) + 0.9 + 0.8
DISPLAY_WINDOW = 10       # a display polled in the last 10 s counts as connected


class IlriScreenDisplay(models.Model):
    """A big screen (browser tab on the venue PC) that polled recently: "Big screen connected · 2 displays"."""
    _name = 'ilri.screen.display'
    _description = 'Big Screen Display'
    _log_access = False

    event_id = fields.Many2one('event.event', required=True, index=True, ondelete='cascade')
    client = fields.Char(required=True)
    last_seen = fields.Datetime(required=True, index=True)

    _sql_constraints = [('event_client_unique', 'UNIQUE(event_id, client)', 'One row per display.')]

    @api.model
    def _ilri_seen(self, event, client):
        client = (client or '')[:40]
        if not client:
            return
        self.env.cr.execute("""
            INSERT INTO ilri_screen_display (event_id, client, last_seen) VALUES (%s, %s, %s)
            ON CONFLICT (event_id, client) DO UPDATE SET last_seen = EXCLUDED.last_seen
        """, [event.id, client, fields.Datetime.now()])

    @api.model
    def _ilri_count(self, event):
        since = fields.Datetime.now() - timedelta(seconds=DISPLAY_WINDOW)
        return self.sudo().search_count([('event_id', '=', event.id), ('last_seen', '>=', since)])

    @api.autovacuum
    def _gc_old_displays(self):
        self.sudo().search([('last_seen', '<', fields.Datetime.now() - timedelta(days=1))]).unlink()


class EventEvent(models.Model):
    _inherit = 'event.event'

    ilri_presenter_id = fields.Many2one('res.users', 'Presenter', copy=False)
    ilri_presenter_seen = fields.Datetime('Presenter Seen', copy=False)
    ilri_screen_step_at = fields.Datetime('Screen Step At', copy=False,
                                          help="When the screen state last changed: timed steps (meet the "
                                               "nominees, nominee spotlight) count from it.")
    ilri_screen_step_ts = fields.Float('Screen Step Time', copy=False, digits=(16, 3),
                                       help="ilri_screen_step_at to the millisecond (Datetime keeps seconds).")
    ilri_screen_calm = fields.Boolean('Calm mode', copy=False,
                                      help="The big screen replaces every movement with simple 300 ms fades.")

    # ------------------------------------------------------------ screen state

    def _ilri_screen_parse(self, state=None):
        """{'kind', 'id', 'step', 'draw'} of a screen state ('raffle:<id>' alone: the raffle's latest)."""
        parts = (state if state is not None else (self.sudo().ilri_screen_state or 'idle')).split(':')
        kind = parts[0] if parts[0] in ('idle', 'blank', 'raffle', 'vote', 'scene', 'announce', 'service') else 'idle'
        if kind == 'scene':
            if len(parts) > 1 and parts[1] in SCENE_KEYS and parts[1] != 'idle':
                return {'kind': 'scene', 'id': False, 'step': False, 'draw': False, 'scene': parts[1]}
            kind = 'idle'
        if kind in ('idle', 'blank', 'announce'):
            return {'kind': kind, 'id': False, 'step': False, 'draw': False, 'scene': 'idle' if kind == 'idle' else False}
        record_id = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if kind == 'service':
            # long service: 'service:<tier or honoree id>:<step>[:1 = the entrance was skipped]'
            step = parts[2] if len(parts) > 2 and parts[2] in SERVICE_STEPS else 'title'
            settled = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
            return {'kind': kind, 'id': record_id, 'step': step, 'draw': settled, 'scene': False}
        if kind == 'raffle':
            step = parts[2] if len(parts) > 2 and parts[2] in ('title', 'draw', 'winner') else 'winner'
            draw = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
            if len(parts) <= 2:
                raffle = self.env['event.raffle'].sudo().browse(record_id).exists()
                latest = raffle.draw_ids.filtered(lambda d: d.state == 'winner').sorted('id')[-1:] if raffle else False
                step, draw = ('winner', latest.id) if latest else ('title', 0)
            return {'kind': kind, 'id': record_id, 'step': step, 'draw': draw, 'scene': False}
        steps = dict(VOTE_STEPS, live='live')
        step = parts[2] if len(parts) > 2 and parts[2] in steps else 'live'
        # 'draw' of a vote: meet the nominees 1 = the entrance was skipped; spotlight n = from nominee n
        index = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
        return {'kind': kind, 'id': record_id, 'step': step, 'draw': index, 'scene': False}

    @staticmethod
    def _ilri_screen_format(kind, record_id=False, step=False, draw=False, scene=False):
        if kind == 'scene' and scene and scene != 'idle':
            return 'scene:%s' % scene
        if kind in ('idle', 'blank', 'announce', 'scene'):
            return 'idle' if kind == 'scene' else kind
        if kind == 'raffle':
            return 'raffle:%s:%s:%s' % (record_id, step, draw or 0)
        if kind == 'service':
            return 'service:%s:%s%s' % (record_id or 0, step, ':1' if draw else '')
        if draw and step in ('finalists', 'spotlight'):
            return 'vote:%s:%s:%s' % (record_id, step, draw)
        return 'vote:%s:%s' % (record_id, step)

    def _ilri_screen_set(self, kind, record_id=False, step=False, draw=False, scene=False):
        """Put something on screen. A rotation scene restarts the rotation's clock; anything else (a draw, a
        reveal, an announcement, blank) interrupts the rotation and remembers the scene it replaced."""
        self.ensure_one()
        event = self.sudo()
        vals = {'ilri_screen_state': self._ilri_screen_format(kind, record_id, step, draw, scene),
                'ilri_screen_seq': event.ilri_screen_seq + 1, 'ilri_screen_step_at': fields.Datetime.now(),
                'ilri_screen_step_ts': time.time()}
        if kind in ('idle', 'scene'):
            vals.update(ilri_screen_anchor=fields.Datetime.now(), ilri_screen_resume=False)
        else:
            current = event._ilri_screen_now()
            if current['kind'] in ('idle', 'scene'):
                vals['ilri_screen_resume'] = self._ilri_screen_format(current['kind'], scene=current['scene'])
        event.write(vals)

    def _ilri_screen_raffle_drawn(self, raffle, draw):
        """A draw (from the presenter or the admin card) on the raffle the screen shows: the screen plays it."""
        for event in self.sudo():
            parsed = event._ilri_screen_parse()
            if parsed['kind'] == 'raffle' and parsed['id'] == raffle.id:
                event._ilri_screen_set('raffle', raffle.id, 'draw', draw.id)

    # ------------------------------------------------------------ steps

    def _ilri_vote_steps(self, category):
        """The reveal steps that apply to this category (no 3rd place with two nominees voted for...)."""
        voted = [row for row in category._ilri_results()['rows'] if row['votes']]
        steps = []
        for key, label in VOTE_STEPS:
            if key in ('finalists', 'spotlight') and not category._ilri_finalists():
                continue
            if key in PLACE_INDEX and len(voted) <= PLACE_INDEX[key]:
                continue
            steps.append((key, _(label)))  # noqa: the labels are listed in VOTE_STEPS
        return steps

    def _ilri_item(self, kind, record_id):
        Model = self.env['event.raffle' if kind == 'raffle' else 'event.vote.category'].sudo()
        record = Model.browse(record_id).exists()
        if not record or record.event_id != self:
            raise UserError(_("This item belongs to another event."))
        return record

    def _ilri_item_steps(self, kind, record_id):
        """Steps of an item with their status against what the screen shows: done, current or todo."""
        self.ensure_one()
        record = self._ilri_item(kind, record_id)
        screen = self._ilri_screen_parse()
        on_screen = screen['kind'] == kind and screen['id'] == record.id
        if kind == 'vote':
            steps = self._ilri_vote_steps(record)
            keys = [key for key, _label in steps]
            current = screen['step'] if on_screen and screen['step'] in keys else None
            index = keys.index(current) if current else -1
            presentable = record._ilri_phase() in ('closed', 'presented')
            items = [{'key': key, 'label': label,
                      'status': 'current' if i == index else ('done' if i < index else 'todo')}
                     for i, (key, label) in enumerate(steps)]
            following = steps[index + 1] if presentable and index + 1 < len(steps) else None
            if current in ('finalists', 'spotlight'):
                timing = self._ilri_vote_timing(record, current, screen['draw'])
                if current == 'spotlight':
                    items[index]['label'] = _("Nominee spotlight · %(n)s of %(count)s", n=timing['index'] + 1,
                                              count=timing['count'])
                    if timing['index'] + 1 < timing['count']:
                        following = ('spotlight', _("Next nominee"))
                elif not timing['settled']:
                    following = ('finalists', _("Skip to all nominees"))
            return {
                'kind': 'vote', 'id': record.id, 'name': record.name, 'phase': record._ilri_phase(),
                'steps': items, 'on_screen': on_screen, 'step': screen['step'] if on_screen else False,
                'next': following and {'key': following[0], 'label': following[1]},
                'can_back': index > 0, 'can_redraw': False,
                'notice': '' if presentable else _("Close voting before presenting the winner."),
            }
        raffle = record
        step = screen['step'] if on_screen else None
        draw = self.env['event.raffle.draw'].sudo().browse(screen['draw'] or []).exists() if on_screen else False
        next_prize = raffle._ilri_next_prize()
        order = ['title', 'draw', 'winner', 'next']
        index = order.index(step) if step in order else -1
        items = [{'key': key, 'label': _(label),
                  'status': 'current' if i == index else ('done' if i < index else 'todo')}
                 for i, (key, label) in enumerate(RAFFLE_STEPS)]
        if step == 'title' or step is None:
            following = ('draw', _("Shuffle & draw")) if (next_prize and not draw) else (
                ('draw', _("Show the winner")) if draw else None)
        elif step == 'draw':
            following = ('winner', _("Winner"))
        else:
            following = ('next', _("Next prize · %s", next_prize.name)) if next_prize else None
        prize = draw.prize_id if draw else next_prize
        return {
            'kind': 'raffle', 'id': raffle.id, 'name': raffle.name, 'phase': raffle.state,
            'steps': items, 'on_screen': on_screen, 'step': step or False,
            'prize': prize.name if prize else '',
            'next': following and {'key': following[0], 'label': following[1]},
            'can_back': step in ('draw', 'winner'),
            'can_redraw': bool(draw and draw.state == 'winner' and step in ('draw', 'winner')),
            'notice': '' if raffle.state != 'draft' else _("Mark the raffle ready first."),
        }

    # ------------------------------------------------------------ presenter actions

    RUNDOWN_ACTIONS = ('step_next', 'step_back', 'step_restart', 'segment_skip', 'segment_go', 'undo', 'freeze',
                       'unfreeze', 'photo_loop', 'back_to', 'vote_extend', 'vote_close', 'raffle_redraw',
                       'service_absent', 'service_auto', 'step_jump')
    CONTROL_ACTIONS = ('take', 'handover_offer', 'handover_owner', 'handover_accept', 'handover_decline', 'ask',
                       'allow', 'deny', 'emergency', 'takeover', 'notice_ok')
    EDIT_ACTIONS = ('segment_save', 'segment_order', 'segment_delete', 'segment_notes', 'rundown_reset')

    def ilri_present_action(self, action, kind=None, record_id=None, take=False, value=None, session=None,
                            device=None, confirm=False):
        """Rundown (driver): step_next (confirm: the second tap of a step with a side effect), step_back,
        step_restart, segment_skip, segment_go (record_id: the segment), undo, freeze, unfreeze, photo_loop,
        back_to (back to where we were), vote_extend, vote_close, raffle_redraw (confirm), service_absent.
        Item steps (kind vote, raffle, service): next, back, redraw, live, present, draw.
        Screen: blank, idle, show (value: a scene), scene_next, scene_prev, pause, resume, rotation (value:
        auto, interval, scenes), calm, announce (value: title, line). Polls (kind 'poll'): poll_open,
        poll_close, poll_show.
        Any manager: approve, hide (kind 'post'); segment_save, segment_order, segment_delete, segment_notes,
        rundown_reset (the rundown); the control actions (presenter_control.py).
        session: the presenter page's session key: only the driving session's commands go through."""
        self.ensure_one()
        self._ilri_check_manager()
        if action in self.CONTROL_ACTIONS:
            if action == 'take':
                self._ilri_presenter_touch(take=True, session=session, device=device)
            else:
                self._ilri_control_action(action, session, value)
            return self.ilri_present_state(kind, record_id, session=session, device=device)
        if action in ('approve', 'hide'):
            post = self.env['event.screen.post'].browse(int(record_id or 0)).exists()
            if not post or post.event_id != self:
                raise UserError(_("This post belongs to another event."))
            post.action_approve() if action == 'approve' else post.action_hide()
            return self.ilri_present_state(None, None, session=session, device=device)
        if action in self.EDIT_ACTIONS:
            self._ilri_rundown_edit(action, record_id, value)
            return self.ilri_present_state(kind, record_id if kind else None, session=session, device=device)
        self._ilri_presenter_require(session=session, device=device)
        if action in self.RUNDOWN_ACTIONS:
            self._ilri_rundown_action(action, record_id, value, confirm)
            return self.ilri_present_state(None, None, session=session, device=device)
        value = value or {}
        if action == 'blank':
            self._ilri_interrupt()
            self._ilri_screen_set('blank')
        elif action == 'idle':
            self._ilri_screen_show_scene('idle')
        elif action == 'show':
            self._ilri_screen_show_scene(value.get('scene') if isinstance(value, dict) else value)
        elif action in ('scene_next', 'scene_prev'):
            self._ilri_screen_step_scene(1 if action == 'scene_next' else -1)
        elif action == 'pause':
            self._ilri_screen_pause(True)
        elif action == 'resume':
            if self._ilri_screen_parse()['kind'] in ('idle', 'scene'):
                self._ilri_screen_pause(False)
            else:
                self._ilri_screen_resume()
        elif action == 'rotation':
            self._ilri_screen_rotation_set(value)
        elif action == 'calm':
            on = bool(value.get('on') if isinstance(value, dict) else value)
            event = self.sudo()
            event.write({'ilri_screen_calm': on, 'ilri_screen_seq': event.ilri_screen_seq + 1})
        elif action == 'announce':
            title = (value.get('title') or '').strip()[:80]
            if not title:
                raise UserError(_("Type the announcement's title."))
            self._ilri_interrupt()
            self.sudo().write({'ilri_screen_announce_title': title,
                               'ilri_screen_announce_line': (value.get('line') or '').strip()[:160]})
            self._ilri_screen_set('announce')
        elif kind == 'poll':
            poll = self.env['event.poll'].browse(int(record_id or 0)).exists()
            if not poll or poll.event_id != self:
                raise UserError(_("This poll belongs to another event."))
            if action == 'poll_open':
                poll.action_open()
            elif action == 'poll_close':
                poll.action_close()
            elif action != 'poll_show':
                raise UserError(_("Unknown action."))
            self.sudo().ilri_screen_poll_id = poll
            if action != 'poll_close' or self._ilri_screen_now().get('scene') == 'poll':
                self._ilri_screen_show_scene('poll')
        elif kind == 'vote':
            self._ilri_present_vote(action, self._ilri_item('vote', record_id))
        elif kind == 'service':
            self._ilri_present_service(action, value)
        elif kind == 'raffle':
            self._ilri_present_raffle(action, self._ilri_item('raffle', record_id).sudo(False))
        else:
            raise UserError(_("Unknown action."))
        return self.ilri_present_state(kind, record_id, session=session, device=device)

    def _ilri_present_vote(self, action, category):
        screen = self._ilri_screen_parse()
        if action == 'live':
            if category._ilri_phase() != 'open':
                raise UserError(_("Live results are for open voting."))
            return self._ilri_screen_set('vote', category.id, 'live')
        if category._ilri_phase() not in ('closed', 'presented'):
            raise UserError(_("Close voting before presenting the winner."))
        keys = [key for key, _label in self._ilri_vote_steps(category)]
        current = screen['step'] if screen['kind'] == 'vote' and screen['id'] == category.id else None
        index = keys.index(current) if current in keys else -1
        if action not in ('present', 'next', 'back'):
            raise UserError(_("Unknown action."))
        if action != 'present' and current in ('finalists', 'spotlight'):
            timing = self._ilri_vote_timing(category, current, screen['draw'])
            if current == 'finalists' and action == 'next' and not timing['settled']:
                # Next during the entrance: the screen jumps to the finished state
                return self._ilri_screen_set('vote', category.id, 'finalists', 1)
            if current == 'spotlight':
                spot = timing['index'] + (1 if action == 'next' else -1)
                if 0 <= spot < timing['count']:
                    return self._ilri_screen_set('vote', category.id, 'spotlight', spot)
        if action == 'present':
            index = 0
        elif action == 'next':
            index = min(index + 1, len(keys) - 1)
        else:
            index = max(index - 1, 0)
        step = keys[index]
        if step in ('winner', 'results'):
            category._ilri_mark_presented()
        draw = 0
        if action == 'back' and step == 'finalists':
            draw = 1                                # back to the nominees: no second entrance
        elif action == 'back' and step == 'spotlight':
            draw = max(len(category._ilri_finalists()) - 1, 0)     # back from the places: the last nominee
        self._ilri_screen_set('vote', category.id, step, draw)

    def _ilri_screen_started(self):
        """When the screen state last changed, to the millisecond (naive UTC)."""
        event = self.sudo()
        if event.ilri_screen_step_ts:
            return datetime.fromtimestamp(event.ilri_screen_step_ts, timezone.utc).replace(tzinfo=None)
        return event.ilri_screen_step_at or precise_now()

    def _ilri_vote_timing(self, category, step, draw, now=None):
        """Where a timed step is right now. Meet the nominees: settled (the entrance finished or was
        skipped), elapsed. Nominee spotlight: index (it moves on every 8 s from the nominee the presenter
        chose, and stays on the last), count, within (seconds on that nominee), base, elapsed."""
        now = now or precise_now()
        elapsed = max((now - self._ilri_screen_started()).total_seconds(), 0.0)
        count = len(category._ilri_finalists())
        if step == 'finalists':
            return {'settled': bool(draw) or elapsed >= meet_duration(count), 'elapsed': round(elapsed, 2),
                    'count': count}
        base = min(draw or 0, max(count - 1, 0))
        index = min(base + int(elapsed // SPOTLIGHT_DWELL), max(count - 1, 0))
        within = elapsed - (index - base) * SPOTLIGHT_DWELL
        return {'index': index, 'count': count, 'base': base, 'elapsed': round(elapsed, 2),
                'within': round(min(within, SPOTLIGHT_DWELL), 2)}

    def _ilri_present_raffle(self, action, raffle):
        screen = self._ilri_screen_parse()
        on_screen = screen['kind'] == 'raffle' and screen['id'] == raffle.id
        step = screen['step'] if on_screen else None
        shown = self.env['event.raffle.draw'].sudo().browse(screen['draw'] or []).exists() if on_screen else False
        if action == 'present':
            return self._ilri_screen_set('raffle', raffle.id, 'title', 0)
        if action == 'redraw':
            draw = raffle.action_redraw()
            return self._ilri_screen_set('raffle', raffle.id, 'draw', draw.id)
        if action == 'draw' or (action == 'next' and step in (None, 'title') and not shown):
            draw = raffle.action_draw_next()
            return self._ilri_screen_set('raffle', raffle.id, 'draw', draw.id)
        if action == 'next':
            if step == 'title':
                return self._ilri_screen_set('raffle', raffle.id, 'draw', shown.id)
            if step == 'draw':
                return self._ilri_screen_set('raffle', raffle.id, 'winner', shown.id)
            if not raffle._ilri_next_prize():
                raise UserError(_("Every prize of %s has a winner.", raffle.name))
            return self._ilri_screen_set('raffle', raffle.id, 'title', 0)
        if action == 'back':
            if step == 'winner':
                return self._ilri_screen_set('raffle', raffle.id, 'draw', shown.id)
            if step == 'draw':
                return self._ilri_screen_set('raffle', raffle.id, 'title', shown.id)
            return None
        raise UserError(_("Unknown action."))

    # ------------------------------------------------------------ presenter state

    def ilri_present_state(self, kind=None, record_id=None, session=None, device=None):
        """Everything the presenter page shows; also its heartbeat (the session is seen; the driver keeps
        control)."""
        self.ensure_one()
        self._ilri_check_manager()
        mine = self._ilri_presenter_touch(session=session, device=device)
        now = fields.Datetime.now()
        self._ilri_rundown_ensure()
        if mine and not self.sudo().ilri_screen_anchor:
            self.sudo().ilri_screen_anchor = now     # the rotation's clock starts with the first presenter
        screen = self._ilri_screen_now(now)
        if not kind and screen['kind'] in ('raffle', 'vote', 'service'):
            kind, record_id = screen['kind'], screen['id']
        item = False
        if kind == 'service':
            item = self._ilri_service_item()
        elif kind in ('raffle', 'vote') and record_id:
            try:
                item = self._ilri_item_steps(kind, int(record_id))
            except UserError:
                item = False
        event = self.sudo()
        control = self._ilri_control_state(session)
        return dict(control, **{
            'rundown': self._ilri_rundown_rows(),
            'live_segment': event.ilri_live_segment_id.id or False,
            'next': self._ilri_next_move(),
            'context': self._ilri_context_card(),
            'frozen': event.ilri_screen_frozen,
            'undo': (lambda u: {'seconds': u['seconds'], 'label': u.get('label') or ''} if u else False)(
                self._ilri_undo_state()),
            'back': bool(event.ilri_screen_back),
            'owner_handover': self._ilri_owner_handover() if mine else False,
            'can_edit': self.env.user.has_group('event.group_event_manager'),
            'my_segment': self._ilri_my_segment(),
            'options': self._ilri_rundown_options(),
            'displays': self.env['ilri.screen.display']._ilri_count(self),
            'screen': dict(screen, started=False, live=screen['kind'] != 'blank',
                           label=self._ilri_screen_label(screen),
                           interrupted=screen['kind'] not in ('idle', 'scene')),
            'item': item,
            'queue': self._ilri_present_queue(),
            'tiles': event._ilri_scene_tiles(screen, now),
            'rotation': {'auto': event.ilri_screen_auto, 'paused': event.ilri_screen_paused,
                         'interval': event.ilri_screen_interval, 'scenes': event._ilri_rotation(),
                         'next': event._ilri_next_scene(screen),
                         'resume': self._ilri_screen_label(self._ilri_screen_parse(event.ilri_screen_resume))
                         if event.ilri_screen_resume else ''},
            'announce': {'title': event.ilri_screen_announce_title or '', 'line': event.ilri_screen_announce_line or ''},
            'calm': event.ilri_screen_calm,
            'approvals': event._ilri_approval_queue(),
            'seq': event.ilri_screen_seq,
        })

    def _ilri_screen_label(self, screen):
        if screen['kind'] == 'idle':
            return _("Home screen")
        if screen['kind'] == 'blank':
            return _("Blank")
        if screen['kind'] == 'scene':
            return self._ilri_scene_label(screen['scene'])
        if screen['kind'] == 'announce':
            return _("Announcement · %s", self.sudo().ilri_screen_announce_title or '')
        if screen['kind'] == 'service':
            labels = {(step, ref): label for step, ref, label in self._ilri_service_steps()}
            return _("Long service · %s", labels.get((screen['step'], screen['id']), screen['step']))
        Model = self.env['event.raffle' if screen['kind'] == 'raffle' else 'event.vote.category'].sudo()
        record = Model.browse(screen['id']).exists()
        steps = dict(RAFFLE_STEPS if screen['kind'] == 'raffle' else VOTE_STEPS + [('live', 'Live results')])
        return '%s · %s' % (record.name if record else '?', _(steps.get(screen['step'], screen['step'] or '')))

    def _ilri_present_queue(self):
        """Up next: ready raffles with their next prize, open and closed categories, the idle screen."""
        queue = []
        for raffle in self.sudo().ilri_raffle_ids.filtered(lambda r: r.state in ('ready', 'live')):
            prize = raffle._ilri_next_prize()
            if prize:
                queue.append({'kind': 'raffle', 'id': raffle.id, 'name': raffle.name,
                              'detail': _("Next: %s", prize.name), 'action': 'draw', 'label': _("Draw & show")})
        for category in self.sudo().ilri_vote_category_ids:
            phase = category._ilri_phase()
            if phase == 'open':
                queue.append({'kind': 'vote', 'id': category.id, 'name': category.name,
                              'detail': (_("Voting open · 1 vote") if category.vote_count == 1
                                         else _("Voting open · %s votes", category.vote_count)),
                              'action': 'live', 'label': _("Show live results")})
            elif phase in ('closed', 'presented'):
                queue.append({'kind': 'vote', 'id': category.id, 'name': category.name,
                              'detail': _("Presented") if phase == 'presented' else _("Voting closed"),
                              'action': 'present', 'label': _("Present")})
        for poll in self.sudo().ilri_poll_ids:
            if poll.state == 'draft' and len(poll.option_ids) >= 2:
                queue.append({'kind': 'poll', 'id': poll.id, 'name': poll.question, 'detail': _("Poll · draft"),
                              'action': 'poll_open', 'label': _("Open & show")})
            elif poll.state == 'open':
                queue.append({'kind': 'poll', 'id': poll.id, 'name': poll.question,
                              'detail': _("Poll open · %s answers", poll.answer_count),
                              'action': 'poll_show', 'label': _("Show"), 'action2': 'poll_close',
                              'label2': _("Stop answers")})
        programme = self.sudo()._ilri_scene_programme(fields.Datetime.now())
        upcoming = programme['next'][:1]
        if upcoming:
            queue.append({'kind': 'scene', 'id': 'programme', 'name': upcoming[0]['title'],
                          'detail': _("Programme · %s", upcoming[0]['time']), 'action': 'show', 'label': _("Show")})
        service = self._ilri_service_steps()
        if len(service) > 1:
            honorees = len([s for s in service if s[0] == 'honoree'])
            queue.append({'kind': 'service', 'id': 0, 'name': _("Long service awards"),
                          'detail': _("%s honorees", honorees), 'action': 'present', 'label': _("Present")})
        queue.append({'kind': 'idle', 'id': False, 'name': _("Home screen"), 'detail': _("Theme, date, time, venue"),
                      'action': 'idle', 'label': _("Show")})
        return queue

    # ------------------------------------------------------------ big screen payload

    def _ilri_screen_payload(self):
        """Everything the big screen shows, for its poll. Public (display key): names, ticket numbers and
        what the current step reveals, nothing more."""
        self.ensure_one()
        event = self.sudo()
        home = event._ilri_home_values()
        now = fields.Datetime.now()
        screen = event._ilri_screen_now(now)
        data = {
            'seq': event.ilri_screen_seq, 'kind': screen['kind'], 'live': False, 'scene': screen['scene'],
            'calm': event.ilri_screen_calm,
            'label': event._ilri_screen_label(screen),
            'motto': ' '.join(home['theme_lines']) if event.ilri_theme else _('One ILRI, Many Cultures!'),
            'idle': {'year': home['year'], 'theme_lines': home['theme_lines'] if event.ilri_theme
                     else [_('One ILRI,'), _('Many Cultures!')],
                     'date': home['date'], 'time': home['time'], 'venue': home['venue']},
        }
        data['countdown'] = event._ilri_voting_countdown(now)
        # no presenter has started yet (the rotation's clock is not running): "Waiting for the presenter…"
        data['waiting'] = screen['kind'] == 'idle' and not event.ilri_screen_anchor
        if screen['kind'] == 'scene':
            data[screen['scene']] = event._ilri_scene_data(screen['scene'], now)
        elif screen['kind'] == 'announce':
            title, accent = split_words(event.ilri_screen_announce_title or '')
            data['announce'] = {'title': title, 'accent': accent, 'line': event.ilri_screen_announce_line or ''}
        elif screen['kind'] == 'raffle':
            raffle = self.env['event.raffle'].sudo().browse(screen['id']).exists()
            if raffle and raffle.event_id == event:
                data['raffle'] = event._ilri_screen_raffle(raffle, screen)
            else:
                data['kind'] = 'idle'
        elif screen['kind'] == 'service':
            data['service'] = event._ilri_screen_service(screen)
        elif screen['kind'] == 'vote':
            category = self.env['event.vote.category'].sudo().browse(screen['id']).exists()
            if category and category.event_id == event:
                data['vote'] = event._ilri_screen_vote(category, screen['step'], now)
                data['live'] = screen['step'] == 'live' and data['vote']['phase'] == 'open'
            else:
                data['kind'] = 'idle'
        return data

    def _ilri_voting_countdown(self, now):
        """'Voting opens in 12 min' over the rotation: the next scheduled category opening within 6 hours."""
        categories = self.ilri_vote_category_ids
        upcoming = categories.filtered(lambda c: c._ilri_phase(now) == 'draft' and c.opens_at and
                                       now < c.opens_at <= now + timedelta(hours=6)).sorted('opens_at')[:1]
        if not upcoming:
            return False
        return {'name': upcoming.name, 'seconds': int((upcoming.opens_at - now).total_seconds()),
                'at': upcoming._ilri_local(upcoming.opens_at)}

    def _ilri_screen_raffle(self, raffle, screen):
        prizes = raffle.prize_ids.sorted(lambda p: (p.sequence, p.id))
        draw = self.env['event.raffle.draw'].sudo().browse(screen['draw'] or []).exists()
        if draw and draw.raffle_id != raffle:
            draw = draw.browse()
        prize = draw.prize_id if draw else raffle._ilri_next_prize()
        index = list(prizes).index(prize) + 1 if prize in prizes else len(prizes)
        data = {'id': raffle.id, 'name': raffle.name, 'step': screen['step'], 'prize_index': index,
                'prize_count': len(prizes), 'prize': prize.name or '', 'draw': False, 'names': []}
        if screen['step'] in ('draw', 'winner') and draw:
            winner = draw.registration_id
            first, last = split_words(winner.name or '')
            data['draw'] = {'id': draw.id, 'name': winner.name or '', 'first': first, 'last': last,
                            'ticket': '%04d' % winner.id, 'redraw': bool(draw.redraw_of_id),
                            'absent': draw.state == 'absent', 'department': winner.department or '',
                            'prize': draw.prize_name or '',
                            'photo': self._ilri_photo_of(winner) if screen['step'] == 'winner' else False}
            if screen['step'] == 'draw':
                pool = raffle._ilri_pool()
                sample = secrets.SystemRandom().sample(list(pool), min(len(pool), 30)) if pool else []
                data['names'] = [r.name for r in sample if r.name]
        return data

    def _ilri_nominee_picture(self, registration, category, line=None):
        """(photo, crop) of a nominee on the big screen: the uploaded nominee photo with its crop; else,
        with "Show nominee photos", their approved shared photo marked as profile, then their contact
        picture; else (False, False): the initials monogram."""
        if line is None:
            line = category._ilri_nominee_lines().get(registration.id)
        if line and line.sudo().photo_unique:
            return 'nominee/%s/%s' % (line.id, line.photo_unique), line._ilri_crop()
        if category.show_photos:
            photo = self._ilri_photo_of(registration, profile_only=True)
            if photo:
                return photo, False
        return False, False

    def _ilri_rows_with_photos(self, category, rows):
        lines = category._ilri_nominee_lines()
        Registration = self.env['event.registration'].sudo()
        for row in rows:
            photo, crop = self._ilri_nominee_picture(Registration.browse(row['id']), category, lines.get(row['id'], False))
            row.update(photo=photo, crop=crop)
        return rows

    def _ilri_person_card(self, registration, category, number=0, lines=None):
        first, last = split_words(registration.name or '')
        line = (lines if lines is not None else category._ilri_nominee_lines()).get(registration.id)
        photo, crop = self._ilri_nominee_picture(registration, category, line or False)
        return {'id': registration.id, 'name': registration.name or '', 'first': first, 'last': last,
                'department': registration.department or '', 'photo': photo, 'crop': crop,
                'number': number, 'blurb': (line.blurb or '') if line else ''}

    def _ilri_screen_vote(self, category, step, now):
        phase = category._ilri_phase(now)
        words = (category.name or '').split(' ', 1)
        data = {
            'id': category.id, 'step': step, 'name': category.name or '', 'title': words[0],
            'accent': words[1] if len(words) > 1 else '', 'phase': phase,
            'total': category.vote_count if step in ('live', 'results') else False,
            'turnout': False, 'hidden': False,
            'closes': category._ilri_local(category.closes_at),
            'updated': format_datetime(self.env, now, tz=self._ilri_tz(), dt_format='HH:mm'),
            'rows': [], 'finalists': [], 'place': False, 'podium': [],
        }
        if step == 'live':
            # standings only while voting is open: once closed, the presenter reveals them
            if category.hide_live_results:
                eligible = category._ilri_eligible_voters()
                data.update(hidden=True, turnout=round(100 * category.vote_count / eligible) if eligible else 0)
            elif phase == 'open':
                data['rows'] = self._ilri_rows_with_photos(category, category._ilri_results()['rows'][:6])
        elif step in ('finalists', 'spotlight'):
            lines = category._ilri_nominee_lines()
            data['finalists'] = [self._ilri_person_card(r, category, i + 1, lines)
                                 for i, r in enumerate(category._ilri_finalists())]
            screen = self._ilri_screen_parse()
            draw = screen['draw'] if screen['kind'] == 'vote' and screen['id'] == category.id else 0
            data['timing'] = self._ilri_vote_timing(category, step, draw)
        elif step in PLACE_INDEX:
            results = category._ilri_results()
            voted = [row for row in results['rows'] if row['votes']]
            lines = category._ilri_nominee_lines()
            data['places'] = min(3, len(voted))
            # the podium: the places revealed so far (3rd, then 2nd, then the winner), never one ahead
            for place_step in ('third', 'second', 'winner'):
                position = PLACE_INDEX[place_step]
                if len(voted) > position and position >= PLACE_INDEX[step]:
                    row = voted[position]
                    registration = self.env['event.registration'].sudo().browse(row['id'])
                    winner = place_step == 'winner'
                    card = dict(self._ilri_person_card(registration, category, lines=lines), ticket=row['ticket'],
                                place=position + 1, pct=False, new=place_step == step)
                    if winner:     # scores only with the winner
                        card.update(pct=row['pct'], votes=results['total'], nominees=len(category._ilri_nominees()))
                    data['podium'].append(card)
                    if place_step == step:
                        data['place'] = card
        elif step == 'results':
            data['rows'] = self._ilri_rows_with_photos(category, category._ilri_results()['rows'][:6])
            data['presented'] = True
        return data
