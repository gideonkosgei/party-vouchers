"""The presenter (/event/<slug>/present) and what the big screen shows.

The big screen shows exactly one thing, stored on the event as ilri_screen_state:

    idle                              the event details (theme, date, time, venue)
    blank                             logo and sand band only
    raffle:<id>:<step>:<draw id>      step: title, draw (shuffle, then the stored winner), winner
    vote:<id>:<step>                  step: live, title, finalists, third, second, winner, results

The screen's payload is built from the step: a step only sends what it reveals, so the winner of a
category never reaches the screen (or its network traffic) before the "Reveal winner" step.
One manager controls the presenter at a time; another one takes control explicitly.
"""
import base64
import secrets
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import format_datetime

VOTE_STEPS = [
    ('title', 'Title card'),
    ('finalists', 'Show finalists'),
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
CONTROL_TIMEOUT = 30      # seconds without a presenter poll: control is free again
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

    # ------------------------------------------------------------ screen state

    def _ilri_screen_parse(self, state=None):
        """{'kind', 'id', 'step', 'draw'} of a screen state ('raffle:<id>' alone: the raffle's latest)."""
        parts = (state if state is not None else (self.ilri_screen_state or 'idle')).split(':')
        kind = parts[0] if parts[0] in ('idle', 'blank', 'raffle', 'vote') else 'idle'
        if kind in ('idle', 'blank'):
            return {'kind': kind, 'id': False, 'step': False, 'draw': False}
        record_id = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        if kind == 'raffle':
            step = parts[2] if len(parts) > 2 and parts[2] in ('title', 'draw', 'winner') else 'winner'
            draw = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
            if len(parts) <= 2:
                raffle = self.env['event.raffle'].sudo().browse(record_id).exists()
                latest = raffle.draw_ids.filtered(lambda d: d.state == 'winner').sorted('id')[-1:] if raffle else False
                step, draw = ('winner', latest.id) if latest else ('title', 0)
            return {'kind': kind, 'id': record_id, 'step': step, 'draw': draw}
        steps = dict(VOTE_STEPS, live='live')
        step = parts[2] if len(parts) > 2 and parts[2] in steps else 'live'
        return {'kind': kind, 'id': record_id, 'step': step, 'draw': False}

    @staticmethod
    def _ilri_screen_format(kind, record_id=False, step=False, draw=False):
        if kind in ('idle', 'blank'):
            return kind
        if kind == 'raffle':
            return 'raffle:%s:%s:%s' % (record_id, step, draw or 0)
        return 'vote:%s:%s' % (record_id, step)

    def _ilri_screen_set(self, kind, record_id=False, step=False, draw=False):
        self.ensure_one()
        self.sudo().write({'ilri_screen_state': self._ilri_screen_format(kind, record_id, step, draw),
                           'ilri_screen_seq': self.sudo().ilri_screen_seq + 1})

    def _ilri_screen_raffle_drawn(self, raffle, draw):
        """A draw (from the presenter or the admin card) on the raffle the screen shows: the screen plays it."""
        for event in self.sudo():
            parsed = event._ilri_screen_parse()
            if parsed['kind'] == 'raffle' and parsed['id'] == raffle.id:
                event._ilri_screen_set('raffle', raffle.id, 'draw', draw.id)

    # ------------------------------------------------------------ control

    def _ilri_presenter_holder(self):
        """The manager presenting right now (polled in the last 30 s), or an empty recordset."""
        self.ensure_one()
        event = self.sudo()
        if event.ilri_presenter_id and event.ilri_presenter_seen and \
                event.ilri_presenter_seen >= fields.Datetime.now() - timedelta(seconds=CONTROL_TIMEOUT):
            return event.ilri_presenter_id
        return self.env['res.users']

    def _ilri_presenter_touch(self, take=False):
        """Keep control (heartbeat), take it when it is free, or take it over when take=True. Returns
        whether the current user controls the presenter."""
        self.ensure_one()
        self._ilri_check_manager()
        holder = self._ilri_presenter_holder()
        user = self.env.user
        if holder and holder != user and not take:
            return False
        now = fields.Datetime.now()
        event = self.sudo()
        if event.ilri_presenter_id != user or not event.ilri_presenter_seen or \
                event.ilri_presenter_seen < now - timedelta(seconds=5):
            event.write({'ilri_presenter_id': user.id, 'ilri_presenter_seen': now})
        return True

    def _ilri_presenter_require(self):
        if not self._ilri_presenter_touch():
            raise UserError(_("%s is presenting. Take control first.", self._ilri_presenter_holder().name))

    # ------------------------------------------------------------ steps

    def _ilri_vote_steps(self, category):
        """The reveal steps that apply to this category (no 3rd place with two nominees voted for...)."""
        voted = [row for row in category._ilri_results()['rows'] if row['votes']]
        steps = []
        for key, label in VOTE_STEPS:
            if key == 'finalists' and not category._ilri_finalists():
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

    def ilri_present_action(self, action, kind=None, record_id=None, take=False):
        """next, back, blank, idle, redraw, take, live (vote), present (vote), draw (raffle: draw & show)."""
        self.ensure_one()
        self._ilri_check_manager()
        if action == 'take':
            self._ilri_presenter_touch(take=True)
            return self.ilri_present_state(kind, record_id)
        self._ilri_presenter_require()
        if action == 'blank':
            self._ilri_screen_set('blank')
        elif action == 'idle':
            self._ilri_screen_set('idle')
        elif kind == 'vote':
            self._ilri_present_vote(action, self._ilri_item('vote', record_id))
        elif kind == 'raffle':
            self._ilri_present_raffle(action, self._ilri_item('raffle', record_id).sudo(False))
        else:
            raise UserError(_("Unknown action."))
        return self.ilri_present_state(kind, record_id)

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
        if action == 'present':
            index = 0
        elif action == 'next':
            index = min(index + 1, len(keys) - 1)
        elif action == 'back':
            index = max(index - 1, 0)
        else:
            raise UserError(_("Unknown action."))
        step = keys[index]
        if step in ('winner', 'results'):
            category._ilri_mark_presented()
        self._ilri_screen_set('vote', category.id, step)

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

    def ilri_present_state(self, kind=None, record_id=None):
        """Everything the presenter page shows; also its heartbeat (keeps control)."""
        self.ensure_one()
        self._ilri_check_manager()
        mine = self._ilri_presenter_touch()
        holder = self._ilri_presenter_holder()
        screen = self._ilri_screen_parse()
        if not kind and screen['kind'] in ('raffle', 'vote'):
            kind, record_id = screen['kind'], screen['id']
        item = False
        if kind in ('raffle', 'vote') and record_id:
            try:
                item = self._ilri_item_steps(kind, int(record_id))
            except UserError:
                item = False
        return {
            'control': {'mine': mine, 'holder': holder.name if holder else ''},
            'displays': self.env['ilri.screen.display']._ilri_count(self),
            'screen': dict(screen, live=screen['kind'] not in ('idle', 'blank'), label=self._ilri_screen_label(screen)),
            'item': item,
            'queue': self._ilri_present_queue(),
            'seq': self.sudo().ilri_screen_seq,
        }

    def _ilri_screen_label(self, screen):
        if screen['kind'] == 'idle':
            return _("Event details")
        if screen['kind'] == 'blank':
            return _("Blank")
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
        screen = event._ilri_screen_parse()
        data = {
            'seq': event.ilri_screen_seq, 'kind': screen['kind'], 'live': False,
            'motto': ' '.join(home['theme_lines']) if event.ilri_theme else _('One ILRI, Many Cultures!'),
            'idle': {'year': home['year'], 'theme_lines': home['theme_lines'] if event.ilri_theme
                     else [_('One ILRI,'), _('Many Cultures!')],
                     'date': home['date'], 'time': home['time'], 'venue': home['venue']},
        }
        if screen['kind'] == 'raffle':
            raffle = self.env['event.raffle'].sudo().browse(screen['id']).exists()
            if raffle and raffle.event_id == event:
                data['raffle'] = event._ilri_screen_raffle(raffle, screen)
            else:
                data['kind'] = 'idle'
        elif screen['kind'] == 'vote':
            category = self.env['event.vote.category'].sudo().browse(screen['id']).exists()
            if category and category.event_id == event:
                data['vote'] = event._ilri_screen_vote(category, screen['step'], now)
                data['live'] = screen['step'] == 'live' and data['vote']['phase'] == 'open'
            else:
                data['kind'] = 'idle'
        return data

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
            data['draw'] = {'id': draw.id, 'name': draw.registration_id.name or '',
                            'ticket': '%04d' % draw.registration_id.id, 'redraw': bool(draw.redraw_of_id),
                            'absent': draw.state == 'absent'}
            if screen['step'] == 'draw':
                pool = raffle._ilri_pool()
                sample = secrets.SystemRandom().sample(list(pool), min(len(pool), 30)) if pool else []
                data['names'] = [r.name for r in sample if r.name]
        return data

    def _ilri_person_card(self, registration, category):
        card = {'id': registration.id, 'name': registration.name or '', 'photo': False}
        image = category.show_photos and registration.partner_id.image_128
        if image:
            card['photo'] = 'data:image/png;base64,%s' % (
                image.decode() if isinstance(image, bytes) else image)
        return card

    def _ilri_screen_vote(self, category, step, now):
        phase = category._ilri_phase(now)
        words = (category.name or '').split(' ', 1)
        data = {
            'id': category.id, 'step': step, 'name': category.name or '', 'title': words[0],
            'accent': words[1] if len(words) > 1 else '', 'phase': phase,
            'total': category.vote_count if step in ('live', 'results') else False,
            'closes': category._ilri_local(category.closes_at),
            'updated': format_datetime(self.env, now, tz=self.date_tz or 'UTC', dt_format='HH:mm'),
            'rows': [], 'finalists': [], 'place': False,
        }
        if step == 'live':
            # standings only while voting is open: once closed, the presenter reveals them
            if phase == 'open':
                data['rows'] = category._ilri_results()['rows'][:6]
        elif step == 'finalists':
            data['finalists'] = [self._ilri_person_card(r, category) for r in category._ilri_finalists()]
        elif step in PLACE_INDEX:
            results = category._ilri_results()
            voted = [row for row in results['rows'] if row['votes']]
            if len(voted) > PLACE_INDEX[step]:
                row = voted[PLACE_INDEX[step]]
                registration = self.env['event.registration'].sudo().browse(row['id'])
                data['place'] = dict(self._ilri_person_card(registration, category), ticket=row['ticket'],
                                     pct=row['pct'] if step == 'winner' else False)
        elif step == 'results':
            data['rows'] = category._ilri_results()['rows'][:6]
            data['presented'] = True
        return data
