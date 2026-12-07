import base64
import csv
import io
import re

from markupsafe import Markup, escape

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import email_normalize

from ..models.event_registration import ilri_parse_drink, ilri_parse_meal

# Normalised header (lowercase, non-alphanumerics collapsed to one space) -> target column.
HEADER_ALIASES = {
    'name': {'name', 'names', 'full name', 'fullname', 'attendee', 'attendee name', 'participant',
             'participant name', 'staff name', 'guest name'},
    'first_name': {'first name', 'firstname', 'given name', 'first'},
    'last_name': {'last name', 'lastname', 'surname', 'family name', 'last'},
    'email': {'email', 'e mail', 'email address', 'e mail address', 'mail', 'work email', 'cgiar email',
              'staff email', 'official email'},
    'phone': {'phone', 'phone number', 'mobile', 'mobile number', 'telephone', 'tel', 'cell', 'cell phone'},
    'company': {'company', 'company name', 'organization', 'organisation', 'institution', 'center', 'centre'},
    'department': {'department', 'program', 'programme', 'program department', 'programme department',
                   'department program', 'unit', 'division', 'team', 'program unit'},
    'dietary': {'dietary preference', 'dietary preferences', 'dietary requirement', 'dietary requirements',
                'diet', 'meal preference', 'food preference', 'dietary'},
    'beverage': {'beverage preference', 'beverage preferences', 'beverage', 'drink preference',
                 'drinks preference', 'drink'},
    'ticket': {'ticket', 'ticket type', 'registration type', 'category'},
}
MAX_HEADER_SCAN = 10   # header may sit below a title row or two


def _norm_header(value):
    return re.sub(r'[^a-z0-9]+', ' ', str(value or '').lower()).strip()


def _cell_text(value):
    """Spreadsheet cell -> clean string. Phone numbers often arrive as floats (254700000000.0)."""
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return re.sub(r'\s+', ' ', str(value)).strip()


class EventAttendeeImport(models.TransientModel):
    _name = 'ilri.event.attendee.import'
    _description = 'Import Event Attendees'

    event_id = fields.Many2one('event.event', 'Event', required=True, ondelete='cascade')
    file = fields.Binary('File', required=True, attachment=False)
    filename = fields.Char('File Name')
    default_ticket_id = fields.Many2one(
        'event.event.ticket', 'Default Ticket', domain="[('event_id', '=', event_id)]",
        help="Used for rows that have no ticket type column or leave it empty.")
    send_email = fields.Boolean(
        'Send confirmation email with ticket',
        help="Emails each imported attendee the event's registration confirmation with the PDF ticket. "
             "Emails are queued and sent in the background. Leave unticked to import silently "
             "(reminder emails scheduled before the event still go to all attendees).")
    update_existing = fields.Boolean(
        'Update existing attendees', default=True,
        help="For people already registered (same email, or same name when there is no email), fill in "
             "details that are still empty (phone, company, department, preferences). Never overwrites.")
    state = fields.Selection([('draft', 'Draft'), ('checked', 'Checked'), ('done', 'Done')], default='draft')
    summary = fields.Html('Summary', readonly=True, sanitize=False)
    imported_count = fields.Integer(readonly=True)
    updated_count = fields.Integer(readonly=True)

    @api.onchange('file')
    def _onchange_file(self):
        self.state = 'draft'
        self.summary = False

    # ------------------------------------------------------------
    # Parsing
    # ------------------------------------------------------------

    def _read_rows(self):
        """Return the uploaded file as a list of rows (lists of strings), any format."""
        self.ensure_one()
        if not self.file:
            raise UserError(_("Please upload a CSV or Excel file."))
        data = base64.b64decode(self.file)
        name = (self.filename or '').lower()
        if name.endswith('.xlsx') or data[:2] == b'PK':
            return self._read_xlsx(data)
        if name.endswith('.xls') or data[:4] == b'\xd0\xcf\x11\xe0':
            return self._read_xls(data)
        return self._read_csv(data)

    def _read_csv(self, data):
        for encoding in ('utf-8-sig', 'cp1252'):
            try:
                text = data.decode(encoding)
                break
            except UnicodeDecodeError:
                continue
        # Pick the separator that appears most in the first lines. More robust than
        # csv.Sniffer when a title line sits above the header.
        sample = text.splitlines()[:MAX_HEADER_SCAN + 5]
        delimiter = max(',;\t|', key=lambda d: sum(line.count(d) for line in sample))
        return [[_cell_text(cell) for cell in row] for row in csv.reader(io.StringIO(text), delimiter=delimiter)]

    def _read_xlsx(self, data):
        try:
            import openpyxl
        except ImportError as error:
            raise UserError(_("Reading .xlsx files needs the Python package openpyxl.")) from error
        try:
            workbook = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception as error:
            raise UserError(_("This file could not be read as an Excel workbook: %s", error)) from error
        sheet = workbook.worksheets[0]
        rows = [[_cell_text(cell) for cell in row] for row in sheet.iter_rows(values_only=True)]
        workbook.close()
        return rows

    def _read_xls(self, data):
        try:
            import xlrd
        except ImportError as error:
            raise UserError(_("Reading .xls files needs the Python package xlrd. Save the file as .xlsx or .csv.")) from error
        try:
            sheet = xlrd.open_workbook(file_contents=data).sheet_by_index(0)
        except Exception as error:
            raise UserError(_("This file could not be read as an Excel workbook: %s", error)) from error
        return [[_cell_text(cell) for cell in sheet.row_values(i)] for i in range(sheet.nrows)]

    def _map_header(self, rows):
        """Find the header row and map our columns to their indexes.
        :return: (header row index, {column: index})"""
        for header_index, row in enumerate(rows[:MAX_HEADER_SCAN]):
            mapping = {}
            for index, cell in enumerate(row):
                normalized = _norm_header(cell)
                for column, aliases in HEADER_ALIASES.items():
                    if normalized in aliases and column not in mapping:
                        mapping[column] = index
            has_name = 'name' in mapping or 'first_name' in mapping
            if has_name or 'email' in mapping:
                if not has_name:
                    raise UserError(_("The file has an Email column but no Name column "
                                      "(accepted: Name, Full Name, or First Name + Last Name)."))
                return header_index, mapping
        raise UserError(_(
            "No header row found. The first rows must contain column titles such as "
            "Name, Email, Phone, Company, Ticket Type."))

    # ------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------

    def _prepare_rows(self):
        """Parse and validate the file.

        :return: (to_create, to_update, issues) where to_create is a list of (row number, vals),
            to_update a list of (row number, registration, vals) filling empty fields of people
            already registered, and issues a list of (row number, name, email, message).
        """
        self.ensure_one()
        rows = self._read_rows()
        header_index, cols = self._map_header(rows)

        def cell(row, column):
            index = cols.get(column)
            return row[index] if index is not None and index < len(row) else ''

        event = self.event_id
        existing = self.env['event.registration'].with_context(active_test=False).search([
            ('event_id', '=', event.id), ('state', '!=', 'cancel'),
        ])
        by_email = {email_normalize(r.email): r for r in existing if r.email and email_normalize(r.email)}
        by_name = {(r.name or '').strip().lower(): r for r in existing if not r.email}
        tickets = {t.name.strip().lower(): t for t in event.event_ticket_ids}

        file_emails, file_names = {}, {}   # value -> first row number in this file
        to_create, to_update, issues = [], [], []
        notes = []   # rows imported with a preference "Not specified"
        meal_labels = {re.sub(r'[^a-z]', '', label.lower()): code for code, label in event._ilri_options('meal')}
        drink_labels = {re.sub(r'[^a-z]', '', label.lower()): code for code, label in event._ilri_options('drink')}

        def preferences(row_number, row, name, raw_email):
            values, missing = {}, []
            for column, field, parse, labels, word in (
                    ('dietary', 'meal_preference', ilri_parse_meal, meal_labels, _('Dietary')),
                    ('beverage', 'drink_preference', ilri_parse_drink, drink_labels, _('Beverage'))):
                text = cell(row, column)
                code = labels.get(re.sub(r'[^a-z]', '', text.lower())) or parse(text)
                values[field] = code or False
                if not code:
                    missing.append(_("%(what)s: '%(value)s' not recognised", what=word, value=text) if text
                                   else _("%s: missing", word))
            if missing:
                notes.append((row_number, name, raw_email, ' · '.join(missing)))
            return values

        for offset, row in enumerate(rows[header_index + 1:], start=header_index + 2):
            if not any(row):
                continue
            name = cell(row, 'name') or ' '.join(filter(None, (cell(row, 'first_name'), cell(row, 'last_name'))))
            raw_email = cell(row, 'email')
            if not name:
                issues.append((offset, name, raw_email, _("Missing name")))
                continue
            email = email_normalize(raw_email) if raw_email else False
            if raw_email and not email:
                issues.append((offset, name, raw_email, _("Invalid email address")))
                continue
            # A repeated person within the file is always reported (first row wins), before
            # any match against existing attendees, so a later row can never overwrite it.
            if email:
                if email in file_emails:
                    issues.append((offset, name, raw_email, _("Duplicate of row %s in this file (same email)", file_emails[email])))
                    continue
                file_emails[email] = offset
                if email in by_email:
                    self._queue_update(to_update, issues, offset, by_email[email], row, cell, name, raw_email,
                                       _("Already registered for this event (same email)"))
                    continue
            else:
                key = name.lower()
                if key in file_names:
                    issues.append((offset, name, raw_email, _("Duplicate of row %s in this file (same name, no email)", file_names[key])))
                    continue
                file_names[key] = offset
                if key in by_name:
                    self._queue_update(to_update, issues, offset, by_name[key], row, cell, name, raw_email,
                                       _("Already registered for this event (same name, no email)"))
                    continue

            ticket = self.default_ticket_id
            ticket_name = cell(row, 'ticket')
            if ticket_name:
                ticket = tickets.get(ticket_name.lower())
                if not ticket:
                    issues.append((offset, name, raw_email, _("Unknown ticket type '%s'", ticket_name)))
                    continue

            to_create.append((offset, {
                'event_id': event.id,
                'name': name,
                'email': raw_email or False,
                'phone': cell(row, 'phone') or False,
                'company_name': cell(row, 'company') or False,
                'department': cell(row, 'department') or False,
                **preferences(offset, row, name, raw_email),
                'event_ticket_id': ticket.id or False,
                'state': 'open',
                'ilri_imported': True,
                'ilri_source': 'import',
            }))
        return to_create, to_update, issues, notes

    def _queue_update(self, to_update, issues, row_number, registration, row, cell, name, raw_email, reason):
        """Existing attendee: fill its empty fields from the row (if enabled), else report the skip."""
        if self.update_existing:
            values = {
                'phone': cell(row, 'phone'),
                'company_name': cell(row, 'company'),
                'department': cell(row, 'department'),
                'meal_preference': ilri_parse_meal(cell(row, 'dietary')),
                'drink_preference': ilri_parse_drink(cell(row, 'beverage')),
            }
            vals = {field: value for field, value in values.items() if value and not registration[field]}
            if vals:
                to_update.append((row_number, registration, vals))
                return
        issues.append((row_number, name, raw_email, reason))

    # ------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------

    def _reopen(self):
        return {
            'type': 'ir.actions.act_window',
            'res_model': self._name,
            'res_id': self.id,
            'view_mode': 'form',
            'target': 'new',
            'name': _('Import Attendees'),
        }

    def _summary_html(self, headline, issues, ok, notes=None):
        html = Markup('<div class="alert {cls} mb-2" role="status">{headline}</div>').format(
            cls='alert-success' if ok else 'alert-warning', headline=headline)
        notes = notes or []
        if notes:
            body = Markup('').join(
                Markup('<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>').format(row, name, email, message)
                for row, name, email, message in notes)
            html += Markup(
                '<p class="mb-1"><b>{title}</b></p>'
                '<table class="table table-sm o_ilri_import_issues">'
                '<thead><tr><th>Row</th><th>Name</th><th>Email</th><th>Preference</th></tr></thead>'
                '<tbody>{body}</tbody></table>'
            ).format(title=_('Imported with a preference "Not specified" (%s)', len(notes)), body=body)
        if issues:
            body = Markup('').join(
                Markup('<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td></tr>').format(row, name, email, message)
                for row, name, email, message in issues
            )
            html += Markup(
                '<p class="mb-1"><b>{title}</b></p>'
                '<table class="table table-sm o_ilri_import_issues">'
                '<thead><tr><th>Row</th><th>Name</th><th>Email</th><th>Reason</th></tr></thead>'
                '<tbody>{body}</tbody></table>'
            ).format(title=_('Skipped rows'), body=body)
        return html

    def action_check(self):
        self.ensure_one()
        to_create, to_update, issues, notes = self._prepare_rows()
        headline = _("%(ok)s attendee(s) ready to import, %(upd)s existing attendee(s) will be updated, "
                     "%(bad)s row(s) will be skipped.",
                     ok=len(to_create), upd=len(to_update), bad=len(issues))
        self.write({'state': 'checked', 'summary': self._summary_html(headline, issues, ok=not issues, notes=notes)})
        return self._reopen()

    def action_import(self):
        self.ensure_one()
        to_create, to_update, issues, notes = self._prepare_rows()
        for _row, registration, vals in to_update:
            registration.write(vals)
        Registration = self.env['event.registration'].with_context(ilri_skip_mail_schedulers=True)
        created = self.env['event.registration']
        for row, vals in to_create:
            try:
                with self.env.cr.savepoint():
                    created |= Registration.create(vals)
            except (ValidationError, UserError) as error:
                issues.append((row, vals['name'], vals['email'] or '', str(error)))
        issues.sort()

        self._handle_confirmation_emails(created)
        if self.send_email and created:
            mail_note = _("Confirmation emails are queued and will be sent in the background.")
        else:
            mail_note = _("No confirmation emails were sent.")
        headline = _("%(ok)s attendee(s) imported, %(upd)s existing attendee(s) updated, %(bad)s row(s) skipped. %(mail)s",
                     ok=len(created), upd=len(to_update), bad=len(issues), mail=mail_note)
        self.write({
            'state': 'done',
            'imported_count': len(created),
            'updated_count': len(to_update),
            'summary': self._summary_html(headline, issues, ok=not issues, notes=notes),
        })
        return self._reopen()

    def _handle_confirmation_emails(self, registrations):
        """Imports bypass the synchronous 'after each registration' schedulers (they would
        render one PDF ticket per row inside the import). Either hand the work to the
        scheduler cron, or mark these attendees as done for those schedulers so the cron
        never emails them."""
        if not registrations:
            return
        schedulers = self.env['event.mail'].sudo().search([
            ('event_id', '=', self.event_id.id), ('interval_type', '=', 'after_sub'),
        ])
        if not schedulers:
            return
        if self.send_email:
            self.env.ref('event.event_mail_scheduler')._trigger()
            self.env.ref('mail.ir_cron_mail_scheduler_action')._trigger()
        else:
            self.env['event.mail.registration'].sudo().create([
                {'scheduler_id': scheduler.id, 'registration_id': registration.id, 'mail_sent': True}
                for scheduler in schedulers for registration in registrations
            ])

    def action_view_attendees(self):
        self.ensure_one()
        action = self.env['ir.actions.act_window']._for_xml_id('event.event_registration_action_tree')
        action['domain'] = [('event_id', '=', self.event_id.id)]
        action['context'] = {'default_event_id': self.event_id.id}
        return action
