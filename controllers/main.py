import io

import xlsxwriter

from odoo import _, http
from odoo.exceptions import AccessError
from odoo.http import content_disposition, request
from odoo.tools.misc import format_datetime


class IlriVoucherController(http.Controller):

    def _desk_only(self):
        if not request.env.user.has_group('event.group_event_registration_desk'):
            return request.make_response(_('Only registration desk staff can scan vouchers.'), status=403)
        return None

    @http.route('/ilri_voucher/redeem', type='http', auth='user', methods=['GET', 'POST'])
    def redeem(self, code=None, station_id=None, choice=None, **kwargs):
        """Scanner screen. The page scans over JSON-RPC (ilri.voucher.redemption.redeem);
        posting the form is the fallback for browsers without JavaScript."""
        denied = self._desk_only()
        if denied:
            return denied
        Redemption = request.env['ilri.voucher.redemption']
        values = {}
        if request.httprequest.method == 'POST':
            station = int(station_id) if (station_id or '').isdigit() else False
            Redemption.set_scanner_station(station)
            if code:
                values['result'] = Redemption.redeem(code, choice or None, station, source='manual',
                                                     beverage='registered')
                values['code'] = code
        state = Redemption.get_scanner_state()
        return request.render('ilri_event_voucher.redeem_page', dict(values, scanner=state))

    @http.route('/ilri_voucher/caterer_export', type='http', auth='user', methods=['GET'])
    def caterer_export(self, event_id, **kwargs):
        """Excel file for the caterer: preference counts, then every confirmed attendee."""
        if not request.env.user.has_group('event.group_event_registration_desk'):
            raise AccessError(_("Only event staff can export attendee preferences."))
        event = request.env['event.event'].browse(int(event_id)).exists()
        if not event:
            return request.not_found()
        attendees = event.registration_ids.filtered(lambda a: a.state in ('open', 'done')).sorted(
            lambda a: (a.name or '').lower())
        catering = event.sudo()._ilri_catering(attendees)

        output = io.BytesIO()
        book = xlsxwriter.Workbook(output, {'in_memory': True})
        bold = book.add_format({'bold': True})
        title = book.add_format({'bold': True, 'font_size': 14})

        sheet = book.add_worksheet(_('Summary'))
        sheet.write(0, 0, event.name, title)
        sheet.write(1, 0, _('%s confirmed guests', len(attendees)))
        row = 3
        for heading, key in ((_('Meal'), 'meal'), (_('Drink'), 'drink')):
            sheet.write(row, 0, heading, bold)
            sheet.write(row, 1, _('Guests'), bold)
            row += 1
            for line in catering[key]:
                sheet.write(row, 0, line['name'])
                sheet.write_number(row, 1, line['count'])
                row += 1
            row += 1
        sheet.write(row, 0, _('Drinks served'), bold)
        sheet.write(row, 1, _('Drinks'), bold)
        row += 1
        for line in catering['drinks_served']:
            sheet.write(row, 0, line['name'])
            sheet.write_number(row, 1, line['count'])
            row += 1
        sheet.write(row, 0, _('Guests who changed their drink'))
        sheet.write_number(row, 1, catering['drink_changed'])
        row += 2
        food = catering['food']
        food_rows = [(_('Plates planned'), food['plates_planned']), (_('Plates served'), food['plates_served'])]
        if food['mode'] != 'none':
            food_rows += [
                (_('Desserts planned (+%s%% buffer)', food['dessert_buffer']), food['desserts_planned']),
                (_('Desserts served'), food['desserts_served']),
            ]
        food_rows.append((_('Drinks allowed'), sum(attendees.mapped('drinks_allowance'))))
        for offset, (label, value) in enumerate(food_rows):
            sheet.write(row + offset, 0, label, bold)
            sheet.write_number(row + offset, 1, value)
        sheet.set_column(0, 0, 28)
        sheet.set_column(1, 1, 10)

        sheet = book.add_worksheet(_('Attendees'))
        headers = [_('Name'), _('Email'), _('Dietary preference'), _('Beverage preference'), _('Meals'), _('Drinks'),
                   _('Complimentary'), _('Drink served'), _('Drinks used'), _('Plate served'), _('Dessert served')]
        for col, header in enumerate(headers):
            sheet.write(0, col, header, bold)
        for row, attendee in enumerate(attendees, 1):
            sheet.write(row, 0, attendee.name or '')
            sheet.write(row, 1, attendee.email or '')
            sheet.write(row, 2, attendee._ilri_meal_label() or _('Not specified'))
            sheet.write(row, 3, attendee._ilri_drink_label() or _('Not specified'))
            sheet.write_number(row, 4, attendee.meal_allowance)
            sheet.write_number(row, 5, attendee.drinks_allowance)
            sheet.write(row, 6, dict(attendee._fields['comp_category'].selection).get(attendee.comp_category, '')
                        if attendee.is_comp else '')
            sheet.write(row, 7, dict(attendee._fields['drink_choice']._description_selection(request.env)).get(
                attendee.drink_choice, '') if attendee.drink_choice_locked else '')
            sheet.write_number(row, 8, attendee.drinks_count)
            sheet.write(row, 9, _('Yes') if attendee.plate_used else '')
            sheet.write(row, 10, _('Yes') if attendee.dessert_used else '')
        sheet.autofilter(0, 0, max(1, len(attendees)), len(headers) - 1)
        sheet.freeze_panes(1, 0)
        sheet.set_column(0, 1, 32)
        sheet.set_column(2, 3, 20)
        sheet.set_column(4, 10, 12)
        book.close()

        filename = '%s - catering.xlsx' % event.name.replace('/', '-')
        return request.make_response(output.getvalue(), headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition(filename)),
        ])

    @http.route('/ilri_voucher/export/<int:event_id>/<string:kind>', type='http', auth='user', methods=['GET'])
    def event_export(self, event_id, kind, **kwargs):
        """Configuration › Data & export: attendees, scans or comps of one event, as .xlsx."""
        if not request.env.user.has_group('event.group_event_user'):
            raise AccessError(_("Only event users can export event data."))
        event = request.env['event.event'].browse(event_id).exists()
        if not event or kind not in ('attendees', 'scans', 'comps'):
            return request.not_found()
        tz = event._ilri_tz()
        when = lambda dt: format_datetime(request.env, dt, tz=tz, dt_format='yyyy-MM-dd HH:mm:ss') if dt else ''
        Registration = request.env['event.registration']
        if kind == 'scans':
            scans = request.env['ilri.voucher.redemption'].sudo().search([('event_id', '=', event.id)], order='redeemed_at')
            headers = [_('Time'), _('Attendee'), _('Ticket'), _('Voucher'), _('Quantity'), _('Drinks'), _('Beverage'),
                       _('Status'), _('Result'), _('Station'), _('Staff'), _('Source'), _('Override reason'),
                       _('Scanned code'), _('Device time'), _('IP')]
            status = dict(scans._fields['status'].selection)
            beverages = dict(scans._fields['beverage']._description_selection(request.env))
            sources = dict(scans._fields['scan_source'].selection)
            rows = [[when(s.redeemed_at), s.registration_id.name or '', s.registration_id._ilri_ticket_code() if s.registration_id else '',
                     s._ilri_voucher_label() if s.kind else '', s.quantity or 1,
                     ('%s-%s' % (s.drink_from, s.drink_to) if s.drink_to and s.drink_to != s.drink_from
                      else str(s.drink_from or s.sequence or '')) if s.kind == 'drinks' else '',
                     beverages.get(s.beverage, ''), s.state, status.get(s.status, s.status or ''), s.station_id.name or '',
                     s.staff_name, sources.get(s.scan_source, ''), s.override_reason or '', s.scanned_code or '',
                     s.device_time or '', s.client_ip or '']
                    for s in scans]
        else:
            domain = [('event_id', '=', event.id)] + ([('is_comp', '=', True)] if kind == 'comps' else [])
            attendees = Registration.search(domain, order='name')
            statuses = dict(Registration._fields['attendee_status'].selection)
            categories = dict(Registration._fields['comp_category'].selection)
            headers = [_('Name'), _('Email'), _('Dietary preference'), _('Beverage preference'), _('Status'),
                       _('Ticket'), _('Meals'), _('Meals used'), _('Desserts'), _('Desserts used'), _('Drinks'), _('Drinks used'), _('Checked in'),
                       _('Registered')]
            if kind == 'comps':
                headers += [_('Comp category')]
            rows = []
            for a in attendees:
                row = [a.name or '', a.email or '', a._ilri_meal_label() or _('Not specified'),
                       a._ilri_drink_label() or _('Not specified'), statuses.get(a.attendee_status, ''),
                       a._ilri_ticket_code(), a.meal_allowance, a.meal_count, a.dessert_allowance, a.dessert_count, a.drinks_allowance, a.drinks_count,
                       when(a.checkin_datetime), when(a.create_date)]
                if kind == 'comps':
                    row.append(categories.get(a.comp_category, ''))
                rows.append(row)
        output = io.BytesIO()
        book = xlsxwriter.Workbook(output, {'in_memory': True})
        bold = book.add_format({'bold': True})
        sheet = book.add_worksheet(kind.capitalize())
        for col, header in enumerate(headers):
            sheet.write(0, col, header, bold)
        for r, row in enumerate(rows, 1):
            for col, value in enumerate(row):
                sheet.write(r, col, value)
        sheet.autofilter(0, 0, max(1, len(rows)), len(headers) - 1)
        sheet.freeze_panes(1, 0)
        sheet.set_column(0, len(headers) - 1, 18)
        book.close()
        filename = '%s - %s.xlsx' % (event.name.replace('/', '-'), kind)
        return request.make_response(output.getvalue(), headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition(filename)),
        ])
