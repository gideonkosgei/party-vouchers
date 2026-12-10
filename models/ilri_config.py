"""Server side of the per-event Configuration page (client action ilri_configuration).

Everyone in the event app can open the page; only event managers can change anything, and every change
is posted on the event's chatter as "Label: old → new".
"""
import re
from datetime import timedelta

from markupsafe import Markup

from odoo import _, api, fields, models
from odoo.exceptions import AccessDenied, AccessError, UserError, ValidationError
from odoo.tools import format_datetime

from .event_event import ILRI_SETTINGS
from .event_registration import COMP_CATEGORIES

# extra event fields edited on the page (besides ILRI_SETTINGS)
DETAIL_FIELDS = ['name', 'date_begin', 'date_end', 'date_tz', 'seats_max', 'seats_limited', 'ilri_theme']
ROLES = [
    # key, label, group, what it can do
    ('service', 'Service provider', 'ilri_event_voucher.group_ilri_service_provider',
     'Sees the event dashboard only. Changes nothing.'),
    ('committee', 'Committee', 'ilri_event_voucher.group_ilri_committee',
     'Generates and prints vouchers, adds scanners, runs the event.'),
    ('ict', 'ICT', 'ilri_event_voucher.group_ilri_ict',
     'Everything the committee does, plus creating users and giving roles.'),
]
# Event groups a role change replaces: the roles' own groups and those they include, and the older
# event roles (shown as "Older roles" until ICT gives the user one of the three roles above).
ROLE_GROUPS = [xmlid for _k, _l, xmlid, _h in ROLES] + [
    'ilri_event_voucher.group_ilri_viewer', 'event.group_event_registration_desk',
    'event.group_event_user', 'event.group_event_manager']
OLDER_ROLE_GROUPS = ROLE_GROUPS[len(ROLES):]
EMAILS = [
    # key, label, toggle field, template xmlid (None: the event's own confirmation template)
    ('ticket', 'Ticket email', 'ilri_email_ticket', None, 'Sent when an attendee registers.'),
    ('comp', 'Comp voucher email', 'ilri_email_comp', 'ilri_event_voucher.mail_template_ilri_comp_voucher',
     'Sent with each complimentary ticket.'),
    ('reminder', 'Preference reminder', 'ilri_email_reminder',
     'ilri_event_voucher.mail_template_ilri_preference_reminder', 'Only to attendees with "Not specified".'),
    ('day_before', 'Day-before reminder', 'ilri_email_day_before', 'ilri_event_voucher.mail_template_ilri_day_before',
     'The day before the event, at the time below.'),
]


class EventEvent(models.Model):
    _inherit = 'event.event'

    ilri_day_before_sent = fields.Datetime('Day-before Reminder Sent', copy=False, readonly=True)

    # ------------------------------------------------------------ helpers

    def _ilri_check_manager(self):
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can change the configuration."))

    @api.model
    def _ilri_config_fields(self):
        return DETAIL_FIELDS + [f for f in ILRI_SETTINGS if f != 'ilri_ticket_logo']

    def _ilri_display(self, name, value):
        """A field value as a person reads it, for the chatter log."""
        field = self._fields[name]
        if field.type == 'boolean':
            return _("On") if value else _("Off")
        if value in (False, None, ''):
            return _("empty")
        if field.type == 'selection':
            selection = field._description_selection(self.env)
            return dict(selection).get(value, value)
        if field.type in ('many2many', 'many2one'):
            return ', '.join(value.mapped('display_name')) or _("empty")
        if field.type == 'datetime':
            return format_datetime(self.env, value, tz=self._ilri_tz(), dt_format='d MMM yyyy, HH:mm')
        if field.type == 'float' and name.endswith('_hour'):
            return '%02d:%02d' % (int(value), round((value % 1) * 60))
        return str(value)

    def _ilri_values(self):
        self.ensure_one()
        values = {}
        for name in self._ilri_config_fields():
            field, value = self._fields[name], self[name]
            if field.type == 'many2many':
                value = [{'id': r.id, 'name': r.display_name} for r in value]
            elif field.type == 'many2one':
                value = value.id or False
            elif field.type == 'datetime':
                value = fields.Datetime.to_string(value) if value else False
            elif field.type == 'date':
                value = fields.Date.to_string(value) if value else False
            values[name] = value
        return values

    # ------------------------------------------------------------ load

    @api.model
    def ilri_config_load(self, event_id=None):
        if not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can open the configuration."))
        selector = self.ilri_dashboard_events()
        event = self.browse(event_id or selector['default_id'] or []).exists()
        data = {
            'events': selector['events'],
            'can_edit': self.env.user.has_group('event.group_event_manager'),
            'can_roles': self.env.user.has_group('base.group_erp_manager'),
            'uid': self.env.uid,
            'is_admin': self.env.user._is_system(),
            'event': False,
        }
        if not event:
            return data
        meta = self.fields_get(self._ilri_config_fields() + ['ilri_drink_allowance_ids'], ['string', 'type', 'selection', 'help'])
        data.update({
            'event': {'id': event.id, 'name': event.name, 'caption': event._ilri_caption(),
                      'address': event.address_id.display_name or '', 'started': bool(event.date_begin and
                                                                                    event.date_begin <= fields.Datetime.now()),
                      'logo': bool(event.ilri_ticket_logo), 'scan_url': event._ilri_scan_url(),
                      'write_date': fields.Datetime.to_string(event.write_date)},
            'values': event._ilri_values(),
            'fields': meta,
            'tz_list': [tz for tz, _label in self._fields['date_tz'].selection(self)],
            'beverages': [{'id': line.id, 'beverage': line.beverage, 'drinks': line.drinks}
                          for line in event.ilri_drink_allowance_ids],
            'totals': event.sudo()._ilri_config_totals(),
            'stations': event._ilri_config_stations(),
            'dessert_locked': event._ilri_meals_served(),
            'scanners': event._ilri_config_scanners(),
            'sessions': event._ilri_config_sessions(),
            'roles': self._ilri_config_roles(),
            'options': event._ilri_config_options(),
            'comp_categories': [{'code': code, 'label': label} for code, label in COMP_CATEGORIES],
            'emails': event._ilri_config_emails(),
            'users': [{'id': u.id, 'name': u.name} for u in self.env['res.users'].search(
                [('share', '=', False)], order='name')],
            'ticket_preview': event._ilri_config_ticket_preview(),
            'qr': event._ilri_config_qr(),
            'test_runs': event._ilri_config_test_runs(),
        })
        if data['is_admin']:
            data['registration_count'] = self.env['event.registration'].sudo().with_context(
                active_test=False).search_count([('event_id', '=', event.id)])
        return data

    def _ilri_config_qr(self):
        """Notices for QR link scanning: the web address, and tickets that still carry old codes."""
        self.ensure_one()
        old = self.env['event.registration'].sudo().search_count([
            ('event_id', '=', self.id), ('state', 'in', ('open', 'done')), ('ilri_qr_ticket_sent', '=', False)])
        return {
            'base_url': self.get_base_url(),
            'base_url_problem': self._ilri_base_url_problem(),
            'old_tickets': old,
            'example': '%s/v/K7f3Qx9a' % self.get_base_url().rstrip('/'),
        }

    def ilri_config_resend_tickets(self):
        """Resend the ticket to every attendee whose ticket still has the old plain QR codes."""
        self.ensure_one()
        self._ilri_check_manager()
        old = self.env['event.registration'].search([
            ('event_id', '=', self.id), ('state', 'in', ('open', 'done')), ('ilri_qr_ticket_sent', '=', False)])
        action = old.action_ilri_resend_ticket() if old else False
        return {'qr': self._ilri_config_qr(), 'message': action and action['params']['message'] or
                _("Every ticket already has the new QR codes.")}

    def _ilri_config_totals(self):
        """What the attendees' allowances add up to, with what the page needs to recompute them live."""
        self.ensure_one()
        attendees = self.env['event.registration'].search([('event_id', '=', self.id), ('state', 'in', ('open', 'done'))])
        regular = attendees.filtered(lambda r: not r.ilri_allowance_fixed)   # comps follow the event too
        fixed = attendees - regular
        by_drink = {}
        for reg in regular:
            by_drink[reg.drink_preference or ''] = by_drink.get(reg.drink_preference or '', 0) + 1
        labels = dict(self.env['event.registration']._fields['drink_preference']._description_selection(self.env))
        return {
            'attendees': len(attendees),
            'regular': len(regular),
            'overrides': len(attendees.filtered('ilri_allowance_fixed')),
            'fixed_meals': sum(fixed.mapped('meal_allowance')) + sum(regular.mapped('comp_extra_meals')),
            'fixed_drinks': sum(fixed.mapped('drinks_allowance')) + sum(regular.mapped('comp_extra_drinks')),
            'by_drink': [{'code': code, 'label': labels.get(code, '') if code else '', 'count': n}
                         for code, n in sorted(by_drink.items())],
            'meals': sum(attendees.mapped('meal_allowance')),
            'drinks': sum(attendees.mapped('drinks_allowance')),
        }

    def _ilri_config_stations(self):
        stations = self.env['ilri.voucher.station'].sudo().with_context(active_test=False).search(
            [('event_id', 'in', [False, self.id])], order='active desc, sequence, id')
        return [{
            'id': s.id, 'name': s.name, 'type': s.station_type, 'active': s.active, 'shared': not s.event_id,
            'serves': s.serves or 'plate', 'label': s._ilri_card_label(),
            'service_start': s.service_start, 'service_end': s.service_end,
            'staff': [{'id': u.id, 'name': u.name} for u in s.user_ids],
            'scanners': len(self.ilri_scanner_ids.filtered(lambda sc, s=s: s in sc.station_ids)),
        } for s in stations]

    def _ilri_config_scanners(self):
        now = fields.Datetime.now()
        rows = []
        for scanner in self.with_context(active_test=False).ilri_scanner_ids.sorted(lambda s: (not s.active, s.name)):
            locked = scanner.status == 'locked' and scanner.locked_until
            rows.append({
                'id': scanner.id, 'name': scanner.name, 'active': scanner.active, 'status': scanner.status,
                'locked_minutes': max(1, round((scanner.locked_until - now).total_seconds() / 60)) if locked else 0,
                'stations': [{'id': s.id, 'name': s.name} for s in scanner.station_ids],
                'user': scanner.user_id.name or '',
                'has_pin': scanner.has_pin,
                'last_used': self._ilri_ago(scanner.last_used_datetime),
                'expires': format_datetime(self.env, scanner.pin_expires_at, tz=self._ilri_tz(), dt_format='d MMM, HH:mm')
                if scanner.pin_expires_at else '',
                'sessions': len(scanner.session_ids.filtered('active_session')),
            })
        return rows

    def _ilri_config_sessions(self):
        sessions = self.env['ilri.voucher.scanner.session'].sudo().search(
            [('event_id', '=', self.id), ('ended_at', '=', False)]).filtered('active_session')
        return [{
            'id': s.id, 'scanner': s.scanner_id.name, 'station': s.station_id.name or '', 'device': s.device,
            'ip': s.ip or '', 'started': format_datetime(self.env, s.started_at, tz=self._ilri_tz(), dt_format='HH:mm'),
            'last': self._ilri_ago(s.last_seen),
        } for s in sessions]

    def _ilri_ago(self, when):
        if not when:
            return ''
        minutes = int((fields.Datetime.now() - when).total_seconds() // 60)
        if minutes < 1:
            return _("just now")
        if minutes < 60:
            return _("%s min ago", minutes)
        if minutes < 60 * 24:
            return _("%s h ago", minutes // 60)
        return format_datetime(self.env, when, tz=self._ilri_tz(), dt_format='d MMM')

    @api.model
    def _ilri_config_roles(self):
        """Internal users by their staff party role; users with only an older event role are listed
        under "Older roles", so ICT can give them one of the three."""
        users = self.env['res.users'].sudo().search([('share', '=', False)], order='name')
        role_of = {}
        for user in users:
            role_of[user.id] = next((key for key, _l, xmlid, _h in reversed(ROLES) if user.has_group(xmlid)), False) \
                or ('older' if any(user.has_group(xmlid) for xmlid in OLDER_ROLE_GROUPS) else False)
        rows = [(key, label, help_text) for key, label, _x, help_text in ROLES]
        if 'older' in role_of.values():
            rows.append(('older', _('Older roles'),
                         _('Event access from before the three roles. Give them one of the roles above.')))
        return [{
            'key': key, 'label': label, 'help': help_text,
            'users': [{'id': u.id, 'name': u.name, 'login': u.login,
                       'last': self._ilri_ago(u.login_date) if u.login_date else _("never signed in")}
                      for u in users if role_of.get(u.id) == key],
        } for key, label, help_text in rows]

    def _ilri_config_options(self):
        result = {}
        for kind in ('meal', 'drink'):
            options = self.with_context(active_test=False).ilri_catering_option_ids.filtered(lambda o, k=kind: o.kind == k)
            result[kind] = [{'id': o.id, 'code': o.code, 'name': o.name, 'active': o.active,
                             'count': o.attendee_count} for o in options.sorted(lambda o: (not o.active, o.sequence, o.id))]
        return result

    def _ilri_config_emails(self):
        rows = []
        for key, label, toggle, xmlid, help_text in EMAILS:
            template = self.env.ref(xmlid, raise_if_not_found=False) if xmlid else \
                self.event_mail_ids.filtered(lambda m: m.interval_type == 'after_sub' and m.template_ref)[:1].template_ref
            rows.append({'key': key, 'label': label, 'field': toggle, 'help': help_text,
                         'template_id': template.id if template else False,
                         'template_model': template._name if template else False,
                         'template': template.display_name if template else ''})
        return rows

    def _ilri_config_ticket_preview(self):
        return {
            'caption': self.ilri_ticket_caption or '',
            'hashtag': '#' + (self.ilri_hashtag or 'ILRIStaffParty').lstrip('#'),
            'prefix': self.ilri_ticket_prefix or 'ILRI-SP%s-' % (self.date_begin.strftime('%y') if self.date_begin else ''),
        }

    # ------------------------------------------------------------ save

    def ilri_config_save(self, changes, apply_existing=True):
        """Write the changed settings; log each as old → new on the chatter. Returns the fresh page data."""
        self.ensure_one()
        self._ilri_check_manager()
        allowed = set(self._ilri_config_fields())
        unknown = set(changes) - allowed - {'beverages', 'ilri_ticket_logo'}
        if unknown:
            raise ValidationError(_("These settings cannot be changed here: %s", ', '.join(sorted(unknown))))
        vals, lines = {}, []
        for name, value in changes.items():
            if name == 'beverages':
                continue
            field = self._fields[name]
            if field.type == 'many2many':
                value = [(6, 0, [v['id'] if isinstance(v, dict) else v for v in value or []])]
            elif field.type in ('integer',) and value not in (False, None, ''):
                value = int(value)
            if name == 'ilri_ticket_logo':
                vals[name] = value or False
                lines.append((field.string, _("old logo") if self.ilri_ticket_logo else _("none"),
                              _("new logo") if value else _("none")))
                continue
            vals[name] = value
        olds = {name: self[name] for name in vals}
        beverage_lines = changes.get('beverages')
        old_beverages = {line.id: (line.beverage, line.drinks) for line in self.ilri_drink_allowance_ids}
        allowance_change = bool({'ilri_meal_allowance', 'ilri_drinks_allowance'} & set(vals)) or beverage_lines is not None
        if allowance_change and not apply_existing:
            self._ilri_freeze_allowances()
        if beverage_lines is not None:
            commands = []
            kept = set()
            for row in beverage_lines:
                data = {'beverage': (row.get('beverage') or '').strip(), 'drinks': int(row.get('drinks') or 0)}
                if not data['beverage']:
                    continue
                if row.get('id') in old_beverages:
                    kept.add(row['id'])
                    if old_beverages[row['id']] != (data['beverage'], data['drinks']):
                        commands.append((1, row['id'], data))
                        lines.append((_("Drinks for %s", data['beverage']), old_beverages[row['id']][1], data['drinks']))
                else:
                    commands.append((0, 0, data))
                    lines.append((_("Drinks for %s", data['beverage']), _("none"), data['drinks']))
            for line_id, (beverage, drinks) in old_beverages.items():
                if line_id not in kept:
                    commands.append((2, line_id))
                    lines.append((_("Drinks for %s", beverage), drinks, _("removed")))
            if commands:
                vals['ilri_drink_allowance_ids'] = commands
        if vals:
            self.write(vals)
        for name, old in olds.items():
            if name == 'ilri_ticket_logo':
                continue
            new = self[name]
            if self._ilri_display(name, old) != self._ilri_display(name, new):
                lines.append((self._fields[name].string, self._ilri_display(name, old), self._ilri_display(name, new)))
        if allowance_change and lines:
            lines.append((_("Existing attendees"), '', _("updated (except manual overrides)") if apply_existing
                          else _("kept their allowance")))
        self._ilri_log_config(lines)
        return self.ilri_config_load(self.id)

    def _ilri_log_config(self, lines, title=None):
        if not lines:
            return
        items = Markup('').join(
            Markup('<li>%s: %s</li>') % (label, Markup('%s → %s') % (old, new) if old != '' else new)
            for label, old, new in lines)
        self.message_post(body=Markup('<p>%s</p><ul>%s</ul>') % (title or _("Configuration changed"), items),
                          subtype_xmlid='mail.mt_note')

    def _ilri_freeze_allowances(self):
        """'Apply to existing attendees?' No: they keep what they have now (stored as a manual override)."""
        attendees = self.env['event.registration'].search([('event_id', '=', self.id), ('ilri_allowance_fixed', '=', False)])
        for reg in attendees:
            reg.write({'ilri_allowance_fixed': True, 'ilri_fixed_meals': reg.meal_allowance,
                       'ilri_fixed_drinks': reg.drinks_allowance})

    # ------------------------------------------------------------ copy settings

    def ilri_config_copy_from(self, source_id):
        self.ensure_one()
        self._ilri_check_manager()
        source = self.browse(source_id).exists()
        if not source or source == self:
            raise UserError(_("Pick another event to copy from."))
        vals = {name: source[name] for name in ILRI_SETTINGS
                if name not in ('ilri_registration_deadline', 'ilri_archive_after')}
        vals['ilri_comp_approver_ids'] = [(6, 0, source.ilri_comp_approver_ids.ids)]
        vals['ilri_drink_allowance_ids'] = [(5, 0, 0)] + [(0, 0, {'beverage': l.beverage, 'drinks': l.drinks,
                                                                  'sequence': l.sequence})
                                                          for l in source.ilri_drink_allowance_ids]
        self.write(vals)
        Option = self.env['ilri.catering.option']
        for option in source.with_context(active_test=False).ilri_catering_option_ids:
            mine = self.with_context(active_test=False).ilri_catering_option_ids.filtered(
                lambda o, s=option: o.kind == s.kind and o.code == s.code)
            if mine:
                mine.write({'name': option.name, 'sequence': option.sequence, 'active': option.active})
            else:
                Option.create({'event_id': self.id, 'kind': option.kind, 'code': option.code, 'name': option.name,
                               'sequence': option.sequence, 'active': option.active})
        self._ilri_log_config([(_("Settings"), '', _("copied from %s", source.display_name))])
        return self.ilri_config_load(self.id)

    # ------------------------------------------------------------ stations

    def ilri_config_station_save(self, station_id, values):
        self.ensure_one()
        self._ilri_check_manager()
        Station = self.env['ilri.voucher.station'].with_context(active_test=False)
        vals = {
            'name': (values.get('name') or '').strip(),
            'station_type': values.get('type') or 'bar',
            'serves': values.get('serves') if values.get('serves') in ('plate', 'dessert', 'plate_and_dessert')
            else 'plate',
            'service_start': values.get('service_start') or 0.0,
            'service_end': values.get('service_end') or 0.0,
            'user_ids': [(6, 0, [u['id'] if isinstance(u, dict) else u for u in values.get('staff') or []])],
        }
        if not vals['name']:
            raise ValidationError(_("A station needs a name."))
        if 'active' in values:
            vals['active'] = bool(values['active'])
        station = Station.browse(station_id).exists() if station_id else Station
        if station:
            station.write(vals)
            self._ilri_log_config([(_("Station"), '', _("%s updated", station.name))])
        else:
            station = Station.create(dict(vals, event_id=self.id))
            self._ilri_log_config([(_("Station"), '', _("%s added", station.name))])
        return self.ilri_config_load(self.id)

    # ------------------------------------------------------------ scanners (Stations & staff › Scanner PINs)

    def ilri_config_scanner_save(self, scanner_id, values):
        self.ensure_one()
        self._ilri_check_manager()
        Scanner = self.env['ilri.voucher.scanner'].with_context(active_test=False)
        vals = {'name': (values.get('name') or '').strip(),
                'station_ids': [(6, 0, [s['id'] if isinstance(s, dict) else s for s in values.get('stations') or []])]}
        if not vals['name']:
            raise ValidationError(_("A scanner needs a name."))
        if scanner_id:
            Scanner.browse(scanner_id).exists().write(vals)
            pin = None
        else:
            scanner = Scanner.create(dict(vals, event_id=self.id))
            pin = scanner.ilri_set_pin(values.get('pin') or None)
            self._ilri_log_config([(_("Scanner"), '', _("%s added", scanner.name))])
        data = self.ilri_config_load(self.id)
        data['new_pin'] = pin
        return data

    def ilri_config_scanner_action(self, scanner_id, action, new_pin=None):
        self.ensure_one()
        self._ilri_check_manager()
        scanner = self.env['ilri.voucher.scanner'].with_context(active_test=False).browse(scanner_id).exists()
        if not scanner or scanner.event_id != self:
            raise UserError(_("This scanner is not part of this event."))
        pin = None
        if action == 'set_pin':
            pin = scanner.ilri_set_pin(new_pin or None)
            self._ilri_log_config([(_("Scanner PIN"), '', _("set for %s", scanner.name))])
        elif action == 'disable':
            scanner.active = False
            self._ilri_log_config([(_("Scanner"), '', _("%s disabled", scanner.name))])
        elif action == 'enable':
            scanner.ilri_reactivate()
            self._ilri_log_config([(_("Scanner"), '', _("%s enabled", scanner.name))])
        elif action == 'reactivate':
            scanner.ilri_reactivate()
            self._ilri_log_config([(_("Scanner"), '', _("%s reactivated", scanner.name))])
        elif action == 'unlock':
            scanner.ilri_unlock()
        elif action == 'end_sessions':
            scanner.ilri_end_sessions()
        else:
            raise UserError(_("Unknown action."))
        data = self.ilri_config_load(self.id)
        data['new_pin'] = pin
        return data

    def ilri_config_end_session(self, session_id):
        self.ensure_one()
        self._ilri_check_manager()
        session = self.env['ilri.voucher.scanner.session'].browse(session_id).exists()
        if session and session.event_id == self and not session.ended_at:
            session.write({'ended_at': fields.Datetime.now(), 'end_reason': 'ended_by_manager'})
        return self.ilri_config_load(self.id)

    # ------------------------------------------------------------ roles

    def _ilri_check_ict(self):
        if not self.env.user.has_group('base.group_erp_manager'):
            raise AccessError(_("Only ICT can create users and give roles."))

    def ilri_config_role_set(self, user_id, role):
        """Give a user one of the three staff party roles (or none). Only the event groups change
        (and user management, for ICT), never the user's other access."""
        self.ensure_one()
        self._ilri_check_ict()
        user = self.env['res.users'].browse(user_id).exists()
        if not user or user.share:
            raise UserError(_("Only internal users can have an event role."))
        if user == self.env.user:
            raise UserError(_("You cannot change your own role. Ask another ICT member."))
        keys = [key for key, _l, _x, _h in ROLES]
        if role and role not in keys:
            raise UserError(_("Unknown role."))
        old = self._ilri_role_label(user)
        user.sudo().write({'groups_id': self._ilri_role_commands(user, role)})
        self._ilri_log_config([(_("Role of %s", user.name), old, self._ilri_role_label(user))])
        return self.ilri_config_load(self.id)

    @api.model
    def _ilri_role_commands(self, user, role):
        commands = [(3, group.id) for group in map(lambda x: self.env.ref(x, raise_if_not_found=False), ROLE_GROUPS)
                    if group]
        # ICT includes user management; a system administrator keeps it whatever their event role
        if not user._is_system():
            commands.append((3, self.env.ref('base.group_erp_manager').id))
        if role:
            commands.append((4, self.env.ref(dict((k, x) for k, _l, x, _h in ROLES)[role]).id))
        return commands

    @api.model
    def _ilri_role_label(self, user):
        label = next((label for _k, label, xmlid, _h in reversed(ROLES) if user.has_group(xmlid)), False)
        if not label and any(user.has_group(xmlid) for xmlid in OLDER_ROLE_GROUPS):
            label = _("older role")
        return label or _("none")

    def ilri_config_user_invite(self, name, email, role):
        """ICT: create a user with a role. Odoo emails them a link to set their password."""
        self.ensure_one()
        self._ilri_check_ict()
        name, email = (name or '').strip(), (email or '').strip().lower()
        if not name or not re.match(r'^[^@\s]+@[^@\s]+\.[^@\s]+$', email):
            raise UserError(_("Enter a name and a valid work email."))
        if role not in [key for key, _l, _x, _h in ROLES]:
            raise UserError(_("Choose a role."))
        Users = self.env['res.users'].sudo().with_context(active_test=False)
        if Users.search_count([('login', '=ilike', email)]):
            raise UserError(_("%s already has an account. Give them a role in the list instead.", email))
        group = self.env.ref(dict((k, x) for k, _l, x, _h in ROLES)[role])
        Users.create({'name': name, 'login': email, 'email': email, 'groups_id': [(6, 0, [group.id])]})
        self._ilri_log_config([(_("New user %s", email), '', dict((k, l) for k, l, _x, _h in ROLES)[role])])
        data = self.ilri_config_load(self.id)
        data['invited'] = email
        return data

    # ------------------------------------------------------------ catering options

    def ilri_config_option(self, action, kind=None, option_id=None, name=None, order=None):
        self.ensure_one()
        self._ilri_check_manager()
        Option = self.env['ilri.catering.option'].with_context(active_test=False)
        option = Option.browse(option_id).exists() if option_id else Option
        if option and option.event_id != self:
            raise UserError(_("This option belongs to another event."))
        label = dict(Option._fields['kind'].selection).get(kind or option.kind, '')
        if action == 'add':
            name = (name or '').strip()
            if not name:
                raise ValidationError(_("Type the option's label."))
            code = re.sub(r'[^a-z0-9]+', '_', name.lower()).strip('_')[:30] or 'option'
            existing = self.with_context(active_test=False).ilri_catering_option_ids.filtered(
                lambda o: o.kind == kind and o.code == code)
            if existing:
                existing.write({'name': name, 'active': True})
            else:
                last = max(self.ilri_catering_option_ids.filtered(lambda o: o.kind == kind).mapped('sequence') or [0])
                Option.create({'event_id': self.id, 'kind': kind, 'name': name, 'code': code, 'sequence': last + 1})
            self._ilri_log_config([(_("%s option", label), '', _("%s added", name))])
        elif action == 'rename':
            old = option.name
            option.name = (name or '').strip() or old
            self._ilri_log_config([(_("%s option", label), old, option.name)])
        elif action == 'archive':
            option.active = False
            self._ilri_log_config([(_("%s option", label), option.name, _("archived"))])
        elif action == 'restore':
            option.active = True
            self._ilri_log_config([(_("%s option", label), option.name, _("restored"))])
        elif action == 'delete':
            removed = option.name
            option.unlink()   # refused when attendees chose it: archive instead
            self._ilri_log_config([(_("%s option", label), removed, _("deleted"))])
        elif action == 'reorder':
            for sequence, oid in enumerate(order or []):
                Option.browse(oid).exists().filtered(lambda o: o.event_id == self).sequence = sequence
        else:
            raise UserError(_("Unknown action."))
        return self.ilri_config_load(self.id)

    # ------------------------------------------------------------ ticket, data

    def ilri_config_preview_ticket(self):
        self.ensure_one()
        attendee = self.env['event.registration'].search([('event_id', '=', self.id), ('state', 'in', ('open', 'done'))],
                                                         limit=1)
        if not attendee:
            raise UserError(_("Register one attendee first: the preview uses a real ticket."))
        return self.env.ref('event.action_report_event_registration_full_page_ticket').report_action(attendee)

    def ilri_config_send_test_ticket(self):
        self.ensure_one()
        self._ilri_check_manager()
        attendee = self.env['event.registration'].search([('event_id', '=', self.id), ('state', 'in', ('open', 'done'))],
                                                         limit=1)
        if not attendee:
            raise UserError(_("Register one attendee first: the test uses a real ticket."))
        email = self.env.user.email
        if not email:
            raise UserError(_("Your user has no email address."))
        report = self.env.ref('event.action_report_event_registration_full_page_ticket')
        pdf, _ext = report._render_qweb_pdf(report.report_name, attendee.ids)
        attachment = self.env['ir.attachment'].create({
            'name': 'Test ticket.pdf', 'raw': pdf, 'mimetype': 'application/pdf',
            'res_model': 'event.event', 'res_id': self.id})
        self.env['mail.mail'].sudo().create({
            'subject': _("[Test] Ticket for %s", self.name),
            'email_to': email,
            'body_html': Markup('<p>%s</p>') % _("This is a test of the ticket design. The attached ticket is a real "
                                                 "attendee's: do not forward it."),
            'attachment_ids': [(4, attachment.id)],
        }).send()
        return {'message': _("Test ticket sent to %s", email)}

    def ilri_config_reset_test_scans(self, confirm=None):
        """Remove every scan of the event. Managers only, before the event starts, typed confirmation."""
        self.ensure_one()
        self._ilri_check_manager()
        if self.date_begin and self.date_begin <= fields.Datetime.now():
            raise UserError(_("The event has started: scans can no longer be reset."))
        if (confirm or '').strip().upper() != 'RESET':
            raise UserError(_("Type RESET to confirm."))
        scans = self.env['ilri.voucher.redemption'].sudo().with_context(ilri_reset_test_scans=True).search(
            [('event_id', '=', self.id)])
        count = len(scans)
        registrations = scans.registration_id
        scans.unlink()
        registrations.invalidate_recordset()
        registrations.sudo()._compute_redemptions()
        self._ilri_log_config([(_("Test scans"), '', _("%s removed", count))])
        return self.ilri_config_load(self.id)

    def ilri_config_delete_data(self, password=None, confirm=None, include_attendees=False):
        """Delete the event's scan data, and optionally its attendees. System administrators only, with their
        password and DELETE typed out. Settings, stations and scanners are kept."""
        self.ensure_one()
        user = self.env.user
        if not user._is_system():
            raise AccessError(_("Only administrators can delete the event's data."))
        if (confirm or '').strip().upper() != 'DELETE':
            raise UserError(_("Type DELETE to confirm."))
        if not password:
            raise UserError(_("Enter your password."))
        try:
            user._check_credentials({'login': user.login, 'password': password, 'type': 'password'},
                                    {'interactive': True})
        except AccessDenied:
            raise UserError(_("Incorrect password."))
        Registration = self.env['event.registration'].sudo().with_context(active_test=False)
        registrations = Registration.search([('event_id', '=', self.id)])
        scans = self.env['ilri.voucher.redemption'].sudo().search([('event_id', '=', self.id)])
        scans |= self.env['ilri.voucher.redemption'].sudo().search([('registration_id', 'in', registrations.ids)])
        audits = self.env['ilri.voucher.scanner.audit'].sudo().search([('event_id', '=', self.id)])
        counts = {'scans': len(scans), 'attendees': 0}
        scans.with_context(ilri_reset_test_scans=True).unlink()
        audits.unlink()
        # raffle draws and votes are event data too (test runs before the party)
        draws = self.env['event.raffle.draw'].sudo().search([('event_id', '=', self.id)])
        votes = self.env['event.vote'].sudo().search([('event_id', '=', self.id)])
        counts.update(draws=len(draws), votes=len(votes))
        draws.with_context(ilri_delete_event_data=True).unlink()
        votes.unlink()
        self.env['event.vote.log'].sudo().search([('event_id', '=', self.id)]).unlink()
        self.ilri_raffle_ids.filtered(lambda r: r.state in ('live', 'done')).sudo().write({'state': 'ready'})
        if include_attendees:
            counts['attendees'] = len(registrations)
            self.env['ilri.voucher.comp.batch'].sudo().search([('event_id', '=', self.id)]).unlink()
            registrations.unlink()
        else:
            # everyone back to "not arrived", the drink type free to choose again
            registrations.filtered(lambda r: r.state == 'done').write({'state': 'open', 'date_closed': False})
            registrations.write({'drink_choice': False, 'drink_choice_locked': False})
            registrations.invalidate_recordset()
            registrations._compute_redemptions()
        lines = [(_("Scans"), '', _("%s deleted", counts['scans']))]
        if counts['draws'] or counts['votes']:
            lines.append((_("Raffle draws and votes"), '', _("%(draws)s draws, %(votes)s votes deleted", **counts)))
        if include_attendees:
            lines.append((_("Attendees"), '', _("%s deleted", counts['attendees'])))
        self._ilri_log_config(lines, title=_("Event data deleted by %s", user.name))
        data = self.ilri_config_load(self.id)
        data['deleted'] = counts
        return data

    @api.model
    def _cron_ilri_archive_events(self):
        events = self.search([('ilri_archive_after', '!=', False), ('ilri_archive_after', '<=', fields.Date.today())])
        for event in events:
            event.message_post(body=_("Archived automatically (archive date reached)."))
        events.write({'active': False})

    @api.model
    def _cron_ilri_day_before(self):
        """Day-before reminder, at the hour set on the event (event's time zone)."""
        import pytz
        template = self.env.ref('ilri_event_voucher.mail_template_ilri_day_before', raise_if_not_found=False)
        if not template:
            return
        now = fields.Datetime.now()
        for event in self.search([('ilri_email_day_before', '=', True), ('ilri_day_before_sent', '=', False),
                                  ('date_begin', '>', now), ('date_begin', '<', now + timedelta(days=2))]):
            tz = pytz.timezone(event._ilri_tz())
            local_now = pytz.utc.localize(now).astimezone(tz)
            local_start = pytz.utc.localize(event.date_begin).astimezone(tz)
            if local_start.date() - local_now.date() != timedelta(days=1):
                continue
            if local_now.hour + local_now.minute / 60 < (event.ilri_day_before_hour or 0):
                continue
            attendees = self.env['event.registration'].search([('event_id', '=', event.id),
                                                               ('state', 'in', ('open', 'done')), ('email', '!=', False)])
            for attendee in attendees:
                template.send_mail(attendee.id, force_send=False)
            event.ilri_day_before_sent = now
            event.message_post(body=_("Day-before reminder sent to %s attendee(s).", len(attendees)))
