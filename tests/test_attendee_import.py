import base64
import io
from datetime import datetime

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestAttendeeImport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['ir.default'].set('event.event', 'ilri_confirm_last_item', False)   # these tests serve on the scan
        # scans in a test run share one timestamp (no repeat-scan window), and test events lie in the future
        cls.classPatch(type(cls.env['ilri.voucher.redemption']), '_ilri_duplicate_window', lambda self, event=None: 0)
        cls.env['ir.default'].set('event.event', 'ilri_enforce_hours', False)
        cls.event = cls.env['event.event'].create({
            'name': 'Staff Party',
            'date_begin': datetime(2030, 12, 13, 7, 30),
            'date_end': datetime(2030, 12, 13, 20, 0),
        })
        cls.vip = cls.env['event.event.ticket'].create({'event_id': cls.event.id, 'name': 'VIP'})
        cls.env['event.registration'].create({
            'event_id': cls.event.id, 'name': 'Already Here', 'email': 'already@example.org',
        })
        # new events get Odoo's default "after each registration" confirmation scheduler
        cls.after_sub = cls.event.event_mail_ids.filtered(lambda m: m.interval_type == 'after_sub')
        assert cls.after_sub, "expected a default confirmation scheduler on new events"

    def _wizard(self, content, filename='attendees.csv', **values):
        if isinstance(content, str):
            content = content.encode()
        return self.env['ilri.event.attendee.import'].create(dict({
            'event_id': self.event.id,
            'file': base64.b64encode(content),
            'filename': filename,
        }, **values))

    def _attendees(self):
        return self.env['event.registration'].search([('event_id', '=', self.event.id)])

    def test_csv_import_with_issues(self):
        csv_content = (
            "Report generated 2030-11-01\n"                        # title row above the header
            "Full Name;E-mail Address;Mobile;Organisation;Ticket Type\n"
            "Amina Wanjiru;Amina.Wanjiru@example.org;254700000001;ILRI;\n"
            "Brian Otieno;brian@example.org;;ILRI;vip\n"            # ticket matched case-insensitively
            "Dup In File;amina.wanjiru@example.org;;;\n"            # duplicate of row 3
            "Old Friend;ALREADY@example.org;;;\n"                  # already registered
            ";nobody@example.org;;;\n"                              # no name
            "Bad Mail;not-an-email;;;\n"
            "Ghost;ghost@example.org;;;Platinum\n"                 # unknown ticket
            ";;;;\n"                                                # blank row ignored
        )
        wizard = self._wizard(csv_content)
        wizard.action_import()

        self.assertEqual(wizard.imported_count, 2)
        amina = self._attendees().filtered(lambda r: r.name == 'Amina Wanjiru')
        self.assertEqual(amina.state, 'open')
        self.assertEqual(amina.company_name, 'ILRI')
        self.assertTrue(amina.phone)
        brian = self._attendees().filtered(lambda r: r.name == 'Brian Otieno')
        self.assertEqual(brian.event_ticket_id, self.vip)
        for reason in ('Duplicate of row 3 in this file', 'Missing name', 'Invalid email',
                       'Unknown ticket type &#39;Platinum&#39;'):
            self.assertIn(reason, wizard.summary)
        self.assertEqual(wizard.summary.count('Already registered'), 1)

    def test_check_does_not_create(self):
        wizard = self._wizard("Name,Email\nNew Person,new@example.org\n")
        before = len(self._attendees())
        wizard.action_check()
        self.assertEqual(wizard.state, 'checked')
        self.assertIn('1 attendee(s) ready to import', wizard.summary)
        self.assertEqual(len(self._attendees()), before)

    def test_reimport_is_idempotent(self):
        content = "Name,Email\nNew Person,new@example.org\n"
        self._wizard(content).action_import()
        wizard = self._wizard(content)
        wizard.action_import()
        self.assertEqual(wizard.imported_count, 0)
        self.assertEqual(len(self._attendees().filtered(lambda r: r.email == 'new@example.org')), 1)

    def test_xlsx_import_first_last_name(self):
        import openpyxl
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(['First Name', 'Last Name', 'Email', 'Phone'])
        sheet.append(['Carol', 'Mutua', 'carol@example.org', 254700000003])   # numeric phone cell
        buffer = io.BytesIO()
        book.save(buffer)
        wizard = self._wizard(buffer.getvalue(), filename='attendees.xlsx')
        wizard.action_import()
        carol = self._attendees().filtered(lambda r: r.email == 'carol@example.org')
        self.assertEqual(carol.name, 'Carol Mutua')
        self.assertNotIn('.0', carol.phone)

    def test_missing_header(self):
        with self.assertRaisesRegex(UserError, 'No header row found'):
            self._wizard("foo,bar\n1,2\n").action_check()

    def test_silent_import_marks_confirmation_as_handled(self):
        self._wizard("Name,Email\nQuiet One,quiet@example.org\n", send_email=False).action_import()
        quiet = self._attendees().filtered(lambda r: r.email == 'quiet@example.org')
        mail_reg = self.env['event.mail.registration'].search([('registration_id', '=', quiet.id)])
        self.assertEqual(mail_reg.scheduler_id, self.after_sub)
        self.assertTrue(all(mail_reg.mapped('mail_sent')), "cron must not email silently imported attendees later")

    def test_send_email_queues_scheduler(self):
        cron = self.env.ref('event.event_mail_scheduler')
        triggers_before = self.env['ir.cron.trigger'].search_count([('cron_id', '=', cron.id)])
        self._wizard("Name,Email\nLoud One,loud@example.org\n", send_email=True).action_import()
        loud = self._attendees().filtered(lambda r: r.email == 'loud@example.org')
        self.assertFalse(self.env['event.mail.registration'].search([('registration_id', '=', loud.id)]),
                         "rendering is left to the cron, not done during the import")
        self.assertGreater(self.env['ir.cron.trigger'].search_count([('cron_id', '=', cron.id)]), triggers_before)

    def test_department_preferences_and_update_existing(self):
        # Same shape as the real staff file: no email column.
        header = "First Name,Last Name,Full Name,Program/Department,Dietary preference,Beverage Preference\n"
        self._wizard(header + "Ann,Lee,Ann Lee,,,\n").action_import()          # first import: name only
        wizard = self._wizard(header + "Ann,Lee,Ann Lee,Animal Health,Vegetarian,Soda\n"
                                       "Bo,Kim,Bo Kim,Livestock Genetics,None,Beer\n")
        wizard.action_import()
        self.assertEqual((wizard.imported_count, wizard.updated_count), (1, 1))
        ann = self._attendees().filtered(lambda r: r.name == 'Ann Lee')
        self.assertEqual(len(ann), 1)
        self.assertEqual((ann.department, ann.meal_preference, ann.drink_preference),
                         ('Animal Health', 'veg', 'juice_soda'))
        bo = self._attendees().filtered(lambda r: r.name == 'Bo Kim')
        self.assertEqual((bo.department, bo.meal_preference, bo.drink_preference),
                         ('Livestock Genetics', False, 'beer'))
        # 'None' is not a dietary preference: imported as Not specified and listed in the summary
        self.assertIn('Not specified', wizard.summary)
        self.assertIn("Dietary: &#39;None&#39; not recognised", wizard.summary)

    def test_four_column_template_and_variants(self):
        header = "Name,Email,Dietary preference,Beverage preference\n"
        wizard = self._wizard(header + "Ana,ana@example.org,veg,soda\n"
                                       "Ben,ben@example.org,non veg,Juice\n"
                                       "Cat,cat@example.org,Non-vegeterian,WINE\n"
                                       "Dan,dan@example.org,,Whisky\n")
        wizard.action_import()
        got = {r.name: (r.meal_preference, r.drink_preference) for r in self._attendees()}
        self.assertEqual(got['Ana'], ('veg', 'juice_soda'))
        self.assertEqual(got['Ben'], ('non_veg', 'juice_soda'))
        self.assertEqual(got['Cat'], ('non_veg', 'wine'))
        self.assertEqual(got['Dan'], (False, False))
        self.assertIn('Dietary: missing', wizard.summary)

    def test_update_never_overwrites(self):
        self._wizard("Name,Department\nCy Doe,Original\n").action_import()
        wizard = self._wizard("Name,Department\nCy Doe,Changed\n")
        wizard.action_import()
        cy = self._attendees().filtered(lambda r: r.name == 'Cy Doe')
        self.assertEqual(cy.department, 'Original')
        self.assertEqual(wizard.updated_count, 0)
        self.assertIn('Already registered', wizard.summary)

    def test_repeated_name_in_file_never_overwrites_first_row(self):
        header = "Full Name,Program/Department\n"
        self._wizard(header + "Dee Ray,\n").action_import()
        wizard = self._wizard(header + "Dee Ray,First Dept\nDee Ray,Second Dept\n")
        wizard.action_import()
        dee = self._attendees().filtered(lambda r: r.name == 'Dee Ray')
        self.assertEqual(len(dee), 1)
        self.assertEqual(dee.department, 'First Dept')
        self.assertIn('Duplicate of row 2 in this file', wizard.summary)
