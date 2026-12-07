"""The Configuration page in a real browser: every switch changes its setting without a JavaScript error."""
from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestConfigPageBrowser(HttpCase):

    def test_switches(self):
        self.env.ref('base.user_admin').tour_enabled = False  # Odoo's own onboarding tours log unrelated errors
        code = """
            const wait = async (fn) => { for (let i = 0; i < 100; i++) { const el = fn();
                if (el) return el; await new Promise(r => setTimeout(r, 100)); } throw new Error('missing'); };
            (async () => {
                const rows = () => [...document.querySelectorAll('.ilri-config-row')];
                const row = await wait(() => rows().find(r => r.textContent.includes('Confirm before redeeming')));
                const sw = row.querySelector('[role="switch"]');
                const was = sw.getAttribute('aria-checked');
                sw.click();
                await wait(() => sw.getAttribute('aria-checked') !== was);
                sw.click();
                // every other switch on the page too
                for (const other of document.querySelectorAll('.ilri-config-row [role="switch"]:not([disabled])')) {
                    const before = other.getAttribute('aria-checked');
                    other.click();
                    await wait(() => other.getAttribute('aria-checked') !== before);
                    other.click();
                }
                console.log('test successful');
            })().catch(e => console.error(e.message));
        """
        self.browser_js('/odoo/action-ilri_event_voucher.action_ilri_configuration', code,
                        login='admin', timeout=60)


@tagged('post_install', '-at_install')
class TestBackofficeScannerBrowser(HttpCase):
    """The back-office scanner (Redeem vouchers) shows the same clear screens as the phone page."""

    def test_new_screens(self):
        from datetime import timedelta
        from odoo import fields
        now = fields.Datetime.now()
        admin = self.env.ref('base.user_admin')
        admin.tour_enabled = False
        event = self.env['event.event'].create({
            'name': 'Desk Party', 'date_begin': now - timedelta(hours=1), 'date_end': now + timedelta(hours=5),
            'ilri_meal_allowance': 1, 'ilri_drinks_allowance': 4, 'ilri_voucher_layout': 'one_qr'})
        reg = self.env['event.registration'].create({'event_id': event.id, 'name': 'Desk Guest', 'state': 'open',
                                                     'drink_preference': 'beer'})
        bar = self.env['ilri.voucher.station'].create({'name': 'Desk Bar', 'station_type': 'bar', 'event_id': event.id})
        admin.ilri_station_id = bar
        code = """
            const wait = async (sel) => { for (let i = 0; i < 100; i++) { const el = document.querySelector(sel);
                if (el) return el; await new Promise(r => setTimeout(r, 100)); } throw new Error('missing ' + sel); };
            (async () => {
                const input = await wait('#ilri_scan_code');
                input.value = '%s'; input.dispatchEvent(new Event('input', {bubbles: true}));
                input.form.requestSubmit();
                const ask = await wait('.ilri-bo-result .ilri-m-result[data-status="choose_drink"]');
                if (!ask.textContent.includes('PICK A DRINK TYPE')) throw new Error('old screen');
                if (!ask.querySelector('.ilri-m-items .tag-dashed')) throw new Error('no status rows');
                if (!ask.querySelector('.ilri-m-qcard')) throw new Error('no quantity card');
                const body = ask.querySelector('.ilri-m-body');
                if (body.scrollHeight > body.clientHeight + 1) throw new Error('body overflows');
                console.log('test successful');
            })().catch(e => console.error(e.message));
        """ % reg._ilri_token('admit').short_code
        self.browser_js('/odoo/ilri-redeem', code, login='admin', timeout=60)


@tagged('post_install', '-at_install')
class TestDeleteDataBrowser(HttpCase):
    """Configuration > Data: an administrator deletes the scans through the dialog (password + DELETE)."""

    def test_delete_dialog(self):
        from datetime import datetime
        from odoo.tests import new_test_user
        new_test_user(self.env, login='ilri_del_ui', tour_enabled=False,
                      groups='base.group_user,base.group_system,event.group_event_manager')
        event = self.env['event.event'].create({
            'name': 'Delete Party', 'date_begin': datetime(2030, 12, 13, 13), 'date_end': datetime(2030, 12, 13, 20),
            'ilri_enforce_hours': False, 'ilri_confirm_last_item': False})
        reg = self.env['event.registration'].create({'event_id': event.id, 'name': 'Amina', 'state': 'open'})
        self.env['ilri.voucher.redemption'].redeem(reg.barcode + '-MEAL', None, None, event_id=event.id)
        self.assertEqual(reg.meal_count, 1)
        code = """
            const wait = async (fn) => { for (let i = 0; i < 100; i++) { const el = fn();
                if (el) return el; await new Promise(r => setTimeout(r, 100)); } throw new Error('missing'); };
            const type = (el, v) => { el.value = v; el.dispatchEvent(new Event('input', { bubbles: true })); };
            (async () => {
                const select = await wait(() => document.querySelector('.ilri-config-event-select'));
                const opt = [...select.options].find(o => o.textContent === 'Delete Party');
                select.value = opt.value; select.dispatchEvent(new Event('change', { bubbles: true }));
                const btn = await wait(() => [...document.querySelectorAll('.ilri-config-delete button')]
                    .find(b => b.textContent.includes('Delete data')));
                await wait(() => document.querySelector('.ilri-config-event-select').value === opt.value);
                btn.click();
                const pw = await wait(() => document.querySelector('#cfg_del_pw'));
                const confirm = () => [...document.querySelectorAll('.ilri-config-dialog .ilri-btn-primary')][0];
                // wrong word first: the dialog stays open with the reason
                type(pw, 'ilri_del_ui');
                type(document.querySelector('#cfg_del_typed'), 'nope');
                confirm().click();
                await wait(() => document.querySelector('.ilri-config-dialog .ilri-inline-error'));
                type(document.querySelector('#cfg_del_typed'), 'DELETE');
                confirm().click();
                await wait(() => !document.querySelector('#cfg_del_pw'));
                await wait(() => [...document.querySelectorAll('.o_notification')]
                    .find(n => n.textContent.includes('Deleted 1 scans')));
                console.log('test successful');
            })().catch(e => console.error(e.message));
        """
        self.browser_js('/odoo/action-ilri_event_voucher.action_ilri_configuration', code,
                        login='ilri_del_ui', timeout=60)
        reg.invalidate_recordset()
        self.assertEqual(reg.meal_count, 0)
        self.assertTrue(reg.exists())
