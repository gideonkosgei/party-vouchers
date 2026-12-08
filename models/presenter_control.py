"""Several presenters, one driver.

Every open presenter page is a session (a random key the page keeps for the tab, the signed-in manager, the
device). Exactly one session drives: its commands change the big screen; every other session follows: it sees
every change live and its controls are disabled. The driver is stored on the event (ilri_presenter_id,
ilri_driver_session, ilri_driver_since) and every command carries its session key: the server refuses a
command from any other session, even from the same person on another device.

Control changes hands by:
    offer       the driver offers it to a follower ("Hand over ▾"); the follower accepts
    ask         a follower asks; the driver allows it (or "Not now")
    owner       the driver hands over to the presenter of the next segment (an offer with the segment)
    emergency   a follower takes over at once, after confirming; the previous driver becomes a follower and is
                told who took over
    takeover    the driver stopped polling for 20 s: followers see "Presenter disconnected · Take over"
Every change of driver is logged (Show › Presenter log).
"""
import json
import re
import time
from datetime import timedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError

DRIVER_TIMEOUT = 20       # seconds without a poll from the driver: disconnected, followers may take over
DRIVER_ABANDONED = 600    # ten minutes: the driver left; the next presenter to open the page drives
SESSION_WINDOW = 30       # a session that polled in the last 30 s is "in the presenter"
REQUEST_SECONDS = 60      # an offer or a request waits a minute for its answer
NOTICE_SECONDS = 120


def initials(name):
    parts = [p for p in (name or '').split() if p[:1].isalpha()]
    return ((parts[0][0] + (parts[-1][0] if len(parts) > 1 else '')) if parts else '?').upper()


def device_name(user_agent):
    """A short device label from the browser's user agent: 'iPhone · Safari', 'Windows · Edge'."""
    ua = user_agent or ''
    system = next((label for pattern, label in (
        (r'iPhone', 'iPhone'), (r'iPad', 'iPad'), (r'Android.*Mobile', 'Android phone'), (r'Android', 'Android tablet'),
        (r'Windows', 'Windows'), (r'Macintosh|Mac OS X', 'Mac'), (r'CrOS', 'Chromebook'), (r'Linux', 'Linux'),
    ) if re.search(pattern, ua)), '')
    browser = next((label for pattern, label in (
        (r'Edg/', 'Edge'), (r'OPR/', 'Opera'), (r'Firefox/|FxiOS', 'Firefox'), (r'Chrome/|CriOS', 'Chrome'),
        (r'Safari/', 'Safari'),
    ) if re.search(pattern, ua)), '')
    return ' · '.join(filter(None, [system, browser])) or 'Browser'


class IlriPresenterSession(models.Model):
    """An open presenter page (one per browser tab), seen at its last poll."""
    _name = 'ilri.presenter.session'
    _description = 'Presenter Session'
    _log_access = False
    _order = 'last_seen desc'

    event_id = fields.Many2one('event.event', required=True, index=True, ondelete='cascade')
    key = fields.Char(required=True)
    user_id = fields.Many2one('res.users', required=True, ondelete='cascade')
    device = fields.Char()
    last_seen = fields.Datetime(required=True, index=True)

    _sql_constraints = [('event_key_unique', 'UNIQUE(event_id, key)', 'One row per presenter session.')]

    @api.model
    def _ilri_seen(self, event, key, user, device):
        self.env.cr.execute("""
            INSERT INTO ilri_presenter_session (event_id, key, user_id, device, last_seen) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (event_id, key) DO UPDATE SET last_seen = EXCLUDED.last_seen, user_id = EXCLUDED.user_id,
                device = COALESCE(NULLIF(EXCLUDED.device, ''), ilri_presenter_session.device)
        """, [event.id, key, user.id, (device or '')[:60], fields.Datetime.now()])

    @api.autovacuum
    def _gc_old_sessions(self):
        self.sudo().search([('last_seen', '<', fields.Datetime.now() - timedelta(days=1))]).unlink()


class IlriPresenterLog(models.Model):
    """Who drove the presenter when: every claim, handover and takeover."""
    _name = 'ilri.presenter.log'
    _description = 'Presenter Log'
    _order = 'id desc'

    event_id = fields.Many2one('event.event', 'Event', required=True, index=True, ondelete='cascade')
    kind = fields.Selection([
        ('claim', 'Started presenting'), ('offer', 'Handed over'), ('ask', 'Asked and allowed'),
        ('owner', 'Handed over for a segment'), ('emergency', 'Took over (emergency)'),
        ('takeover', 'Took over (disconnected)'), ('declined', 'Handover declined'), ('denied', 'Request declined'),
    ], 'What', required=True)
    from_user_id = fields.Many2one('res.users', 'From')
    to_user_id = fields.Many2one('res.users', 'To')
    from_device = fields.Char('From device')
    to_device = fields.Char('To device')
    segment_id = fields.Many2one('event.rundown.segment', 'Segment', ondelete='set null')
    note = fields.Char('Note')


class EventEventPresenterControl(models.Model):
    _inherit = 'event.event'

    ilri_driver_session = fields.Char('Presenting session', copy=False)
    ilri_driver_since = fields.Datetime('Presenting since', copy=False)
    ilri_handover = fields.Char('Handover', copy=False, help="A pending offer or request (JSON).")
    ilri_driver_notice = fields.Char('Presenter notice', copy=False, help="Told to a session once (JSON).")
    ilri_presenter_log_ids = fields.One2many('ilri.presenter.log', 'event_id', 'Presenter log')

    # ------------------------------------------------------------ sessions

    def _ilri_session_key(self, session=None):
        """The caller's session key; calls without one (the backend, tests) count as one session per user."""
        key = re.sub(r'[^\w-]', '', session or '')[:40]
        return key if len(key) >= 8 else 'user-%s' % self.env.uid

    def _ilri_sessions(self):
        """Sessions in the presenter now (polled in the last 30 s), the most recent first."""
        since = fields.Datetime.now() - timedelta(seconds=SESSION_WINDOW)
        return self.env['ilri.presenter.session'].sudo().search(
            [('event_id', '=', self.id), ('last_seen', '>=', since)], order='last_seen desc, id')

    def _ilri_session_of(self, key):
        return self.env['ilri.presenter.session'].sudo().search(
            [('event_id', '=', self.id), ('key', '=', key)], limit=1)

    def _ilri_driver_age(self):
        """Seconds since the driver's last poll (None: nobody drives)."""
        event = self.sudo()
        if not event.ilri_presenter_id or not event.ilri_driver_session or not event.ilri_presenter_seen:
            return None
        return (fields.Datetime.now() - event.ilri_presenter_seen).total_seconds()

    def _ilri_set_driver(self, key, user, kind=None, previous=None, segment=None, note=None):
        """key drives from now on; logged (kind) with the previous driver."""
        event = self.sudo()
        previous_user = event.ilri_presenter_id
        previous_key = event.ilri_driver_session
        now = fields.Datetime.now()
        event.write({'ilri_presenter_id': user.id, 'ilri_driver_session': key, 'ilri_driver_since': now,
                     'ilri_presenter_seen': now, 'ilri_handover': False})
        if kind:
            self.env['ilri.presenter.log'].sudo().create({
                'event_id': event.id, 'kind': kind, 'from_user_id': previous_user.id or False, 'to_user_id': user.id,
                'from_device': self._ilri_session_of(previous_key).device if previous_key else False,
                'to_device': self._ilri_session_of(key).device, 'segment_id': segment.id if segment else False,
                'note': note or False})
        return previous_key

    def _ilri_notify(self, key, text):
        self.sudo().ilri_driver_notice = json.dumps({'to': key, 'text': text, 'at': time.time()})

    # ------------------------------------------------------------ control

    def _ilri_presenter_holder(self):
        """The manager presenting now (their session polled in the last 20 s), or an empty recordset."""
        self.ensure_one()
        age = self._ilri_driver_age()
        if age is not None and age <= DRIVER_TIMEOUT:
            return self.sudo().ilri_presenter_id
        return self.env['res.users']

    def _ilri_presenter_touch(self, take=False, session=None, device=None):
        """The heartbeat of a presenter page: records the session; nobody drives (or the driver left ten
        minutes ago): this session drives. take=True: take over at once (emergency, logged). Returns whether
        this session drives."""
        self.ensure_one()
        self._ilri_check_manager()
        event = self.sudo()
        key = self._ilri_session_key(session)
        user = self.env.user
        self.env['ilri.presenter.session'].sudo()._ilri_seen(self, key, user, device)
        age = self._ilri_driver_age()
        mine = event.ilri_driver_session == key and event.ilri_presenter_id == user
        if not mine and (take or age is None or age > DRIVER_ABANDONED):
            previous = self._ilri_set_driver(key, user, 'emergency' if take and age is not None else 'claim')
            if take and previous and previous != key:
                self._ilri_notify(previous, _("%(name)s took over at %(time)s. You are following now.",
                                              name=user.name, time=self._ilri_local_now().strftime('%H:%M')))
            return True
        if mine and (not event.ilri_presenter_seen or
                     event.ilri_presenter_seen < fields.Datetime.now() - timedelta(seconds=3)):
            event.ilri_presenter_seen = fields.Datetime.now()
        return mine

    def _ilri_presenter_require(self, session=None, device=None):
        if not self._ilri_presenter_touch(session=session, device=device):
            holder = self.sudo().ilri_presenter_id
            raise UserError(_("%s is presenting. Ask to present, or take over, first.", holder.name or _("Someone")))

    def _ilri_handover_state(self):
        event = self.sudo()
        if not event.ilri_handover:
            return None
        try:
            handover = json.loads(event.ilri_handover)
        except ValueError:
            return None
        if time.time() - handover.get('at', 0) > REQUEST_SECONDS or handover.get('from_driver') and \
                handover.get('from') != event.ilri_driver_session:
            return None
        return handover

    def _ilri_control_action(self, action, session=None, value=None):
        """handover_offer (value: {to: session key}), handover_owner (value: {segment}), handover_accept,
        handover_decline, ask, allow, deny, emergency (value: {confirm}), takeover, notice_ok."""
        event = self.sudo()
        value = value if isinstance(value, dict) else {}
        key = self._ilri_session_key(session)
        user = self.env.user
        driving = event.ilri_driver_session == key and event.ilri_presenter_id == user
        handover = self._ilri_handover_state()
        Segment = self.env['event.rundown.segment'].sudo()
        if action in ('handover_offer', 'handover_owner'):
            if not driving:
                raise UserError(_("Only the presenter can hand over."))
            segment = Segment.browse(int(value.get('segment') or 0)).exists() if action == 'handover_owner' else Segment
            if action == 'handover_owner':
                if not segment or segment.event_id != self or not segment.presenter_user_id:
                    raise UserError(_("This segment has no presenter."))
                target = self._ilri_sessions().filtered(lambda s: s.user_id == segment.presenter_user_id and s.key != key)[:1]
                if not target:
                    raise UserError(_("%s hasn't opened the presenter.", segment.presenter_user_id.name))
            else:
                target = self._ilri_sessions().filtered(lambda s: s.key == value.get('to') and s.key != key)[:1]
                if not target:
                    raise UserError(_("This presenter left the page."))
            event.ilri_handover = json.dumps({
                'kind': 'owner' if segment else 'offer', 'from': key, 'from_driver': True, 'from_name': user.name,
                'to': target.key, 'to_name': target.user_id.name, 'segment': segment.id or False,
                'segment_title': segment.title or '', 'at': time.time()})
        elif action in ('handover_accept', 'handover_decline'):
            if not handover or handover['kind'] not in ('offer', 'owner') or handover['to'] != key:
                raise UserError(_("This handover is no longer open."))
            if action == 'handover_accept':
                self._ilri_set_driver(key, user, handover['kind'], segment=Segment.browse(handover['segment'] or []).exists())
                self._ilri_notify(handover['from'], _("%s is presenting now. You are following.", user.name))
            else:
                event.ilri_handover = False
                self._ilri_log('declined', event.ilri_presenter_id, user)
                self._ilri_notify(handover['from'], _("%s can't take over now.", user.name))
        elif action == 'ask':
            if driving:
                raise UserError(_("You are presenting already."))
            if self._ilri_driver_age() is None:
                return self._ilri_presenter_touch(session=session)
            event.ilri_handover = json.dumps({
                'kind': 'ask', 'from': key, 'from_name': user.name, 'to': event.ilri_driver_session,
                'to_name': event.ilri_presenter_id.name, 'at': time.time()})
        elif action in ('allow', 'deny'):
            if not driving or not handover or handover['kind'] != 'ask':
                raise UserError(_("This request is no longer open."))
            asker = self._ilri_session_of(handover['from'])
            if action == 'allow':
                if not asker:
                    raise UserError(_("This presenter left the page."))
                self._ilri_set_driver(asker.key, asker.user_id, 'ask')
                self._ilri_notify(asker.key, _("%s handed over to you. You are presenting.", user.name))
            else:
                event.ilri_handover = False
                self._ilri_log('denied', asker.user_id, user)
                self._ilri_notify(handover['from'], _("%s: not now. You'll see every change live.", user.name))
        elif action in ('emergency', 'take'):
            if action == 'emergency' and not value.get('confirm'):
                raise UserError(_("Confirm the takeover first."))
            if not driving:
                self._ilri_presenter_touch(take=True, session=session)
        elif action == 'takeover':
            age = self._ilri_driver_age()
            if driving:
                return True
            if age is not None and age <= DRIVER_TIMEOUT:
                raise UserError(_("%s is still connected. Ask to present, or take over (emergency).",
                                  event.ilri_presenter_id.name))
            previous = self._ilri_set_driver(key, user, 'takeover' if age is not None else 'claim')
            if previous:
                self._ilri_notify(previous, _("You were disconnected, so %s took over. You are following now.",
                                              user.name))
        elif action == 'notice_ok':
            event.ilri_driver_notice = False
        else:
            raise UserError(_("Unknown action."))
        return True

    def _ilri_log(self, kind, from_user, to_user):
        self.env['ilri.presenter.log'].sudo().create({'event_id': self.id, 'kind': kind,
                                                      'from_user_id': from_user.id or False,
                                                      'to_user_id': to_user.id or False})

    def _ilri_control_state(self, session=None):
        """control (mine, holder, role, driver, disconnected), people, handover (for this session), notice."""
        event = self.sudo()
        key = self._ilri_session_key(session)
        mine = event.ilri_driver_session == key and event.ilri_presenter_id == self.env.user
        age = self._ilri_driver_age()
        driver = event.ilri_presenter_id if age is not None else self.env['res.users']
        driver_session = self._ilri_session_of(event.ilri_driver_session) if driver else False
        people = []
        sessions = self._ilri_sessions()
        if driver_session and driver_session not in sessions:
            sessions = driver_session | sessions
        for s in sessions.sorted(lambda s: (s.key != event.ilri_driver_session, s.user_id.name or '', s.id)):
            drives = s.key == event.ilri_driver_session
            people.append({'key': s.key, 'name': s.user_id.name, 'initials': initials(s.user_id.name),
                           'device': s.device or '', 'role': 'driving' if drives else 'following',
                           'me': s.key == key, 'stale': drives and age is not None and age > DRIVER_TIMEOUT})
        handover = self._ilri_handover_state()
        mine_handover = False
        if handover and key in (handover.get('to'), handover.get('from')):
            mine_handover = dict(handover, incoming=handover.get('to') == key,
                                 seconds=max(int(REQUEST_SECONDS - (time.time() - handover['at'])), 0))
        notice = False
        if event.ilri_driver_notice:
            try:
                data = json.loads(event.ilri_driver_notice)
            except ValueError:
                data = {}
            if data.get('to') == key and time.time() - data.get('at', 0) < NOTICE_SECONDS:
                notice = data.get('text')
        return {
            'control': {
                'mine': mine, 'holder': driver.name if driver and (age or 0) <= DRIVER_TIMEOUT else '',
                'role': 'driving' if mine else 'following', 'session': key,
                'driver': {'name': driver.name, 'initials': initials(driver.name),
                           'device': driver_session.device if driver_session else '',
                           'since': self._ilri_hhmm(event.ilri_driver_since)} if driver else False,
                'disconnected': bool(driver) and not mine and age > DRIVER_TIMEOUT,
            },
            'people': people,
            'handover': mine_handover,
            'notice': notice,
        }
