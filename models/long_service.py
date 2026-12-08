"""Long service awards: tiers (10 years, 20 years...) and their honorees, presented step by step on the big
screen from the presenter: title, then per tier its intro, each honoree's spotlight and the tier together,
then the top honoree and a closing tribute.

Nothing about an honoree shows anywhere before consent_to_display is ticked. Managers only.
"""
import base64
import io
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .presenter import precise_now, service_duration

TRIBUTE_MAX = 160


class EventServiceTier(models.Model):
    _name = 'event.service.tier'
    _description = 'Long Service Tier'
    _order = 'sequence, years desc, id'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    name = fields.Char('Tier', required=True, help="e.g. 10 years")
    years = fields.Integer('Years', required=True)
    headline = fields.Char('Headline', help="e.g. Ten years with *ILRI*: the part in *stars* is the italic maroon "
                                            "word (else the last word).")
    line = fields.Char('Line', help="e.g. A decade of research, partnership and service.")
    sequence = fields.Integer(default=10)
    honoree_ids = fields.One2many('event.service.honoree', 'tier_id', 'Honorees')
    honoree_count = fields.Integer('Honorees', compute='_compute_honoree_count')

    @api.depends('honoree_ids.consent_to_display')
    def _compute_honoree_count(self):
        for tier in self:
            tier.honoree_count = len(tier.honoree_ids.filtered('consent_to_display'))

    def _ilri_shown(self):
        """Honorees that may show (consent), in their order."""
        self.ensure_one()
        return self.sudo().honoree_ids.filtered('consent_to_display').sorted(lambda h: (h.sequence, h.id))


class EventServiceHonoree(models.Model):
    _name = 'event.service.honoree'
    _inherit = ['ilri.cropped.photo.mixin']
    _description = 'Long Service Honoree'
    _order = 'tier_id, sequence, id'

    tier_id = fields.Many2one('event.service.tier', 'Tier', required=True, index=True, ondelete='cascade')
    event_id = fields.Many2one(related='tier_id.event_id', store=True, index=True)
    registration_id = fields.Many2one('event.registration', 'Attendee', index=True, ondelete='set null',
                                      domain="[('event_id', '=', event_id)]")
    name = fields.Char('Name', compute='_compute_name', store=True, readonly=False, required=True, precompute=True)
    position = fields.Char('Position')
    department = fields.Char('Department / programme', compute='_compute_department', store=True, readonly=False,
                             precompute=True)
    start_year = fields.Integer('Start year', aggregator=None)
    years = fields.Integer('Years', compute='_compute_years', store=True, readonly=False,
                           help="From the start year to the event's year; can be changed.")
    tribute = fields.Char('Tribute', help="Up to 160 characters, read on the big screen.")
    is_top_honoree = fields.Boolean('Top honoree', help="Our longest-serving colleague: their own step at the end "
                                                        "(one per event).")
    consent_to_display = fields.Boolean('Consent to display', help="Nothing about them shows before this is ticked.")
    sequence = fields.Integer(default=10)
    absent = fields.Boolean('Absent', help="Shows who receives the award on their behalf.")
    on_behalf = fields.Char('Receiving on their behalf')

    @api.depends('registration_id.name')
    def _compute_name(self):
        for honoree in self:
            if honoree.registration_id:
                honoree.name = honoree.registration_id.name
            elif not honoree.name:
                honoree.name = False

    @api.depends('registration_id.department')
    def _compute_department(self):
        for honoree in self:
            if honoree.registration_id.department and not honoree.department:
                honoree.department = honoree.registration_id.department

    @api.depends('start_year', 'tier_id.event_id.date_begin')
    def _compute_years(self):
        for honoree in self:
            if honoree.start_year:
                honoree.years = max(honoree.tier_id.event_id._ilri_event_year() - honoree.start_year, 0)
            elif not honoree.years:
                honoree.years = honoree.tier_id.years

    @api.constrains('tribute')
    def _check_tribute(self):
        for honoree in self:
            if len(honoree.tribute or '') > TRIBUTE_MAX:
                raise ValidationError(_("Tributes are at most %s characters.", TRIBUTE_MAX))

    @api.constrains('is_top_honoree', 'tier_id')
    def _check_one_top(self):
        for honoree in self.filtered('is_top_honoree'):
            if self.sudo().search_count([('event_id', '=', honoree.event_id.id), ('is_top_honoree', '=', True)]) > 1:
                raise ValidationError(_("Only one top honoree per event."))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('tribute'):
                vals['tribute'] = ' '.join(vals['tribute'].split())
        honorees = super().create(vals_list)
        honorees.event_id._ilri_screen_touch()
        return honorees

    def write(self, vals):
        if vals.get('tribute'):
            vals = dict(vals, tribute=' '.join(vals['tribute'].split()))
        res = super().write(vals)
        self.event_id._ilri_screen_touch()
        return res


class EventEvent(models.Model):
    _inherit = 'event.event'

    ilri_service_tier_ids = fields.One2many('event.service.tier', 'event_id', 'Long service tiers')
    ilri_service_auto = fields.Boolean('Spotlights move on by themselves', default=False,
                                       help="Long service: each honoree's spotlight moves on after the dwell time. "
                                            "Off: the presenter moves on (after the applause and the handover).")
    ilri_service_dwell = fields.Integer('Spotlight time (s)', default=15)

    def _ilri_event_year(self):
        self.ensure_one()
        return int(fields.Datetime.context_timestamp(self.with_context(tz=self._ilri_tz()),
                                                     self.date_begin or fields.Datetime.now()).year)

    def action_ilri_service_awards(self):
        """Raffles & voting › Long service awards: the honorees of the dashboard's event, by tier."""
        event = self._ilri_content_event()
        return {
            'type': 'ir.actions.act_window', 'res_model': 'event.service.honoree', 'view_mode': 'list,form',
            'name': _("Long service awards") + (' · %s' % event.name if event else ''),
            'domain': [('event_id', '=', event.id)] if event else [],
            'context': {'search_default_group_tier': 1},
        }

    def action_ilri_service_tiers(self):
        event = self._ilri_content_event()
        return {
            'type': 'ir.actions.act_window', 'res_model': 'event.service.tier', 'view_mode': 'list,form',
            'name': _("Long service tiers") + (' · %s' % event.name if event else ''),
            'domain': [('event_id', '=', event.id)] if event else [],
            'context': {'default_event_id': event.id} if event else {},
        }

    # ------------------------------------------------------------ the presenter's steps

    def _ilri_service_steps(self):
        """[(step, ref id, label)]: title, per tier (intro, honorees, together), top honoree, closing. Only
        consented honorees, only tiers with some."""
        self.ensure_one()
        steps = [('title', 0, _("Title"))]
        tiers = self.sudo().ilri_service_tier_ids.sorted(lambda t: (t.sequence, -t.years, t.id))
        for tier in tiers:
            shown = tier._ilri_shown()
            if not shown:
                continue
            steps.append(('tier', tier.id, _("%s · intro", tier.name)))
            steps += [('honoree', h.id, h.name) for h in shown]
            steps.append(('together', tier.id, _("%s, together", tier.name)))
        top = self._ilri_service_top()
        if top:
            steps.append(('top', top.id, _("Top honoree · %s", top.name)))
        if len(steps) > 1:
            steps.append(('closing', 0, _("Closing tribute")))
        return steps

    def _ilri_service_honorees(self):
        """Every honoree that may show, tier by tier."""
        self.ensure_one()
        honorees = self.env['event.service.honoree'].sudo()
        for tier in self.sudo().ilri_service_tier_ids.sorted(lambda t: (t.sequence, -t.years, t.id)):
            honorees |= tier._ilri_shown()
        return honorees

    def _ilri_service_top(self):
        return self._ilri_service_honorees().filtered('is_top_honoree')[:1]


class EventServiceImport(models.TransientModel):
    """Import honorees from a spreadsheet: name, email or ticket number, position, department, start year,
    tier, tribute (and an optional consent column: yes/no)."""
    _name = 'event.service.import'
    _description = 'Import long service honorees'

    event_id = fields.Many2one('event.event', 'Event', required=True)
    file = fields.Binary('Spreadsheet (.xlsx)', required=True)
    file_name = fields.Char()
    result = fields.Text(readonly=True)

    COLUMNS = {
        'name': 'name', 'email or ticket number': 'match', 'email': 'match', 'ticket number': 'match',
        'ticket': 'match', 'position': 'position', 'department': 'department', 'programme': 'department',
        'department/programme': 'department', 'start year': 'start_year', 'tier': 'tier', 'tribute': 'tribute',
        'consent': 'consent',
    }

    @api.model
    def _ilri_rows(self, data):
        from openpyxl import load_workbook
        try:
            sheet = load_workbook(io.BytesIO(data), read_only=True, data_only=True).active
        except Exception:  # noqa: BLE001 - not an xlsx file
            raise UserError(_("Upload an .xlsx spreadsheet."))
        rows = list(sheet.iter_rows(values_only=True))
        if not rows:
            return []
        header = [self.COLUMNS.get(str(c or '').strip().lower()) for c in rows[0]]
        if 'name' not in header and 'match' not in header:
            raise UserError(_("The first row needs the column names: name, email or ticket number, position, "
                              "department, start year, tier, tribute."))
        return [{key: value for key, value in zip(header, row) if key} for row in rows[1:]
                if any(v not in (None, '') for v in row)]

    def action_import(self):
        self.ensure_one()
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can import honorees."))
        event = self.event_id
        made, problems = 0, []
        Registration = self.env['event.registration'].sudo()
        tiers = {t.name.strip().lower(): t for t in event.ilri_service_tier_ids}
        for number, row in enumerate(self._ilri_rows(base64.b64decode(self.file)), start=2):
            text = lambda key: str(row.get(key) or '').strip()   # noqa: E731
            match, registration = text('match'), Registration
            if match:
                domain = [('event_id', '=', event.id)]
                ticket = event._ilri_ticket_id(match) if '@' not in match else 0
                registration = Registration.search(domain + (['|', ('email', '=ilike', match), ('id', '=', ticket)]
                                                               if ticket else [('email', '=ilike', match)]), limit=1)
            name = text('name') or registration.name
            if not name:
                problems.append(_("Row %s: no name, and nobody found for %s.", number, match or '-'))
                continue
            tier_name = text('tier')
            if not tier_name:
                problems.append(_("Row %s (%s): no tier.", number, name))
                continue
            tier = tiers.get(tier_name.lower())
            if not tier:
                digits = re.search(r'\d+', tier_name)
                tier = self.env['event.service.tier'].create({
                    'event_id': event.id, 'name': tier_name, 'years': int(digits.group()) if digits else 0})
                tiers[tier_name.lower()] = tier
            try:
                start = int(float(row.get('start_year'))) if row.get('start_year') not in (None, '') else 0
            except (TypeError, ValueError):
                problems.append(_("Row %s (%s): the start year is not a year.", number, name))
                continue
            tribute = text('tribute')
            if len(tribute) > TRIBUTE_MAX:
                problems.append(_("Row %s (%s): the tribute is cut to %s characters.", number, name, TRIBUTE_MAX))
                tribute = tribute[:TRIBUTE_MAX]
            vals = {'tier_id': tier.id, 'registration_id': registration.id or False, 'name': name,
                    'position': text('position'), 'tribute': tribute or False,
                    'consent_to_display': text('consent').lower() in ('yes', 'y', 'true', '1', 'x')}
            if text('department'):
                vals['department'] = text('department')
            if start:
                vals['start_year'] = start
            self.env['event.service.honoree'].create(vals)
            made += 1
        self.result = '\n'.join([_("%s honorees imported.", made)] + problems)
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'res_id': self.id, 'view_mode': 'form',
                'target': 'new'}


class EventEventServicePresenter(models.Model):
    _inherit = 'event.event'

    def _ilri_service_now(self, screen, now=None):
        """Where the long service segment is right now: the stored step, moved on through the tier's
        spotlights when they move on by themselves. Adds 'elapsed' (seconds in that step) and 'settled'."""
        event = self.sudo()
        now = now or precise_now()
        elapsed = max((now - self._ilri_screen_started()).total_seconds(), 0.0)
        step, ref = screen['step'], screen['id']
        if step == 'honoree' and event.ilri_service_auto and event.ilri_service_dwell > 0:
            steps = [(s, r) for s, r, _label in self._ilri_service_steps()]
            if (step, ref) in steps:
                index = steps.index((step, ref))
                moves = int(elapsed // event.ilri_service_dwell)
                while moves and index + 1 < len(steps) and steps[index + 1][0] == 'honoree':
                    index, moves = index + 1, moves - 1
                    elapsed -= event.ilri_service_dwell
                step, ref = steps[index]
        return dict(screen, step=step, id=ref, elapsed=round(elapsed, 2))

    def _ilri_present_service(self, action, value=None):
        """present, next, back, jump (value: {step, id}), absent (value: {id, absent, on_behalf}), auto (value:
        {on}). Next during a step's entrance first finishes it (the screen jumps to its final state)."""
        value = value if isinstance(value, dict) else {}
        event = self.sudo()
        if action == 'absent':
            honoree = self.env['event.service.honoree'].browse(int(value.get('id') or 0)).exists()
            if not honoree or honoree.event_id != self:
                raise UserError(_("This honoree belongs to another event."))
            honoree.write({'absent': bool(value.get('absent')),
                           'on_behalf': (value.get('on_behalf') or '').strip()[:80] or False})
            return
        if action == 'auto':
            event.write({'ilri_service_auto': bool(value.get('on'))})
            return
        steps = [(s, r) for s, r, _label in self._ilri_service_steps()]
        if len(steps) < 2:
            raise UserError(_("Add long service honorees (with consent to display) first."))
        screen = self._ilri_screen_parse()
        current = self._ilri_service_now(screen) if screen['kind'] == 'service' else None
        position = steps.index((current['step'], current['id'])) if current and (
            current['step'], current['id']) in steps else -1
        if action == 'present':
            target = 0
        elif action == 'jump':
            key = (value.get('step'), int(value.get('id') or 0))
            if key not in steps:
                raise UserError(_("This step is not in the long service awards."))
            target = steps.index(key)
        elif action == 'next':
            if current and position >= 0 and not current['draw']:
                data = self._ilri_screen_service_data(current['step'], current['id'])
                if current['elapsed'] < service_duration(current['step'], data):
                    return self._ilri_screen_set('service', current['id'], current['step'], 1)
            target = min(position + 1, len(steps) - 1)
        elif action == 'back':
            target = max(position - 1, 0)
        else:
            raise UserError(_("Unknown action."))
        step, ref = steps[target]
        # back: no second entrance
        self._ilri_screen_set('service', ref, step, 1 if action == 'back' else 0)

    def _ilri_service_item(self):
        """The presenter's long service panel: every step with its status, the honorees' absent switch."""
        screen = self._ilri_screen_parse()
        on_screen = screen['kind'] == 'service'
        current = self._ilri_service_now(screen) if on_screen else None
        steps = self._ilri_service_steps()
        keys = [(s, r) for s, r, _label in steps]
        index = keys.index((current['step'], current['id'])) if current and (
            current['step'], current['id']) in keys else -1
        honorees = {h.id: h for h in self._ilri_service_honorees()}
        items = []
        for i, (step, ref, label) in enumerate(steps):
            item = {'key': '%s:%s' % (step, ref), 'step': step, 'ref': ref, 'label': label,
                    'status': 'current' if i == index else ('done' if i < index else 'todo')}
            if step == 'honoree' and ref in honorees:
                item.update(absent=honorees[ref].absent, on_behalf=honorees[ref].on_behalf or '')
            items.append(item)
        following = None
        if index + 1 < len(steps):
            following = {'key': steps[index + 1][0], 'label': steps[index + 1][2]}
        if current and not current['draw'] and current['elapsed'] < service_duration(
                current['step'], self._ilri_screen_service_data(current['step'], current['id'])):
            following = {'key': current['step'], 'label': _("Finish the animation")}
        return {
            'kind': 'service', 'id': 0, 'name': _("Long service awards"), 'phase': 'service', 'service': True,
            'steps': items, 'on_screen': on_screen, 'step': current['step'] if current else False,
            'next': following if len(steps) > 1 else None, 'can_back': index > 0, 'can_redraw': False,
            'auto': self.sudo().ilri_service_auto,
            'notice': '' if len(steps) > 1 else _("Add long service honorees (with consent to display) first."),
        }

    # ------------------------------------------------------------ the big screen's data

    @staticmethod
    def _ilri_italic(text):
        """('Ten years with', 'ILRI'): the part in *stars* is italic, else the last word."""
        text = (text or '').strip()
        match = re.match(r'^(.*?)\*(.+?)\*(.*)$', text)
        if match:
            return ' '.join((match.group(1) + match.group(3)).split()), match.group(2).strip(), bool(match.group(3).strip())
        words = text.split()
        return ' '.join(words[:-1]), (words[-1] if words else ''), False

    def _ilri_service_person(self, honoree):
        from .screen_scenes import split_words
        first, last = split_words(honoree.name or '')
        photo = 'honoree/%s/%s' % (honoree.id, honoree.photo_unique) if honoree.photo_unique else False
        return {'id': honoree.id, 'name': honoree.name or '', 'first': first, 'last': last,
                'position': honoree.position or '', 'department': honoree.department or '',
                'start_year': honoree.start_year or False, 'end_year': self._ilri_event_year(),
                'years': honoree.years, 'tribute': honoree.tribute or '', 'photo': photo,
                'crop': honoree._ilri_crop() if photo else False, 'absent': honoree.absent,
                'on_behalf': honoree.on_behalf or '' if honoree.absent else '',
                'tier_years': honoree.tier_id.years, 'tier': honoree.tier_id.name or ''}

    def _ilri_screen_service_data(self, step, ref):
        """What one long service step shows (consented honorees only)."""
        self.ensure_one()
        event = self.sudo()
        tiers = [t for t in event.ilri_service_tier_ids.sorted(lambda t: (t.sequence, -t.years, t.id)) if t._ilri_shown()]
        honorees = event._ilri_service_honorees()
        data = {'step': step, 'ref': ref}
        if step == 'title':
            data['tiers'] = [{'years': t.years, 'name': t.name} for t in tiers]
        elif step in ('tier', 'together'):
            tier = next((t for t in tiers if t.id == ref), None)
            if not tier:
                return dict(data, step='missing')
            roman, accent, _after = self._ilri_italic(tier.headline or tier.name)
            data.update(tier={'id': tier.id, 'name': tier.name, 'years': tier.years, 'roman': roman,
                              'accent': accent, 'line': tier.line or '', 'index': tiers.index(tier) + 1,
                              'count': len(tiers), 'honoured': len(tier._ilri_shown())})
            if step == 'together':
                data['people'] = [self._ilri_service_person(h) for h in tier._ilri_shown()]
        elif step in ('honoree', 'top'):
            honoree = honorees.filtered(lambda h: h.id == ref)
            if not honoree:
                return dict(data, step='missing')
            in_tier = honoree.tier_id._ilri_shown()
            data.update(person=self._ilri_service_person(honoree), index=list(in_tier).index(honoree) + 1,
                        count=len(in_tier))
        elif step == 'closing':
            leads = {t._ilri_shown()[:1].id for t in tiers}
            data.update(total=sum(honorees.mapped('years')),
                        names=[{'name': h.name, 'bold': h.is_top_honoree or h.id in leads} for h in honorees])
        return data

    def _ilri_screen_service(self, screen, now=None):
        current = self._ilri_service_now(screen, now)
        data = self._ilri_screen_service_data(current['step'], current['id'])
        settled = bool(current['draw']) or current['elapsed'] >= service_duration(current['step'], data)
        return dict(data, elapsed=current['elapsed'], settled=settled,
                    dwell=self.sudo().ilri_service_dwell if self.sudo().ilri_service_auto else 0)
