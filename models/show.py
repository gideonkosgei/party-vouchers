"""Show: the ways in to the presenter and the big screen.

- The event they open is the user's current event: the one the dashboard (or Raffles & voting) last
  showed them, stored in their user settings. Without one, a single upcoming or ongoing event is used;
  with several, a small picker asks first ("Which event?").
- The big screen launcher (a dialog): the display link, its QR, copy, open full screen, a new link, and
  the displays that polled recently. Event users open and copy the link; event managers also present,
  make a new link and get the presenter's QR for their phone.
"""
from datetime import timedelta
from urllib.parse import quote

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .presenter import DISPLAY_WINDOW

RECENT_DISPLAYS = 10 * 60      # the launcher lists displays seen in the last 10 minutes
CONTENT_TARGETS = {
    'programme': 'event.programme.item', 'greetings': 'event.screen.greeting',
    'milestones': 'event.screen.milestone', 'spotlights': 'event.screen.spotlight', 'polls': 'event.poll',
    'prizes': 'event.raffle.prize', 'nominees': 'event.vote.nominee', 'approvals': 'event.screen.post',
}


def qr_src(url, size=240):
    return '/report/barcode/?barcode_type=QR&value=%s&width=%s&height=%s&quiet=0&barLevel=M' % (
        quote(url, safe=''), size, size)


class ResUsersSettings(models.Model):
    _inherit = 'res.users.settings'

    ilri_event_id = fields.Many2one('event.event', 'Current event', ondelete='set null',
                                    help="The event the Show menu opens: the one the dashboard last showed.")


class EventEvent(models.Model):
    _inherit = 'event.event'

    def _ilri_check_presenter(self):
        if not self.env.user.has_group('event.group_event_manager'):
            raise AccessError(_("Only event managers can present."))

    # ------------------------------------------------------------ the current event

    def _ilri_remember(self):
        """The dashboard (or another page) shows this event: the Show menu opens it from now on."""
        self.ensure_one()
        settings = self.env['res.users.settings'].sudo()._find_or_create_for_user(self.env.user)
        if settings.ilri_event_id != self:
            settings.ilri_event_id = self.id

    @api.model
    def _ilri_current_event(self):
        """The user's current event, or an empty recordset when they must pick one."""
        settings = self.env['res.users.settings'].sudo()._find_or_create_for_user(self.env.user)
        event = settings.ilri_event_id.exists()
        if event:
            return self.browse(event.id)
        candidates = self._ilri_pickable_events()
        if len(candidates) == 1:
            return candidates
        if not candidates:
            selector = self.ilri_dashboard_events()
            return self.browse(selector['default_id'] or []).exists()
        return self.browse()

    @api.model
    def _ilri_pickable_events(self):
        """Upcoming and ongoing events, soonest first."""
        now = fields.Datetime.now()
        return self.search(['|', ('date_end', '>=', now), ('date_end', '=', False)], order='date_begin, id')

    @api.model
    def _ilri_show(self, target):
        """The action of a Show menu entry for the current event, or the picker when there is none."""
        if target in ('presenter', 'rundown', 'presenter_log') or target.startswith('awards'):
            self._ilri_check_presenter()
        elif not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event staff can open the big screen."))
        event = self._ilri_current_event()
        if not event:
            return {'type': 'ir.actions.act_window', 'name': _("Which event?"), 'res_model': 'ilri.show.picker',
                    'view_mode': 'form', 'views': [(False, 'form')], 'target': 'new',
                    'context': {'default_target': target}}
        return event._ilri_show_open(target)

    def _ilri_show_open(self, target):
        self.ensure_one()
        if target == 'presenter':
            return self.action_ilri_open_presenter()
        if target == 'screen':
            return self.action_ilri_open_screen()
        if target == 'awards':
            return self.action_ilri_open_presenter('service')
        if target == 'awards_list':
            return self.action_ilri_service_awards()
        if target == 'tiers':
            return self.action_ilri_service_tiers()
        if target == 'settings':
            return self.action_ilri_screen_settings()
        if target == 'rundown':
            return self.action_ilri_rundown()
        if target == 'presenter_log':
            return self.action_ilri_presenter_log()
        if target in CONTENT_TARGETS:
            return self.action_ilri_screen_content(CONTENT_TARGETS[target])
        raise UserError(_("Unknown entry."))

    # ------------------------------------------------------------ presenter and big screen

    def _ilri_present_path(self, kind=None, record_id=None):
        self.ensure_one()
        path = '/event/%s/present' % self.env['ir.http']._slug(self)
        if kind == 'service':
            return path + '?kind=service&id=0'
        if kind in ('vote', 'raffle') and record_id:
            return path + '?kind=%s&id=%d' % (kind, int(record_id))
        return path

    def action_ilri_open_presenter(self, kind=None, record_id=None):
        """The presenter in a new tab (event managers), opened at an item when one is given."""
        self.ensure_one()
        self._ilri_check_presenter()
        self._ilri_remember()
        return {'type': 'ir.actions.act_url', 'url': self._ilri_present_path(kind, record_id), 'target': 'new'}

    def action_ilri_open_screen(self):
        """The big screen launcher (a dialog)."""
        self.ensure_one()
        if not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event staff can open the big screen."))
        self._ilri_remember()
        return {'type': 'ir.actions.client', 'tag': 'ilri_screen_launcher', 'name': _("Big screen"),
                'target': 'new', 'params': {'event_id': self.id}}

    def ilri_launcher_state(self):
        """What the launcher shows; it asks again every few seconds (the displays)."""
        self.ensure_one()
        if not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event staff can open the big screen."))
        manager = self.env.user.has_group('event.group_event_manager')
        base = self.get_base_url()
        url = base + self._ilri_screen_url()
        now = fields.Datetime.now()
        rows = self.env['ilri.screen.display'].sudo().search(
            [('event_id', '=', self.id), ('last_seen', '>=', now - timedelta(seconds=RECENT_DISPLAYS))],
            order='last_seen desc')
        displays = [{'id': row.id, 'name': _("Display %s", row.client[:5].upper()),
                     'connected': row.last_seen >= now - timedelta(seconds=DISPLAY_WINDOW),
                     'seconds': int((now - row.last_seen).total_seconds())} for row in rows]
        state = {
            'event': {'id': self.id, 'name': self.name},
            'url': url, 'qr': qr_src(url),
            'displays': displays, 'connected': sum(d['connected'] for d in displays),
            'can_manage': manager,
        }
        if manager:
            present = base + self._ilri_present_path()
            state.update(present_url=present, present_qr=qr_src(present))
        return state

    def ilri_launcher_regenerate(self):
        """A new display link: the old one stops at once, and its displays no longer count."""
        self.ensure_one()
        self.ilri_screen_new_key()
        self.env['ilri.screen.display'].sudo().search([('event_id', '=', self.id)]).unlink()
        return self.ilri_launcher_state()

    @api.model
    def ilri_pending_approvals(self):
        """The count next to Show › Approvals: posts of the current event waiting for approval."""
        if not self.env.user.has_group('event.group_event_manager'):
            return 0
        event = self._ilri_current_event()
        domain = [('state', '=', 'pending')] + ([('event_id', '=', event.id)] if event else [])
        return self.env['event.screen.post'].sudo().search_count(domain)


class EventServiceHonoree(models.Model):
    _inherit = 'event.service.honoree'

    @api.model
    def action_ilri_present_awards(self):
        """Long service awards list › Present awards: the presenter at the awards' title step."""
        event = self.event_id[:1] or self.env['event.event'].browse(
            self.env.context.get('default_event_id') or []).exists()
        if event:
            return event.action_ilri_open_presenter('service')
        return self.env['event.event']._ilri_show('awards')


class IlriShowPicker(models.TransientModel):
    """Which event? Asked when the Show menu has no current event."""
    _name = 'ilri.show.picker'
    _description = 'Pick the event to show'

    target = fields.Char(required=True)
    event_id = fields.Many2one('event.event', 'Event', required=True,
                               domain=lambda self: [('id', 'in', self.env['event.event']._ilri_pickable_events().ids)])

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        if 'event_id' in fields_list and not values.get('event_id'):
            values['event_id'] = self.env['event.event']._ilri_pickable_events()[:1].id
        return values

    def action_continue(self):
        self.ensure_one()
        self.event_id._ilri_remember()
        return self.event_id._ilri_show_open(self.target)
