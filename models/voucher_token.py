"""Random tokens behind the QR codes: every QR encodes https://<base url>/v/<token>.

A token says nothing about the ticket (no sequential id, no ticket number). "Regenerate QR codes"
archives an attendee's tokens and makes new ones, so the old codes stop working at once.
"""
import re
import secrets
import string

from odoo import _, api, fields, models
from odoo.exceptions import AccessError

ALPHABET = string.ascii_letters + string.digits
TOKEN_LENGTH = 10
# a token anywhere a scanner may deliver it: bare, or at the end of a /v/ link
TOKEN_RE = re.compile(r'^(?:[a-z][a-z0-9+.-]*://[^/\s]+)?(?:/v/)?([A-Za-z0-9]{%d})/?$' % TOKEN_LENGTH)
# the 5-digit short code printed under each QR, typed by staff when a QR will not scan
SHORT_CODE_RE = re.compile(r'^\d{5}$')
TOKEN_KINDS = [('admit', 'Admission'), ('meal', 'Meal'), ('drinks', 'Drinks'), ('all', 'Meal + Drinks')]
# the voucher suffix redeem() understands for each kind (the old plain codes)
KIND_SUFFIX = {'admit': '', 'meal': '-MEAL', 'drinks': '-DRINKS', 'all': '-ALL'}


def new_token():
    while True:
        token = ''.join(secrets.choice(ALPHABET) for _i in range(TOKEN_LENGTH))
        # at least one letter: a token never looks like Odoo's numeric registration barcodes
        if not token.isdigit():
            return token


def new_short_code(taken):
    """A 5-digit code (10000-99999) that is not in taken."""
    if len(taken) >= 85000:
        raise ValueError("No 5-digit short codes left.")
    while True:
        code = str(10000 + secrets.randbelow(90000))
        if code not in taken:
            return code


def parse_token(code):
    """The token in a scanned value (a /v/<token> link or a bare token), or None."""
    match = TOKEN_RE.match((code or '').strip())
    return match.group(1) if match else None


class IlriVoucherToken(models.Model):
    _name = 'ilri.voucher.token'
    _description = 'Voucher QR Token'
    _order = 'registration_id, kind, number, id'
    _rec_name = 'token'

    token = fields.Char('Token', required=True, readonly=True, index=True, copy=False,
                        default=lambda self: new_token())
    registration_id = fields.Many2one('event.registration', 'Attendee', required=True, index=True,
                                      ondelete='cascade', readonly=True)
    event_id = fields.Many2one(related='registration_id.event_id', store=True, index=True)
    kind = fields.Selection(TOKEN_KINDS, 'Voucher', required=True, readonly=True)
    short_code = fields.Char('Short Code', readonly=True, index=True, copy=False,
                             help="5 digits printed under the QR code. Staff type it when the QR will not scan; "
                                  "the public QR link uses the long token.")
    number = fields.Integer('Drink No.', readonly=True, help="For one-voucher-per-drink tickets: 1, 2, ...")
    active = fields.Boolean('Active', default=True, readonly=True)
    created_at = fields.Datetime('Created', default=fields.Datetime.now, readonly=True)
    revoked_at = fields.Datetime('Revoked', readonly=True)
    view_count = fields.Integer('Public Page Views', readonly=True,
                                help="How often the public status page of this code was opened.")
    last_viewed_at = fields.Datetime('Last Viewed', readonly=True)

    _sql_constraints = [('token_unique', 'unique(token)', 'QR tokens must be unique.'),
                        ('short_code_unique', 'unique(short_code)', 'Short codes must be unique.')]

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and not self.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can create QR codes."))
        if any(not vals.get('short_code') for vals in vals_list):
            taken = self._ilri_taken_short_codes()
            for vals in vals_list:
                if not vals.get('short_code'):
                    vals['short_code'] = new_short_code(taken)
                    taken.add(vals['short_code'])
        return super().create(vals_list)

    @api.model
    def _ilri_taken_short_codes(self):
        # never reused, archived codes included: an old ticket's code must not open someone else's voucher
        self.env.cr.execute("SELECT short_code FROM ilri_voucher_token WHERE short_code IS NOT NULL")
        return {row[0] for row in self.env.cr.fetchall()}

    @api.model
    def _ilri_fill_short_codes(self):
        """Give a short code to every token that has none (tokens made before short codes)."""
        taken = self._ilri_taken_short_codes()
        self.env.cr.execute("SELECT id FROM ilri_voucher_token WHERE short_code IS NULL ORDER BY id")
        ids = [row[0] for row in self.env.cr.fetchall()]
        for token_id in ids:
            code = new_short_code(taken)
            taken.add(code)
            self.env.cr.execute("UPDATE ilri_voucher_token SET short_code = %s WHERE id = %s", [code, token_id])
        self.invalidate_model(['short_code'])
        return len(ids)

    def write(self, vals):
        if not self.env.su and not self.env.user._is_system():
            raise AccessError(_("QR codes cannot be changed; regenerate them instead."))
        return super().write(vals)

    def _ilri_legacy_code(self):
        """The plain code redeem() parses for this token."""
        self.ensure_one()
        barcode = self.registration_id.barcode or ''
        if self.kind == 'drinks' and self.number:
            return '%s-D%s' % (barcode, self.number)
        return barcode + KIND_SUFFIX[self.kind]

    def _ilri_url(self):
        self.ensure_one()
        return '%s/v/%s' % (self.registration_id.get_base_url().rstrip('/'), self.token)

    def _ilri_count_view(self):
        """Count a public page view without touching write_date or racing other views."""
        if self:
            self.env.cr.execute(
                "UPDATE ilri_voucher_token SET view_count = COALESCE(view_count, 0) + 1, last_viewed_at = now() at time zone 'UTC' "
                "WHERE id IN %s", [tuple(self.ids)])
            self.invalidate_recordset(['view_count', 'last_viewed_at'])

    @api.model
    def _ilri_find_short_code(self, code):
        """The token with this 5-digit short code (archived ones too, so a replaced ticket says so)."""
        code = (code or '').strip()
        if not SHORT_CODE_RE.match(code):
            return self.browse()
        return self.sudo().with_context(active_test=False).search([('short_code', '=', code)], limit=1)

    @api.model
    def _ilri_find(self, token, active_only=False):
        """The token record; a short code typed in the wrong case is accepted when only one token matches."""
        Token = self.sudo().with_context(active_test=False)
        domain = [('active', 'in', (True,) if active_only else (True, False))]
        record = Token.search([('token', '=', token)] + domain, limit=1)
        if not record and token and len(token) == TOKEN_LENGTH:
            matches = Token.search([('token', '=ilike', token)] + domain, limit=2)
            record = matches if len(matches) == 1 else Token.browse()
        return record
