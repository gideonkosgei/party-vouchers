/** @odoo-module **/
/* Show: the big screen launcher (client action ilri_screen_launcher, a dialog) and the live count next to
 * Show › Approvals. Event users open and copy the display link; event managers also make a new link and
 * get the presenter's QR for their phone. */

import { Component, onWillStart, onWillUnmount, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { patch } from "@web/core/utils/patch";
import { NavBar } from "@web/webclient/navbar/navbar";

const LAUNCHER_REFRESH_MS = 3000;
const APPROVALS_REFRESH_MS = 30000;
const APPROVALS_XMLID = "ilri_event_voucher.menu_ilri_show_approvals";

export function ago(seconds) {
    if (seconds < 5) {
        return _t("just now");
    }
    if (seconds < 60) {
        return _t("%s s ago", seconds);
    }
    return _t("%s min ago", Math.floor(seconds / 60));
}

export class IlriScreenLauncher extends Component {
    static template = "ilri_event_voucher.ScreenLauncher";
    static components = { Dialog };
    static props = ["eventId", "close"];

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.state = useState({ data: null, copied: false, phone: false, error: "" });
        onWillStart(() => this.load());
        this.timer = setInterval(() => this.load(true), LAUNCHER_REFRESH_MS);
        onWillUnmount(() => clearInterval(this.timer));
    }

    async load(silent) {
        try {
            const orm = silent ? this.orm.silent : this.orm;
            this.state.data = await orm.call("event.event", "ilri_launcher_state", [[this.props.eventId]]);
            this.state.error = "";
        } catch (error) {
            if (!silent) {
                throw error;
            }
            this.state.error = _t("Lost the connection to Odoo. Retrying…");
        }
    }

    get d() {
        return this.state.data;
    }
    ago(seconds) {
        return ago(seconds);
    }

    openHere() {
        window.open(this.d.url + "&fs=1", "ilri_big_screen");
    }
    openPresenter() {
        window.open(this.d.present_url, "ilri_presenter");
    }
    async copy() {
        try {
            await navigator.clipboard.writeText(this.d.url);
        } catch {
            const input = document.querySelector(".ilri-launcher-url");
            input?.select();
            document.execCommand("copy");
        }
        this.state.copied = true;
        setTimeout(() => (this.state.copied = false), 2000);
    }
    regenerate() {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Regenerate the big screen link?"),
            body: _t("Screens open on the old link stop updating at once. Open the new link on each display."),
            confirmLabel: _t("Regenerate link"),
            confirm: async () => {
                this.state.data = await this.orm.call("event.event", "ilri_launcher_regenerate", [[this.props.eventId]]);
                this.notification.add(_t("New link ready. The old one no longer works."), { type: "success" });
            },
            cancel: () => {},
        });
    }
}

// the launcher opens as a dialog over whatever page asked for it
registry.category("actions").add("ilri_screen_launcher", (env, action) => {
    const eventId = action.params?.event_id || action.context?.default_event_id;
    env.services.dialog.add(IlriScreenLauncher, { eventId });
});

// ------------------------------------------------------------ Show › Approvals (n)
patch(NavBar.prototype, {
    setup() {
        super.setup(...arguments);
        this.ilriApprovals = useState({ count: 0 });
        const orm = useService("orm");
        const refresh = async () => {
            if (!this.ilriHasApprovals()) {
                return;
            }
            try {
                this.ilriApprovals.count = await orm.silent.call("event.event", "ilri_pending_approvals", []);
            } catch {
                // offline for a moment: keep the last count
            }
        };
        this.ilriApprovalsRefresh = refresh;
        const timer = setInterval(refresh, APPROVALS_REFRESH_MS);
        this.env.bus.addEventListener("MENUS:APP-CHANGED", refresh);
        onWillStart(() => { refresh(); }); // never holds up the navbar
        onWillUnmount(() => {
            clearInterval(timer);
            this.env.bus.removeEventListener("MENUS:APP-CHANGED", refresh);
        });
    },
    ilriHasApprovals() {
        const find = (items) => (items || []).some((item) => item.xmlid === APPROVALS_XMLID || find(item.childrenTree));
        return find(this.currentAppSections);
    },
    ilriMenuLabel(item) {
        if (item.xmlid === APPROVALS_XMLID && this.ilriApprovals.count) {
            return `${item.name} (${this.ilriApprovals.count})`;
        }
        return item.name;
    },
});
