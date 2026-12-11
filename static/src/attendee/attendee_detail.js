/** @odoo-module **/

import { Component, onWillStart, onWillUpdateProps, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

export class IlriAttendeeDetail extends Component {
    static template = "ilri_event_voucher.AttendeeDetail";
    static props = { ...standardWidgetProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.state = useState({ data: null });
        onWillStart(() => this.load(this.props.record.resId));
        onWillUpdateProps((next) => this.load(next.record.resId));
    }

    async load(resId) {
        this.state.data = resId
            ? await this.orm.call("event.registration", "ilri_attendee_detail", [[resId]])
            : null;
    }

    async refresh() {
        await this.props.record.load();
        await this.load(this.props.record.resId);
    }

    segments(tile) {
        return Array.from({ length: Math.min(tile.total, 12) }, (_, i) => i < tile.used);
    }

    async call(method, confirm) {
        const run = async () => {
            const result = await this.orm.call("event.registration", method, [[this.props.record.resId]]);
            if (result && typeof result === "object") {
                await this.action.doAction(result, { onClose: () => this.refresh() });
            }
            await this.refresh();
        };
        if (confirm) {
            this.dialog.add(ConfirmationDialog, {
                title: confirm.title,
                body: confirm.body,
                confirmLabel: confirm.label,
                confirm: run,
                cancel: () => {},
            });
            return;
        }
        return run();
    }

    resend() {
        return this.call("action_ilri_resend_ticket");
    }
    regenerate() {
        return this.call("action_ilri_regenerate_tokens", {
            title: _t("Regenerate QR codes?"),
            body: _t("The QR codes on tickets already printed or emailed stop working. Resend the ticket afterwards."),
            label: _t("Regenerate"),
        });
    }
    print() {
        return this.call("action_ilri_print_ticket");
    }
    edit() {
        return this.call("action_ilri_edit_details");
    }
    addComp() {
        return this.call("action_ilri_add_comp");
    }
    removeComp() {
        return this.call("action_ilri_remove_comp", {
            title: _t("Remove comp allowance"),
            body: _t("Take back %(what)s from %(name)s? Their ticket and QR code stay the same; anything already served stays on record.",
                { what: this.state.data.removable_comp, name: this.state.data.name }),
            label: _t("Remove"),
        });
    }
    manualRedeem() {
        return this.call("action_ilri_manual_redeem");
    }
    cancel() {
        return this.call("action_ilri_cancel", {
            title: _t("Cancel registration"),
            body: _t("Cancel the registration of %s? Their ticket and vouchers stop working.", this.state.data.name),
            label: _t("Cancel registration"),
        });
    }
    fullLog() {
        return this.call("action_ilri_full_log");
    }
}

registry.category("view_widgets").add("ilri_attendee_detail", { component: IlriAttendeeDetail });
