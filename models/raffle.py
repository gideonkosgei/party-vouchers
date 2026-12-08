"""Raffles: prizes drawn on the server from the attendees eligible at the moment of drawing.

Every draw is a record that is never deleted (audit trail): a redraw marks the earlier winner absent,
a reset voids the draws. The winner is picked with secrets.SystemRandom on the server only; the big
screen's name shuffle is decoration, the result is already stored when it starts.
"""
import secrets

import psycopg2

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.safe_eval import safe_eval

POOL_MODES = [
    ('all_checked_in', 'All checked-in'),
    ('selected', 'Selected attendees'),
    ('filter', 'By filter'),
]
ORDINALS = ['1st', '2nd', '3rd']


def prize_label(env, number):
    return env._('%s prize', ORDINALS[number - 1] if number <= 3 else '%sth' % number)


class EventRaffle(models.Model):
    _name = 'event.raffle'
    _description = 'Event Raffle'
    _order = 'sequence, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    name = fields.Char('Raffle', required=True)
    sequence = fields.Integer(default=10)
    state = fields.Selection([('draft', 'Draft'), ('ready', 'Ready'), ('live', 'Live'), ('done', 'Done')],
                             default='draft', required=True, index=True)
    prize_ids = fields.One2many('event.raffle.prize', 'raffle_id', 'Prizes', copy=True)
    prize_count = fields.Integer('Prizes', compute='_compute_counts', store=True)
    pool_mode = fields.Selection(POOL_MODES, 'Pool', default='all_checked_in', required=True)
    selected_registration_ids = fields.Many2many(
        'event.registration', 'event_raffle_registration_rel', 'raffle_id', 'registration_id', 'Selected Attendees')
    pool_domain = fields.Char('Filter', default='[]',
                              help="Attendees in the pool when the pool is 'By filter' (e.g. a comp category).")
    must_be_checked_in = fields.Boolean('Must be checked in', default=True)
    exclude_previous_winners = fields.Boolean(
        'Exclude earlier winners', default=True, help="Winners of any raffle of this event cannot win again.")
    include_comps = fields.Boolean('Include comps', default=False)
    draw_ids = fields.One2many('event.raffle.draw', 'raffle_id', 'Draws')
    drawn_count = fields.Integer('Drawn', compute='_compute_counts', store=True)

    @api.depends('prize_ids', 'draw_ids.state')
    def _compute_counts(self):
        for raffle in self:
            raffle.prize_count = len(raffle.prize_ids)
            raffle.drawn_count = len(raffle.draw_ids.filtered(lambda d: d.state == 'winner'))

    def _check_manager(self):
        if not self.env.su and not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can run raffles."))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_manager()
        return super().create(vals_list)

    def write(self, vals):
        self._check_manager()
        return super().write(vals)

    def unlink(self):
        self._check_manager()
        if self.draw_ids:
            raise UserError(_("A raffle with draws cannot be deleted: reset it instead (the log is kept)."))
        return super().unlink()

    # ------------------------------------------------------------ pool

    def _ilri_pool_params(self):
        self.ensure_one()
        return {'pool_mode': self.pool_mode, 'selected_ids': self.selected_registration_ids.ids,
                'pool_domain': self.pool_domain, 'must_be_checked_in': self.must_be_checked_in,
                'exclude_previous_winners': self.exclude_previous_winners, 'include_comps': self.include_comps}

    def _ilri_pool(self, params=None):
        """The attendees who can win right now: the raffle's settings, or unsaved ones (params) while the
        pool is being edited."""
        self.ensure_one()
        return self._ilri_pool_search(self.event_id, dict(self._ilri_pool_params(), **(params or {})),
                                      self.draw_ids.filtered(lambda d: d.state in ('winner', 'absent')))

    @api.model
    def _ilri_pool_search(self, event, params, drawn):
        Registration = self.env['event.registration'].sudo()
        domain = [('event_id', '=', event.id), ('state', 'in', ('open', 'done'))]
        if params['pool_mode'] == 'all_checked_in' or params['must_be_checked_in']:
            domain.append(('state', '=', 'done'))
        if not params['include_comps']:
            domain.append(('is_comp', '=', False))
        if params['pool_mode'] == 'selected':
            domain.append(('id', 'in', list(params['selected_ids'] or [])))
        elif params['pool_mode'] == 'filter':
            extra = self._ilri_parse_domain(params['pool_domain'])
            if extra is None:
                return Registration.browse()  # an unreadable filter selects nobody rather than everybody
            domain += extra
        excluded = drawn.registration_id  # anyone already drawn in this raffle, winner or absent
        if params['exclude_previous_winners']:
            excluded |= self.env['event.raffle.draw'].sudo().search(
                [('raffle_id.event_id', '=', event.id), ('state', '=', 'winner')]).registration_id
        if excluded:
            domain.append(('id', 'not in', excluded.ids))
        try:
            with self.env.cr.savepoint():
                return Registration.search(domain)
        except Exception:  # noqa: BLE001 - a filter on a field that does not exist
            return Registration.browse()

    @api.model
    def _ilri_parse_domain(self, text):
        try:
            value = safe_eval(text or '[]')
        except Exception:  # noqa: BLE001
            return None
        return list(value) if isinstance(value, (list, tuple)) else None

    def _ilri_next_prize(self):
        self.ensure_one()
        won = self.draw_ids.filtered(lambda d: d.state == 'winner').prize_id
        return (self.prize_ids - won).sorted(lambda p: (p.sequence, p.id))[:1]

    def _ilri_lock(self):
        """Serialise draws of one raffle: a second click (or a second manager) waits for the first draw,
        then sees its winner, so one prize never gets two winners."""
        self.env.cr.execute('SELECT id FROM event_raffle WHERE id IN %s FOR UPDATE', [tuple(self.ids)])
        self.invalidate_recordset()
        self.draw_ids.invalidate_recordset()

    def _ilri_draw_for(self, prize):
        pool = self._ilri_pool()
        if not pool:
            raise UserError(_("Nobody is left in the pool of %s.", self.name))
        winner = secrets.SystemRandom().choice(pool)
        try:
            with self.env.cr.savepoint():
                draw = self.env['event.raffle.draw'].sudo().create({
                    'raffle_id': self.id, 'prize_id': prize.id, 'registration_id': winner.id,
                    'drawn_by': self.env.user.id, 'state': 'winner'})
        except psycopg2.IntegrityError:
            # the database's last word: one winner per prize (event_raffle_draw_one_winner)
            raise UserError(_("%s was just drawn by someone else. Refresh the page.", prize.name))
        self.sudo().write({'state': 'done' if not self._ilri_next_prize() else 'live'})
        return draw

    def action_draw_next(self):
        """Draw a winner for the next prize without one."""
        self.ensure_one()
        self._check_manager()
        self._ilri_lock()
        if self.state == 'draft':
            raise UserError(_("Mark the raffle ready before drawing."))
        prize = self._ilri_next_prize()
        if not prize:
            raise UserError(_("Every prize of %s has a winner.", self.name))
        draw = self._ilri_draw_for(prize)
        self.event_id._ilri_screen_raffle_drawn(self, draw)
        return draw

    def action_redraw(self, note=None):
        """The current winner is not here: keep them in the log as absent and draw again for the same prize."""
        self.ensure_one()
        self._check_manager()
        self._ilri_lock()
        current = self.draw_ids.filtered(lambda d: d.state == 'winner').sorted('id')[-1:]
        if not current:
            raise UserError(_("There is no winner to redraw."))
        current.sudo().write({'state': 'absent', 'note': note or _("Not present")})
        draw = self._ilri_draw_for(current.prize_id)
        draw.sudo().redraw_of_id = current
        self.event_id._ilri_screen_raffle_drawn(self, draw)
        return draw

    def action_reset(self, confirmation):
        """Void every draw (kept in the log) after the manager typed the raffle's name."""
        self.ensure_one()
        self._check_manager()
        if (confirmation or '').strip().lower() != (self.name or '').strip().lower():
            raise UserError(_("Type the raffle name to confirm the reset."))
        self._ilri_lock()
        self.draw_ids.filtered(lambda d: d.state != 'void').sudo().write(
            {'state': 'void', 'note': _("Raffle reset by %s", self.env.user.name)})
        self.sudo().state = 'ready'
        self.event_id._ilri_screen_bump(self)
        return True

    def _ilri_set_prizes(self, names):
        """Prize lines in order; names left empty get '1st prize', '2nd prize'..."""
        self.ensure_one()
        names = list(names or [])
        lines = self.prize_ids.sorted(lambda p: (p.sequence, p.id))
        won = self.draw_ids.filtered(lambda d: d.state in ('winner', 'absent')).prize_id
        for index, line in enumerate(lines):
            if index >= len(names):
                if line in won:
                    raise UserError(_("%s already has a winner and cannot be removed.", line.name))
                line.unlink()
        Prize = self.env['event.raffle.prize']
        for index, name in enumerate(names):
            name = (name or '').strip() or prize_label(self.env, index + 1)
            if index < len(lines):
                lines[index].write({'name': name, 'sequence': index + 1})
            else:
                Prize.create({'raffle_id': self.id, 'name': name, 'sequence': index + 1})


class EventRafflePrize(models.Model):
    _name = 'event.raffle.prize'
    _description = 'Raffle Prize'
    _order = 'sequence, id'

    raffle_id = fields.Many2one('event.raffle', 'Raffle', required=True, index=True, ondelete='cascade')
    sequence = fields.Integer(default=1)
    name = fields.Char('Prize', required=True)


class EventRaffleDraw(models.Model):
    """One row per draw, never deleted."""
    _name = 'event.raffle.draw'
    _description = 'Raffle Draw'
    _order = 'drawn_at desc, id desc'

    raffle_id = fields.Many2one('event.raffle', 'Raffle', required=True, index=True, ondelete='restrict')
    event_id = fields.Many2one(related='raffle_id.event_id', store=True, index=True)
    prize_id = fields.Many2one('event.raffle.prize', 'Prize', ondelete='set null')
    prize_name = fields.Char('Prize Name', compute='_compute_prize_name', store=True)
    registration_id = fields.Many2one('event.registration', 'Winner', required=True, index=True, ondelete='restrict')
    drawn_at = fields.Datetime('Drawn At', default=fields.Datetime.now, required=True, readonly=True)
    drawn_by = fields.Many2one('res.users', 'Drawn By', default=lambda self: self.env.user, readonly=True)
    state = fields.Selection([('winner', 'Winner'), ('absent', 'Absent'), ('void', 'Void')],
                             default='winner', required=True, index=True)
    note = fields.Char('Note')
    redraw_of_id = fields.Many2one('event.raffle.draw', 'Redraw Of', readonly=True)

    @api.depends('prize_id.name')
    def _compute_prize_name(self):
        for draw in self:
            draw.prize_name = draw.prize_id.name or draw.prize_name

    def init(self):
        # one winner per prize, whatever happens between two managers or two clicks
        self.env.cr.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS event_raffle_draw_one_winner
            ON event_raffle_draw (prize_id) WHERE state = 'winner'
        """)

    def unlink(self):
        if not self.env.context.get('ilri_delete_event_data'):
            raise UserError(_("Raffle draws are an audit trail and cannot be deleted."))
        return super().unlink()
