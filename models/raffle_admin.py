"""Server side of the "Raffles & voting" page (client action ilri_raffles) and of the big screen.

Everyone with Events access reads the page; only event managers change anything.
"""
import secrets
from datetime import datetime

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import format_datetime

from .raffle import POOL_MODES

POOL_FIELDS = ('pool_mode', 'pool_domain', 'must_be_checked_in', 'exclude_previous_winners', 'include_comps')
VOTE_FIELDS = ('name', 'description', 'nominee_mode', 'allow_self_vote', 'show_live_results', 'results_visible_to')


class EventEvent(models.Model):
    _inherit = 'event.event'

    ilri_raffle_ids = fields.One2many('event.raffle', 'event_id', 'Raffles')
    ilri_vote_category_ids = fields.One2many('event.vote.category', 'event_id', 'Vote Categories')
    ilri_vote_require_checkin = fields.Boolean('Must be checked in to vote', default=True)
    ilri_vote_allow_comps = fields.Boolean('Comps can vote', default=True)
    # big screen: what it shows (idle | raffle:<id> | vote:<id>), a counter bumped on every change so the
    # screen replays the reveal, and the secret in its URL (no sign-in on the venue PC)
    ilri_screen_state = fields.Char('Big Screen', default='idle', copy=False)
    ilri_screen_seq = fields.Integer('Big Screen Change', default=0, copy=False)
    ilri_screen_token = fields.Char('Big Screen Key', copy=False, groups='event.group_event_user')

    # ------------------------------------------------------------ helpers

    def _ilri_screen_key(self):
        self.ensure_one()
        if not self.sudo().ilri_screen_token:
            self.sudo().ilri_screen_token = secrets.token_urlsafe(24)
        return self.sudo().ilri_screen_token

    def _ilri_screen_url(self):
        self.ensure_one()
        return '/event/%s/screen?key=%s' % (self.env['ir.http']._slug(self), self._ilri_screen_key())

    def _ilri_screen_bump(self, record=None):
        """A raffle drew, redrew or reset: the screen replays when it shows that raffle."""
        for event in self.sudo():
            if record is None or event.ilri_screen_state == '%s:%s' % (
                    'raffle' if record._name == 'event.raffle' else 'vote', record.id):
                event.ilri_screen_seq += 1

    def _ilri_from_local(self, value):
        """'YYYY-MM-DDTHH:MM' in the event's time zone to a UTC datetime (empty: False)."""
        if not value:
            return False
        try:
            local = datetime.strptime(value[:16], '%Y-%m-%dT%H:%M')
        except ValueError:
            raise UserError(_("Use a date and time like 2026-12-12 18:30."))
        tz = pytz.timezone(self.date_tz or 'UTC')
        return tz.localize(local).astimezone(pytz.utc).replace(tzinfo=None)

    @staticmethod
    def _ilri_person(registration):
        return {'id': registration.id, 'name': registration.name or '', 'ticket': '%04d' % registration.id,
                'checked_in': registration.state == 'done', 'comp': registration.is_comp}

    # ------------------------------------------------------------ load

    @api.model
    def ilri_raffles_load(self, event_id=None):
        if not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can open raffles and voting."))
        selector = self.ilri_dashboard_events()
        event = self.browse(event_id or selector['default_id'] or []).exists()
        data = {'events': selector['events'], 'event': False,
                'can_edit': self.env.user.has_group('event.group_event_manager'),
                'pool_modes': POOL_MODES}
        if not event:
            return data
        Registration = self.env['event.registration'].sudo()
        data.update({
            'event': {
                'id': event.id, 'name': event.name, 'caption': event._ilri_caption(),
                'checked_in': Registration.search_count([('event_id', '=', event.id), ('state', '=', 'done')]),
                'registered': Registration.search_count([('event_id', '=', event.id), ('state', 'in', ('open', 'done'))]),
                'screen_url': event._ilri_screen_url(),
                'screen_state': event.ilri_screen_state or 'idle',
                'vote_require_checkin': event.ilri_vote_require_checkin,
                'vote_allow_comps': event.ilri_vote_allow_comps,
            },
            'raffles': [event._ilri_raffle_data(raffle) for raffle in event.ilri_raffle_ids],
            'votes': [event._ilri_vote_data(category) for category in event.ilri_vote_category_ids],
        })
        return data

    def _ilri_raffle_data(self, raffle):
        raffle = raffle.sudo()
        pool = raffle._ilri_pool()
        winners = {d.prize_id.id: d for d in raffle.draw_ids.filtered(lambda d: d.state == 'winner')}
        modes = dict(POOL_MODES)
        return {
            'id': raffle.id, 'name': raffle.name, 'state': raffle.state,
            'pool_mode': raffle.pool_mode, 'pool_mode_label': modes[raffle.pool_mode],
            'pool_domain': raffle.pool_domain or '[]', 'must_be_checked_in': raffle.must_be_checked_in,
            'exclude_previous_winners': raffle.exclude_previous_winners, 'include_comps': raffle.include_comps,
            'selected': [self._ilri_person(r) for r in raffle.selected_registration_ids],
            'pool_count': len(pool), 'prize_count': raffle.prize_count, 'drawn_count': raffle.drawn_count,
            'prizes': [{
                'id': prize.id, 'name': prize.name,
                'winner': dict(self._ilri_person(winners[prize.id].registration_id), draw_id=winners[prize.id].id)
                if prize.id in winners else False,
            } for prize in raffle.prize_ids],
            'log': [{
                'id': draw.id, 'time': format_datetime(self.env, draw.drawn_at, tz=self.date_tz or 'UTC',
                                                       dt_format='HH:mm:ss'),
                'prize': draw.prize_name or '', 'name': draw.registration_id.name or '',
                'ticket': '%04d' % draw.registration_id.id, 'state': draw.state, 'by': draw.drawn_by.name or '',
                'note': draw.note or '',
            } for draw in raffle.draw_ids.sorted('id', reverse=True)],
            'on_screen': self.ilri_screen_state == 'raffle:%s' % raffle.id,
        }

    def _ilri_vote_data(self, category):
        category = category.sudo()
        phase = category._ilri_phase()
        eligible = category._ilri_eligible_voters()
        votes = category.vote_count
        results = category._ilri_results()
        return {
            'id': category.id, 'name': category.name, 'description': category.description or '',
            'state': category.state, 'phase': phase,
            'opens_at': category._ilri_to_local_input(category.opens_at),
            'closes_at': category._ilri_to_local_input(category.closes_at),
            'opens_label': category._ilri_local(category.opens_at, 'EEE d MMM, HH:mm'),
            'closes_label': category._ilri_local(category.closes_at, 'EEE d MMM, HH:mm'),
            'nominee_mode': category.nominee_mode,
            'nominees': [self._ilri_person(r) for r in category.nominee_ids],
            'allow_self_vote': category.allow_self_vote, 'show_live_results': category.show_live_results,
            'results_visible_to': category.results_visible_to,
            'vote_count': votes, 'eligible': eligible, 'turnout': round(100 * votes / eligible) if eligible else 0,
            'results': results['rows'][:5],
            'on_screen': self.ilri_screen_state == 'vote:%s' % category.id,
        }

    # ------------------------------------------------------------ raffles

    def _ilri_raffle(self, raffle_id):
        raffle = self.env['event.raffle'].browse(raffle_id).exists()
        if not raffle or raffle.event_id != self:
            raise UserError(_("This raffle belongs to another event."))
        return raffle

    def ilri_raffle_save(self, raffle_id, values):
        """Create or update a raffle from the editor: name, prizes (names), pool settings, state."""
        self.ensure_one()
        self._ilri_check_manager()
        vals = {key: values[key] for key in POOL_FIELDS if key in values}
        if 'name' in values:
            vals['name'] = (values['name'] or '').strip()
            if not vals['name']:
                raise UserError(_("Give the raffle a name."))
        if vals.get('pool_mode') == 'filter' or 'pool_domain' in vals:
            if self.env['event.raffle']._ilri_parse_domain(vals.get('pool_domain', '[]')) is None:
                raise UserError(_("The filter is not valid."))
        if 'selected_ids' in values:
            ids = self.env['event.registration'].sudo().search(
                [('id', 'in', values['selected_ids']), ('event_id', '=', self.id)]).ids
            vals['selected_registration_ids'] = [(6, 0, ids)]
        if values.get('state') in ('draft', 'ready'):
            vals['state'] = values['state']
        if raffle_id:
            raffle = self._ilri_raffle(raffle_id)
            if raffle.state in ('live', 'done') and vals.get('state') == 'draft':
                vals.pop('state')
            raffle.write(vals)
        else:
            vals.setdefault('name', _("Raffle"))
            vals['sequence'] = len(self.ilri_raffle_ids) + 1
            raffle = self.env['event.raffle'].create(dict(vals, event_id=self.id))
        if 'prizes' in values:
            raffle._ilri_set_prizes(values['prizes'])
        elif not raffle.prize_ids:
            raffle._ilri_set_prizes([''])
        return dict(self.ilri_raffles_load(self.id), saved_id=raffle.id)

    def ilri_raffle_pool_count(self, raffle_id, values):
        """Pool size for the editor's unsaved settings ("Pool: 214 eligible")."""
        self.ensure_one()
        params = {key: values[key] for key in POOL_FIELDS if key in values}
        if 'selected_ids' in values:
            params['selected_ids'] = values['selected_ids']
        if raffle_id:
            return len(self._ilri_raffle(raffle_id).sudo()._ilri_pool(params))
        defaults = {'pool_mode': 'all_checked_in', 'selected_ids': [], 'pool_domain': '[]',
                    'must_be_checked_in': True, 'exclude_previous_winners': True, 'include_comps': False}
        return len(self.env['event.raffle'].sudo()._ilri_pool_search(
            self, dict(defaults, **params), self.env['event.raffle.draw']))

    def ilri_raffle_action(self, raffle_id, action, confirmation=None):
        self.ensure_one()
        self._ilri_check_manager()
        raffle = self._ilri_raffle(raffle_id)
        if action == 'draw':
            raffle.action_draw_next()
        elif action == 'redraw':
            raffle.action_redraw()
        elif action == 'reset':
            raffle.action_reset(confirmation)
        elif action == 'ready':
            raffle.write({'state': 'ready'})
        elif action == 'delete':
            raffle.unlink()
            if self.ilri_screen_state == 'raffle:%s' % raffle_id:
                self.sudo().ilri_screen_state = 'idle'
        else:
            raise UserError(_("Unknown action."))
        return self.ilri_raffles_load(self.id)

    def ilri_attendee_search(self, search='', limit=40):
        """Attendees for the pickers (selected pool, nominees): confirmed ones of this event."""
        self.ensure_one()
        if not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can search attendees."))
        domain = [('event_id', '=', self.id), ('state', 'in', ('open', 'done'))]
        search = (search or '').strip()
        if search:
            domain += ['|', '|', ('name', 'ilike', search), ('email', 'ilike', search),
                       ('id', '=', int(search.lstrip('0') or 0) if search.isdigit() else 0)]
        Registration = self.env['event.registration'].sudo()
        return {'count': Registration.search_count(domain),
                'rows': [self._ilri_person(r) for r in Registration.search(domain, limit=limit, order='name')]}

    # ------------------------------------------------------------ voting

    def _ilri_category(self, category_id):
        category = self.env['event.vote.category'].browse(category_id).exists()
        if not category or category.event_id != self:
            raise UserError(_("This category belongs to another event."))
        return category

    def ilri_vote_save(self, category_id, values):
        self.ensure_one()
        self._ilri_check_manager()
        vals = {key: values[key] for key in VOTE_FIELDS if key in values}
        if 'name' in vals:
            vals['name'] = (vals['name'] or '').strip()
            if not vals['name']:
                raise UserError(_("Give the category a name."))
        for key in ('opens_at', 'closes_at'):
            if key in values:
                vals[key] = self._ilri_from_local(values[key])
        opens, closes = vals.get('opens_at'), vals.get('closes_at')
        if opens and closes and closes <= opens:
            raise UserError(_("Voting must close after it opens."))
        if 'nominee_ids' in values:
            ids = self.env['event.registration'].sudo().search(
                [('id', 'in', values['nominee_ids']), ('event_id', '=', self.id)]).ids
            vals['nominee_ids'] = [(6, 0, ids)]
        if category_id:
            self._ilri_category(category_id).write(vals)
            saved = category_id
        else:
            vals.setdefault('name', _("Category"))
            vals['sequence'] = len(self.ilri_vote_category_ids) + 1
            saved = self.env['event.vote.category'].create(dict(vals, event_id=self.id)).id
        return dict(self.ilri_raffles_load(self.id), saved_id=saved)

    def ilri_vote_action(self, category_id, action):
        self.ensure_one()
        self._ilri_check_manager()
        category = self._ilri_category(category_id)
        if action == 'open':
            category.action_open()
        elif action == 'close':
            category.action_close()
        elif action == 'publish':
            category.action_publish()
        elif action == 'delete':
            category.unlink()
            if self.ilri_screen_state == 'vote:%s' % category_id:
                self.sudo().ilri_screen_state = 'idle'
        else:
            raise UserError(_("Unknown action."))
        self._ilri_screen_bump(category if action != 'delete' else None)
        return self.ilri_raffles_load(self.id)

    def ilri_vote_settings(self, values):
        self.ensure_one()
        self._ilri_check_manager()
        self.write({key: bool(values[key]) for key in ('ilri_vote_require_checkin', 'ilri_vote_allow_comps')
                    if key in values})
        return self.ilri_raffles_load(self.id)

    # ------------------------------------------------------------ big screen

    def ilri_screen_show(self, state):
        """What the big screen shows: 'idle', 'raffle:<id>' or 'vote:<id>'."""
        self.ensure_one()
        self._ilri_check_manager()
        kind, _sep, record_id = (state or 'idle').partition(':')
        if kind == 'raffle':
            self._ilri_raffle(int(record_id))
        elif kind == 'vote':
            self._ilri_category(int(record_id))
        elif kind != 'idle':
            raise UserError(_("Unknown screen."))
        self.sudo().write({'ilri_screen_state': state if kind != 'idle' else 'idle',
                           'ilri_screen_seq': self.sudo().ilri_screen_seq + 1})
        return self.ilri_raffles_load(self.id)

    def ilri_screen_new_key(self):
        """A new big screen link: the old one stops working."""
        self.ensure_one()
        self._ilri_check_manager()
        self.sudo().ilri_screen_token = secrets.token_urlsafe(24)
        return self.ilri_raffles_load(self.id)

    def _ilri_screen_payload(self):
        """Everything the big screen shows, for its 2-second poll. Public (display key), so names and
        ticket numbers only."""
        self.ensure_one()
        event = self.sudo()
        home = event._ilri_home_values()
        now = fields.Datetime.now()
        data = {
            'seq': event.ilri_screen_seq, 'kind': 'idle', 'live': False,
            'motto': ' '.join(home['theme_lines']) if event.ilri_theme else _('One ILRI, Many Cultures!'),
            'idle': {'year': home['year'], 'theme_lines': home['theme_lines'] if event.ilri_theme
                     else [_('One ILRI,'), _('Many Cultures!')],
                     'date': home['date'], 'time': home['time'], 'venue': home['venue']},
        }
        kind, _sep, record_id = (event.ilri_screen_state or 'idle').partition(':')
        if kind == 'raffle':
            raffle = self.env['event.raffle'].sudo().browse(int(record_id)).exists()
            if raffle and raffle.event_id == event:
                data.update(kind='raffle', raffle=event._ilri_screen_raffle(raffle))
        elif kind == 'vote':
            category = self.env['event.vote.category'].sudo().browse(int(record_id)).exists()
            if category and category.event_id == event:
                data.update(kind='vote', vote=event._ilri_screen_vote(category, now))
                data['live'] = data['vote']['show'] and data['vote']['phase'] == 'open'
        return data

    def _ilri_screen_raffle(self, raffle):
        prizes = raffle.prize_ids.sorted(lambda p: (p.sequence, p.id))
        draw = raffle.draw_ids.filtered(lambda d: d.state == 'winner').sorted('id')[-1:]
        prize = draw.prize_id if draw else raffle._ilri_next_prize()
        index = list(prizes).index(prize) + 1 if prize in prizes else len(prizes)
        pool = raffle._ilri_pool()
        sample = secrets.SystemRandom().sample(list(pool), min(len(pool), 30)) if pool else []
        return {
            'id': raffle.id, 'name': raffle.name, 'prize_index': index, 'prize_count': len(prizes),
            'prize': prize.name or '',
            'draw': {'id': draw.id, 'name': draw.registration_id.name or '',
                     'ticket': '%04d' % draw.registration_id.id, 'redraw': bool(draw.redraw_of_id)} if draw else False,
            'names': [r.name for r in sample if r.name],
        }

    def _ilri_screen_vote(self, category, now):
        phase = category._ilri_phase(now)
        show = phase == 'published' or (category.show_live_results and phase in ('open', 'closed'))
        results = category._ilri_results() if show else {'total': category.vote_count, 'rows': []}
        words = (category.name or '').split(' ', 1)
        return {
            'id': category.id, 'title': words[0], 'accent': words[1] if len(words) > 1 else '',
            'phase': phase, 'show': show, 'published': phase == 'published',
            'total': results['total'] if show else category.vote_count,
            'rows': results['rows'][:6],
            'closes': category._ilri_local(category.closes_at),
            'updated': format_datetime(self.env, now, tz=self.date_tz or 'UTC', dt_format='HH:mm'),
        }
