"""Server side of the "Raffles & voting" page (client action ilri_raffles) and of the big screen.

Everyone with Events access reads the page; only event managers change anything.
"""
import re
import secrets
from datetime import datetime

import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import format_datetime

from .raffle import POOL_MODES
from .vote_nominee import DEFAULT_CROP, clean_crop, clean_nominee_photo

POOL_FIELDS = ('pool_mode', 'pool_domain', 'must_be_checked_in', 'exclude_previous_winners', 'include_comps')
VOTE_FIELDS = ('name', 'description', 'results_visible_to')
NOMINEE_OPTIONS = ('nominees_checked_in', 'allow_self_vote', 'show_photos', 'finalist_count')


class EventEvent(models.Model):
    _inherit = 'event.event'

    ilri_raffle_ids = fields.One2many('event.raffle', 'event_id', 'Raffles')
    ilri_vote_category_ids = fields.One2many('event.vote.category', 'event_id', 'Vote Categories')
    ilri_vote_require_checkin = fields.Boolean('Must be checked in to vote', default=True)
    ilri_vote_allow_comps = fields.Boolean('Comps can vote', default=True)
    # big screen: what it shows (see presenter.py), a counter bumped on every change, and the secret in
    # its URL (no sign-in on the venue PC)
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
        """Something the screen shows changed (a category opened or closed, a raffle reset): it redraws."""
        for event in self.sudo():
            screen = event._ilri_screen_parse()
            kind = record and ('raffle' if record._name == 'event.raffle' else 'vote')
            if record is None or (screen['kind'] == kind and screen['id'] == record.id):
                if kind == 'raffle' and screen['step'] != 'title':
                    event._ilri_screen_set('raffle', record.id, 'title', 0)   # a reset: back to the title card
                else:
                    event.ilri_screen_seq += 1

    def _ilri_from_local(self, value):
        """'YYYY-MM-DDTHH:MM' in the event's time zone to a UTC datetime (empty: False)."""
        if not value:
            return False
        try:
            local = datetime.strptime(value[:16], '%Y-%m-%dT%H:%M')
        except ValueError:
            raise UserError(_("Use a date and time like 2026-12-12 18:30."))
        tz = pytz.timezone(self._ilri_tz())
        return tz.localize(local).astimezone(pytz.utc).replace(tzinfo=None)

    @staticmethod
    def _ilri_person(registration):
        return {'id': registration.id, 'name': registration.name or '', 'ticket': '%04d' % registration.id,
                'checked_in': registration.state == 'done', 'comp': registration.is_comp,
                'comp_label': registration.comp_category and dict(
                    registration._fields['comp_category']._description_selection(registration.env)).get(
                    registration.comp_category) or ''}

    # ------------------------------------------------------------ load

    @api.model
    def ilri_raffles_load(self, event_id=None):
        if not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can open raffles and voting."))
        selector = self.ilri_dashboard_events()
        event = self.browse(event_id or self._ilri_current_event().id or selector['default_id'] or []).exists()
        if event:
            event._ilri_remember()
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
                'present_url': '/event/%s/present' % self.env['ir.http']._slug(event),
                'screen_state': event.ilri_screen_state or 'idle',
                'screen_label': event._ilri_screen_label(event._ilri_screen_parse()),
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
                'id': draw.id, 'time': format_datetime(self.env, draw.drawn_at, tz=self._ilri_tz(),
                                                       dt_format='HH:mm:ss'),
                'prize': draw.prize_name or '', 'name': draw.registration_id.name or '',
                'ticket': '%04d' % draw.registration_id.id, 'state': draw.state, 'by': draw.drawn_by.name or '',
                'note': draw.note or '',
            } for draw in raffle.draw_ids.sorted('id', reverse=True)],
            'on_screen': self._ilri_screen_parse()['kind'] == 'raffle' and self._ilri_screen_parse()['id'] == raffle.id,
        }

    def _ilri_vote_data(self, category):
        """A category card. No leader or percentages until it was presented (managers see them in
        "See results (private)")."""
        category = category.sudo()
        phase = category._ilri_phase()
        eligible = category._ilri_eligible_voters()
        votes = category.vote_count
        screen = self._ilri_screen_parse()
        return {
            'id': category.id, 'name': category.name, 'description': category.description or '',
            'state': category.state, 'phase': phase,
            'opens_at': category._ilri_to_local_input(category.opens_at),
            'closes_at': category._ilri_to_local_input(category.closes_at),
            'opens_label': category._ilri_local(category.opens_at, 'EEE d MMM, HH:mm'),
            'closes_label': category._ilri_local(category.closes_at, 'HH:mm'),
            'nominee_mode': category.nominee_mode,
            'nominees': self._ilri_nominee_people(category),
            'nominees_checked_in': category.nominees_checked_in, 'allow_self_vote': category.allow_self_vote,
            'show_photos': category.show_photos, 'finalist_count': category.finalist_count,
            'results_visible_to': category.results_visible_to,
            'locked': bool(votes), 'can_open': category._ilri_can_open(),
            'vote_count': votes, 'eligible': eligible, 'turnout': round(100 * votes / eligible) if eligible else 0,
            'results': category._ilri_results()['rows'][:5] if phase == 'presented' else [],
            'on_screen': screen['kind'] == 'vote' and screen['id'] == category.id,
        }

    def _ilri_nominee_people(self, category):
        """The nominee chips: people in display order with their photo (managers only) and its crop."""
        lines = category._ilri_nominee_lines()
        manager = self.env.user.has_group('event.group_event_manager')
        people = []
        for registration in category._ilri_display_order(category.nominee_ids.sudo()):
            line = lines.get(registration.id)
            has_photo = bool(line and line.photo_unique)
            people.append(dict(
                self._ilri_person(registration), line_id=line.id if line else False, has_photo=has_photo,
                photo_url='/web/image/event.vote.nominee/%s/photo?unique=%s' % (line.id, line.photo_unique)
                if has_photo and manager else False,
                crop=line._ilri_crop() if has_photo else dict(DEFAULT_CROP)))
        return people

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
            screen = self._ilri_screen_parse()
            if screen['kind'] == 'raffle' and screen['id'] == raffle_id:
                self._ilri_screen_set('idle')
        else:
            raise UserError(_("Unknown action."))
        return self.ilri_raffles_load(self.id)

    def _ilri_ticket_id(self, text):
        """The registration id in a ticket number: '0381', '381' or the printed code 'ILRI-SP26-0381'."""
        text = (text or '').strip()
        prefix = (self.ilri_ticket_prefix or '').strip()
        if prefix and text.upper().startswith(prefix.upper()):
            text = text[len(prefix):]
        match = re.search(r'(\d+)$', text)
        return int(match.group(1)) if match and (text.isdigit() or prefix or '-' in text) else 0

    def ilri_attendee_search(self, search='', limit=40):
        """Attendees for the pickers (selected pool, nominees): confirmed ones of this event, by name,
        email or ticket number."""
        self.ensure_one()
        if not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can search attendees."))
        domain = [('event_id', '=', self.id), ('state', 'in', ('open', 'done'))]
        search = (search or '').strip()
        if search:
            domain += ['|', '|', ('name', 'ilike', search), ('email', 'ilike', search),
                       ('id', '=', self._ilri_ticket_id(search))]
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
        """Name, description and who sees the results (nominees: ilri_vote_nominees; times: schedule)."""
        self.ensure_one()
        self._ilri_check_manager()
        vals = {key: values[key] for key in VOTE_FIELDS if key in values}
        if 'name' in vals:
            vals['name'] = (vals['name'] or '').strip()
            if not vals['name']:
                raise UserError(_("Give the category a name."))
        if category_id:
            self._ilri_category(category_id).write(vals)
            saved = category_id
        else:
            vals.setdefault('name', _("Category"))
            vals['sequence'] = len(self.ilri_vote_category_ids) + 1
            saved = self.env['event.vote.category'].create(dict(vals, event_id=self.id)).id
        return dict(self.ilri_raffles_load(self.id), saved_id=saved)

    def ilri_vote_nominees(self, category_id, values):
        """The Add nominees dialog: mode (selected | any_attendee), registrations to add, options."""
        self.ensure_one()
        self._ilri_check_manager()
        category = self._ilri_category(category_id)
        vals = {key: values[key] for key in NOMINEE_OPTIONS if key in values}
        if 'finalist_count' in vals:
            vals['finalist_count'] = max(0, min(int(vals['finalist_count'] or 0), 20))
        if values.get('nominee_mode') in ('selected', 'any_attendee'):
            vals['nominee_mode'] = values['nominee_mode']
        if values.get('add_ids'):
            ids = self.env['event.registration'].sudo().search(
                [('id', 'in', values['add_ids']), ('event_id', '=', self.id), ('state', 'in', ('open', 'done'))]).ids
            vals['nominee_ids'] = [(4, rid) for rid in ids]
            vals.setdefault('nominee_mode', 'selected')
        category.write(vals)
        for registration_id, photo in (values.get('photos') or {}).items():
            if str(registration_id).isdigit() and int(registration_id) in category.nominee_ids.ids:
                self._ilri_nominee_photo_set(category, int(registration_id), photo)
        return self.ilri_raffles_load(self.id)

    @api.model
    def ilri_photo_prepare(self, data):
        """The photo dialog (nominees, long service honorees): see ilri_nominee_photo_prepare."""
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can upload these photos."))
        if not data:
            raise UserError(_("Choose a photo."))
        if data.startswith('data:') and ',' in data[:100]:
            data = data.split(',', 1)[1]
        return {'data': clean_nominee_photo(data).decode()}

    def ilri_nominee_photo_prepare(self, data):
        """The upload dialog sends the chosen file (base64): it comes back upright, at most 1200 px, as
        JPEG without metadata, ready to crop. JPG, PNG, WEBP (and HEIC when the server reads it), 10 MB."""
        self.ensure_one()
        self._ilri_check_manager()
        if not data:
            raise UserError(_("Choose a photo."))
        if ',' in data[:100] and data.startswith('data:'):
            data = data.split(',', 1)[1]
        return {'data': clean_nominee_photo(data).decode()}

    def ilri_vote_nominee_photo(self, category_id, registration_id, values):
        """Add, change, re-crop or remove a nominee's photo (a chip on the category card). Allowed after
        voting opened: a photo is not a ballot change."""
        self.ensure_one()
        self._ilri_check_manager()
        category = self._ilri_category(category_id)
        if registration_id not in category.nominee_ids.ids:
            raise UserError(_("This person is not a nominee in this category."))
        self._ilri_nominee_photo_set(category, registration_id, values)
        return self.ilri_raffles_load(self.id)

    def _ilri_nominee_photo_set(self, category, registration_id, values):
        """values: {data: cleaned base64 (from ilri_nominee_photo_prepare), crop: {x, y, zoom}} or
        {remove: True}. The data is cleaned again here: the client is never trusted."""
        values = values if isinstance(values, dict) else {}
        category._ilri_sync_nominee_lines()
        line = category._ilri_nominee_lines().get(registration_id)
        if not line:
            return
        line = line.sudo(False)
        if values.get('remove'):
            line.write({'photo': False})
        elif values.get('data'):
            line.with_context(ilri_photo_clean=True).write(
                {'photo': clean_nominee_photo(values['data']), 'photo_crop': clean_crop(values.get('crop'))})
        elif values.get('crop') and line.sudo().photo_unique:
            line.write({'photo_crop': clean_crop(values['crop'])})

    def ilri_vote_nominee_remove(self, category_id, registration_id):
        self.ensure_one()
        self._ilri_check_manager()
        self._ilri_category(category_id).write({'nominee_ids': [(3, registration_id)]})
        return self.ilri_raffles_load(self.id)

    def ilri_nominee_import_preview(self, text):
        """Import list: one ticket number or email per line -> matched attendees and unmatched lines."""
        self.ensure_one()
        self._ilri_check_manager()
        Registration = self.env['event.registration'].sudo()
        base = [('event_id', '=', self.id), ('state', 'in', ('open', 'done'))]
        matched, unmatched, seen = [], [], set()
        for line in (text or '').splitlines():
            line = line.strip().strip(',;')
            if not line:
                continue
            if '@' in line:
                found = Registration.search(base + [('email', '=ilike', line)], limit=1)
            else:
                rid = self._ilri_ticket_id(line)
                found = Registration.search(base + [('id', '=', rid)], limit=1) if rid else Registration
            if found and found.id not in seen:
                seen.add(found.id)
                matched.append(dict(self._ilri_person(found), line=line))
            elif not found:
                unmatched.append(line)
        return {'matched': matched, 'unmatched': unmatched}

    def ilri_vote_results_private(self, category_id):
        """Results for managers only, at any time after opening (the cards hide them until presented)."""
        self.ensure_one()
        self._ilri_check_manager()
        category = self._ilri_category(category_id).sudo()
        results = category._ilri_results()
        return {'name': category.name, 'total': results['total'], 'eligible': category._ilri_eligible_voters(),
                'rows': results['rows']}

    def ilri_vote_action(self, category_id, action, values=None):
        self.ensure_one()
        self._ilri_check_manager()
        category = self._ilri_category(category_id)
        if action == 'open':
            category.action_open()
        elif action == 'close':
            category.action_close()
        elif action == 'reopen':
            category.action_reopen()
        elif action == 'extend':
            category.action_extend(5)
        elif action == 'schedule':
            values = values or {}
            category.action_schedule(self._ilri_from_local(values.get('opens_at')),
                                     self._ilri_from_local(values.get('closes_at')))
        elif action == 'live':
            if category._ilri_phase() != 'open':
                raise UserError(_("Live results are for open voting."))
            self._ilri_screen_set('vote', category.id, 'live')
        elif action == 'delete':
            screen = self._ilri_screen_parse()
            category.unlink()
            if screen['kind'] == 'vote' and screen['id'] == category_id:
                self._ilri_screen_set('idle')
        else:
            raise UserError(_("Unknown action."))
        if action != 'delete':
            self._ilri_screen_bump(category)
        return self.ilri_raffles_load(self.id)

    def ilri_vote_settings(self, values):
        self.ensure_one()
        self._ilri_check_manager()
        self.write({key: bool(values[key]) for key in ('ilri_vote_require_checkin', 'ilri_vote_allow_comps')
                    if key in values})
        return self.ilri_raffles_load(self.id)

    # ------------------------------------------------------------ big screen

    def ilri_screen_show(self, state):
        """From the admin page: 'idle', 'blank', 'raffle:<id>' (title card, or its latest winner)."""
        self.ensure_one()
        self._ilri_check_manager()
        screen = self._ilri_screen_parse(state or 'idle')
        if screen['kind'] == 'raffle':
            self._ilri_raffle(screen['id'])
            self._ilri_screen_set('raffle', screen['id'], screen['step'], screen['draw'])
        elif screen['kind'] == 'vote':
            return self.ilri_vote_action(screen['id'], 'live')
        else:
            self._ilri_screen_set(screen['kind'])
        return self.ilri_raffles_load(self.id)

    def ilri_screen_new_key(self):
        """A new big screen link: the old one stops working."""
        self.ensure_one()
        self._ilri_check_manager()
        self.sudo().ilri_screen_token = secrets.token_urlsafe(24)
        return self.ilri_raffles_load(self.id)
