"""Voting: attendees vote with the admission QR on their ticket (/vote/<token>), one vote per category.

The voter is identified only by the token. Every attempt is logged (event.vote.log), refused ones too.
"""
from datetime import timedelta

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import format_datetime

REFUSALS = {
    'bad_token': "This ticket code is not valid.",
    'not_eligible': "Your ticket cannot vote.",
    'not_checked_in': "Check in at the gate to vote.",
    'comp': "Complimentary tickets cannot vote.",
    'not_open': "Voting for this category is not open.",
    'closed': "Voting for this category is closed.",
    'bad_nominee': "This person is not a nominee in this category.",
    'self_vote': "You can't vote for yourself.",
    'already_voted': "You already voted in this category.",
    'rate_limited': "Too many attempts. Wait a minute.",
}


class EventVoteCategory(models.Model):
    _name = 'event.vote.category'
    _description = 'Vote Category'
    _order = 'sequence, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    name = fields.Char('Category', required=True, help="e.g. Best dressed")
    description = fields.Char('Description')
    sequence = fields.Integer(default=10)
    # draft (set up) -> open -> closed -> presented (the winner was revealed on the big screen)
    state = fields.Selection([('draft', 'Set up'), ('open', 'Open'), ('closed', 'Closed'), ('presented', 'Presented')],
                             default='draft', required=True, index=True)
    opens_at = fields.Datetime('Opens At', help="Voting opens by itself at this time (a cron checks every minute).")
    closes_at = fields.Datetime('Closes At', help="Voting closes by itself at this time. Empty: until closed.")
    nominee_mode = fields.Selection([('selected', 'Picked attendees'), ('any_attendee', 'Open to everyone')],
                                    default='selected', required=True)
    nominee_ids = fields.Many2many('event.registration', 'event_vote_category_nominee_rel', 'category_id',
                                   'registration_id', 'Nominees')
    nominees_checked_in = fields.Boolean('Nominees must be checked in', default=True)
    allow_self_vote = fields.Boolean('Allow voting for yourself', default=False)
    show_photos = fields.Boolean('Show nominee photos', default=False,
                                 help="The attendee's contact picture when there is one, else initials.")
    finalist_count = fields.Integer('Finalists', default=5,
                                    help="Open to everyone: the top N by votes are presented as finalists (0: none).")
    results_visible_to = fields.Selection([
        ('big_screen_only', 'Big screen only'),
        ('attendees_after_close', 'Attendees too, once presented'),
    ], default='big_screen_only', required=True)
    vote_ids = fields.One2many('event.vote', 'category_id', 'Votes')
    vote_count = fields.Integer('Votes', compute='_compute_vote_count')

    @api.depends('vote_ids')
    def _compute_vote_count(self):
        counts = dict(self.env['event.vote'].sudo()._read_group(
            [('category_id', 'in', self.ids)], ['category_id'], ['__count']))
        for category in self:
            category.vote_count = counts.get(category, 0)

    def _check_manager(self):
        if not self.env.su and not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can change voting."))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_manager()
        return super().create(vals_list)

    def write(self, vals):
        self._check_manager()
        if {'nominee_ids', 'nominee_mode'} & set(vals) and not self.env.context.get('ilri_nominee_check_done'):
            for category in self:
                if category.sudo().vote_ids and category._ilri_nominees_change(vals):
                    raise UserError(_("Nominees of %s are locked: votes are already in.", category.name))
        return super().write(vals)

    def _ilri_nominees_change(self, vals):
        """Whether vals really changes the nominees or the nominee mode (rewriting the same is allowed)."""
        if 'nominee_mode' in vals and vals['nominee_mode'] != self.nominee_mode:
            return True
        if 'nominee_ids' in vals:
            ids = set(self.nominee_ids.ids)
            for command in vals['nominee_ids']:
                if command[0] == 6:
                    ids = set(command[2])
                elif command[0] == 4:
                    ids.add(command[1])
                elif command[0] in (2, 3):
                    ids.discard(command[1])
                elif command[0] == 5:
                    ids = set()
            return ids != set(self.nominee_ids.ids)
        return False

    def unlink(self):
        self._check_manager()
        if self.sudo().vote_ids:
            raise UserError(_("A category with votes cannot be deleted. Close it instead."))
        return super().unlink()

    # ------------------------------------------------------------ state

    def _ilri_can_open(self):
        self.ensure_one()
        return self.nominee_mode == 'any_attendee' or len(self._ilri_nominees()) >= 2

    def _ilri_phase(self, now=None):
        """The state as it is right now: 'draft', 'open', 'closed' or 'presented'. The schedule applies at
        once (opens_at, closes_at), before the minute cron stores it, so phones and the screen follow."""
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.state == 'presented':
            return 'presented'
        if self.state == 'closed':
            return 'closed'
        if self.closes_at and now >= self.closes_at and (self.state == 'open' or (
                self.opens_at and now >= self.opens_at)):
            return 'closed'
        if self.state == 'open':
            return 'open'
        if self.opens_at and now >= self.opens_at and self._ilri_can_open():
            return 'open'
        return 'draft'

    def action_open(self):
        """Open voting now (a schedule's opening time in the future is dropped)."""
        self._check_manager()
        now = fields.Datetime.now()
        for category in self:
            if not category._ilri_can_open():
                raise UserError(_("Add at least 2 nominees"))
            vals = {'state': 'open'}
            if category.opens_at and category.opens_at > now:
                vals['opens_at'] = now
            if category.closes_at and category.closes_at <= now:
                vals['closes_at'] = False
            category.write(vals)

    def action_close(self):
        self._check_manager()
        now = fields.Datetime.now()
        for category in self:
            category.write({'state': 'closed', 'closes_at': min(category.closes_at, now) if category.closes_at else now})

    def action_reopen(self):
        """Closed -> open again; the votes already cast stay."""
        self._check_manager()
        now = fields.Datetime.now()
        for category in self:
            if category._ilri_phase() != 'closed':
                raise UserError(_("Only a closed category can be reopened."))
            category.write({'state': 'open', 'closes_at': False if (category.closes_at and category.closes_at <= now)
                            else category.closes_at})

    def action_extend(self, minutes=5):
        """+5 min on the closing time (from now when it already passed)."""
        self._check_manager()
        now = fields.Datetime.now()
        for category in self:
            if category._ilri_phase() != 'open':
                raise UserError(_("Only open voting can be extended."))
            if not category.closes_at:
                raise UserError(_("%s has no closing time.", category.name))
            category.write({'closes_at': max(category.closes_at, now) + timedelta(minutes=minutes)})

    def action_schedule(self, opens_at, closes_at):
        self._check_manager()
        if opens_at and closes_at and closes_at <= opens_at:
            raise UserError(_("Voting must close after it opens."))
        self.write({'opens_at': opens_at or False, 'closes_at': closes_at or False})

    def _ilri_mark_presented(self):
        self.sudo().filtered(lambda c: c._ilri_phase() in ('closed', 'presented')).write({'state': 'presented'})

    @api.model
    def _cron_ilri_vote_schedule(self):
        """Store what the schedule decided (every minute): open at opens_at, close at closes_at."""
        now = fields.Datetime.now()
        categories = self.sudo().search([('state', 'in', ('draft', 'open')), '|',
                                         ('opens_at', '<=', now), ('closes_at', '<=', now)])
        for category in categories:
            phase = category._ilri_phase(now)
            if phase != category.state and phase in ('open', 'closed'):
                category.write({'state': phase})
                category.event_id._ilri_screen_bump(category)

    # ------------------------------------------------------------ eligibility and results

    def _ilri_voters_domain(self):
        self.ensure_one()
        event = self.event_id
        domain = [('event_id', '=', event.id), ('state', 'in', ('open', 'done'))]
        if event.ilri_vote_require_checkin:
            domain.append(('state', '=', 'done'))
        if not event.ilri_vote_allow_comps:
            domain.append(('is_comp', '=', False))
        return domain

    def _ilri_eligible_voters(self):
        return self.env['event.registration'].sudo().search_count(self._ilri_voters_domain())

    def _ilri_voter_refusal(self, voter):
        """Why this registration cannot vote in this event (None: it can)."""
        event = self.event_id
        if not voter or voter.event_id != event or voter.state not in ('open', 'done'):
            return 'not_eligible'
        if event.ilri_vote_require_checkin and voter.state != 'done':
            return 'not_checked_in'
        if voter.is_comp and not event.ilri_vote_allow_comps:
            return 'comp'
        return None

    def _ilri_nominees(self):
        """Who can be voted for, alphabetical."""
        self.ensure_one()
        states = ('done',) if self.nominees_checked_in else ('open', 'done')
        if self.nominee_mode == 'selected':
            return self.nominee_ids.sudo().filtered(lambda r: r.state in states).sorted(
                lambda r: (r.name or '').lower())
        domain = self._ilri_voters_domain() + [('state', 'in', states)]
        return self.env['event.registration'].sudo().search(domain, order='name')

    def _ilri_is_nominee(self, nominee):
        self.ensure_one()
        states = ('done',) if self.nominees_checked_in else ('open', 'done')
        if not nominee or nominee.event_id != self.event_id or nominee.state not in states:
            return False
        if self.nominee_mode == 'selected':
            return nominee in self.nominee_ids
        return not self._ilri_voter_refusal(nominee)

    def _ilri_finalists(self):
        """Presented before the places, without scores: the nominees in their display order (then by
        name), or with 'open to everyone' the top finalist_count by votes, by name."""
        self.ensure_one()
        if self.nominee_mode == 'selected':
            return self._ilri_display_order(self.nominee_ids.sudo())
        if self.finalist_count <= 0:
            return self.env['event.registration']
        rows = self._ilri_results()['rows'][:self.finalist_count]
        return self.env['event.registration'].sudo().browse([r['id'] for r in rows]).sorted(
            lambda r: (r.name or '').lower())

    def _ilri_results(self):
        """Ranked rows: rank, nominee, ticket, votes, percent (of the votes in the category)."""
        self.ensure_one()
        counts = self.env['event.vote'].sudo()._read_group(
            [('category_id', '=', self.id)], ['nominee_registration_id'], ['__count'])
        total = sum(count for _nominee, count in counts)
        rows = sorted(counts, key=lambda item: (-item[1], (item[0].name or '').lower()))
        if self.nominee_mode == 'selected':
            # nominees without votes are listed too, at the bottom
            rows += [(nominee, 0) for nominee in self.nominee_ids.sorted(lambda r: (r.name or '').lower())
                     if nominee not in [n for n, _c in counts]]
        result, rank, previous = [], 0, None
        for index, (nominee, count) in enumerate(rows):
            if count != previous:
                rank, previous = index + 1, count
            result.append({
                'rank': rank, 'id': nominee.id, 'name': nominee.name or '', 'ticket': '%04d' % nominee.id,
                'votes': count, 'pct': round(100 * count / total) if total else 0,
            })
        return {'total': total, 'rows': result}

    def _ilri_local(self, value, pattern='HH:mm'):
        tz = self.event_id._ilri_tz()
        return format_datetime(self.env, value, tz=tz, dt_format=pattern) if value else ''

    def _ilri_to_local_input(self, value):
        """Datetime as 'YYYY-MM-DDTHH:MM' in the event's time zone (for <input type=datetime-local>)."""
        if not value:
            return ''
        tz = pytz.timezone(self.event_id._ilri_tz())
        return pytz.utc.localize(value).astimezone(tz).strftime('%Y-%m-%dT%H:%M')


class EventVote(models.Model):
    _name = 'event.vote'
    _description = 'Vote'
    _order = 'voted_at desc, id desc'

    category_id = fields.Many2one('event.vote.category', 'Category', required=True, index=True, ondelete='restrict')
    event_id = fields.Many2one(related='category_id.event_id', store=True, index=True)
    voter_registration_id = fields.Many2one('event.registration', 'Voter', required=True, index=True,
                                            ondelete='restrict')
    nominee_registration_id = fields.Many2one('event.registration', 'Voted For', required=True, index=True,
                                              ondelete='restrict')
    voted_at = fields.Datetime('Voted At', default=fields.Datetime.now, required=True, readonly=True)
    ip = fields.Char('IP')
    user_agent = fields.Char('Browser')

    _sql_constraints = [
        ('one_vote_per_category', 'UNIQUE(category_id, voter_registration_id)',
         'One vote per attendee per category.'),
    ]

    @api.model
    def _ilri_cast(self, voter, category, nominee, ip='', user_agent='', token_hint=''):
        """Record one vote after every check; returns (vote or None, refusal code or None). Each
        attempt is logged. Call as superuser: the voter is identified by their ticket token only."""
        log = {'event_id': (category or voter).event_id.id if (category or voter) else False,
               'category_id': category.id if category else False,
               'voter_registration_id': voter.id if voter else False,
               'nominee_registration_id': nominee.id if nominee else False,
               'token_hint': (token_hint or '')[:6], 'ip': (ip or '')[:64], 'user_agent': (user_agent or '')[:255]}

        def done(code, vote=None):
            self.env['event.vote.log'].sudo().create(dict(log, result=code or 'accepted'))
            return vote, code

        if not voter:
            return done('bad_token')
        if not category or category.event_id != voter.event_id:
            return done('not_open')
        refusal = category._ilri_voter_refusal(voter)
        if refusal:
            return done(refusal)
        phase = category._ilri_phase()
        if phase in ('closed', 'presented'):
            return done('closed')
        if phase != 'open':
            return done('not_open')
        if not category._ilri_is_nominee(nominee):
            return done('bad_nominee')
        if nominee == voter and not category.allow_self_vote:
            return done('self_vote')
        # one vote per attendee per category: a row lock on the voter (two taps, two phones), the unique
        # constraint as the last word
        self.env.cr.execute('SELECT id FROM event_registration WHERE id = %s FOR UPDATE', [voter.id])
        if self.sudo().search_count([('category_id', '=', category.id), ('voter_registration_id', '=', voter.id)]):
            return done('already_voted')
        try:
            with self.env.cr.savepoint():
                vote = self.sudo().create({
                    'category_id': category.id, 'voter_registration_id': voter.id,
                    'nominee_registration_id': nominee.id, 'ip': log['ip'], 'user_agent': log['user_agent']})
        except Exception:  # noqa: BLE001 - the unique constraint: a vote got in first
            return done('already_voted')
        return done(None, vote)

    def write(self, vals):
        if not self.env.su:
            raise UserError(_("Votes are final."))
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            raise UserError(_("Votes cannot be deleted."))
        return super().unlink()


class EventVoteLog(models.Model):
    """Every vote attempt, accepted or refused."""
    _name = 'event.vote.log'
    _description = 'Vote Attempt'
    _order = 'id desc'

    event_id = fields.Many2one('event.event', 'Event', index=True, ondelete='cascade')
    category_id = fields.Many2one('event.vote.category', 'Category', index=True, ondelete='set null')
    voter_registration_id = fields.Many2one('event.registration', 'Voter', index=True, ondelete='set null')
    nominee_registration_id = fields.Many2one('event.registration', 'Voted For', ondelete='set null')
    token_hint = fields.Char('Token', help="The first characters of the token used.")
    result = fields.Selection([('accepted', 'Accepted')] + [(key, key.replace('_', ' ').capitalize())
                                                           for key in REFUSALS], required=True, index=True)
    ip = fields.Char('IP')
    user_agent = fields.Char('Browser')
    attempted_at = fields.Datetime('When', default=fields.Datetime.now, required=True)
