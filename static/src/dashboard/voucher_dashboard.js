/** @odoo-module **/

import { Component, onMounted, onWillStart, onWillUnmount, useState } from "@odoo/owl";
import { loadBundle } from "@web/core/assets";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { IlriBarChart } from "./bar_chart";
import { IlriLineChart } from "./line_chart";

const REFRESH_MS = 30000;

// Monochrome by design: series differ by weight and dash pattern, and carry direct labels.
const INK = {
    text: "#111111",
    muted: "#6B6B6B",
    faint: "#9C9C9C",
    grid: "#E6E6E6",
    surface: "#FFFFFF",
    font: "'ILRI Inter', 'Inter', sans-serif",
    mono: "'ILRI Mono', 'Fira Mono', monospace",
};
const SERIES = {
    meal: { label: _t("Meals"), color: INK.text },
    dessert: { label: _t("Desserts"), color: INK.faint, dash: [2, 3] },
    drinks: { label: _t("Drinks"), color: INK.muted, dash: [6, 4] },
};

export class IlriVoucherDashboard extends Component {
    static template = "ilri_event_voucher.VoucherDashboard";
    static components = { IlriLineChart, IlriBarChart };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.ink = INK;
        this.state = useState({
            eventId: this.props.action.context.default_event_id || false,
            data: null,
            autoRefresh: true,
            loading: false,
            chartFilter: "both",
            staffFilter: "all",
        });

        onWillStart(async () => {
            await loadBundle("web.chartjs_lib");
            await this.load();
        });
        onMounted(() => {
            this.timer = setInterval(() => {
                if (this.state.autoRefresh && !document.hidden) {
                    this.load();
                }
            }, REFRESH_MS);
        });
        onWillUnmount(() => clearInterval(this.timer));
    }

    async load() {
        this.state.loading = true;
        try {
            const data = await this.orm.call("event.event", "get_voucher_dashboard", [this.state.eventId]);
            this.state.data = data;
            this.state.eventId = data.event ? data.event.id : false;
        } finally {
            this.state.loading = false;
        }
    }

    onEventChange(ev) {
        this.state.eventId = parseInt(ev.target.value);
        this.load();
    }

    // ------------------------------------------------------------------ helpers

    get event() {
        return this.state.data.event;
    }

    get kpi() {
        return this.state.data.kpi;
    }

    pct(part, whole) {
        return whole ? Math.min(100, Math.round((100 * part) / whole)) : 0;
    }

    pad(n) {
        return n < 10 ? `0${n}` : `${n}`;
    }

    get separateDessert() {
        return this.kpi.dessert_mode === "separate" && !!this.kpi.desserts_allowed;
    }

    get kpiCards() {
        const k = this.kpi;
        const active = ["state", "in", ["open", "done"]];
        return [
            {
                key: "registered",
                dark: true,
                label: _t("Registered"),
                value: k.registered,
                target: k.seats || null,
                pct: k.seats ? this.pct(k.registered, k.seats) : 100,
                sub: [
                    k.comps ? _t("%s comps", k.comps) : null,
                    k.unconfirmed ? _t("%s unconfirmed", k.unconfirmed) : null,
                    k.cancelled ? _t("%s cancelled", k.cancelled) : null,
                ].filter(Boolean).join(" · ") || _t("confirmed attendees"),
                domain: [active],
            },
            {
                key: "checked_in",
                label: _t("Checked in"),
                value: k.checked_in,
                target: k.registered,
                pct: this.pct(k.checked_in, k.registered),
                sub: `${this.pct(k.checked_in, k.registered)}% ` + _t("of registered"),
                domain: [["state", "=", "done"]],
            },
            {
                key: "meals",
                label: _t("Meals served"),
                value: k.meals_served,
                target: k.meals_allowed,
                pct: this.pct(k.meals_served, k.meals_allowed),
                sub: k.meals_comp ? _t("allowance incl. %s comp meals", k.meals_comp) : _t("of the meal allowance"),
                domain: [active, ["meal_redeemed", "=", true]],
                // plate and dessert scanned separately: two figures
                split: this.separateDessert
                    ? [
                          { label: _t("Plates"), value: k.meals_served, target: k.meals_allowed },
                          { label: _t("Desserts"), value: k.desserts_served, target: k.desserts_allowed },
                      ]
                    : null,
            },
            {
                key: "drinks",
                label: _t("Drinks served"),
                value: k.drinks_served,
                target: k.drinks_allowed,
                pct: this.pct(k.drinks_served, k.drinks_allowed),
                sub: k.drinks_comp ? _t("allowance incl. %s comp drinks", k.drinks_comp) : _t("of the drink allowance"),
                domain: [active, ["drinks_redeemed", "=", true]],
            },
        ].filter(Boolean);
    }

    get redemptionSeries() {
        const s = this.state.data.redemption_series;
        const all = this.separateDessert ? ["meal", "dessert", "drinks"] : ["meal", "drinks"];
        const keys = this.state.chartFilter === "both" ? all : [this.state.chartFilter];
        return keys.map((key) => ({ ...SERIES[key], data: s[key] || [] }));
    }

    get staffRows() {
        const filter = this.state.staffFilter;
        const rows = this.state.data.staff.rows.filter((r) => filter === "all" || r.station_type === filter);
        // group header before the first row of each station
        let last = null;
        return rows.map((row) => {
            const header = row.station !== last ? row.station : null;
            last = row.station;
            return { ...row, header };
        });
    }

    barPart(count) {
        return `${(100 * count) / Math.max(1, this.state.data.staff.max)}%`;
    }

    sparkHeight(count, row) {
        const max = Math.max(...row.spark, 1);
        return `${count ? Math.max(12, Math.round((100 * count) / max)) : 0}%`;
    }

    cateringWidth(count, rows) {
        const max = Math.max(...rows.map((r) => r.count), 1);
        return `${Math.max(1, Math.round((100 * count) / max))}%`;
    }

    get registrationChart() {
        const days = this.state.data.registrations;
        return {
            labels: days.map((d) => (d.imported ? [d.label, _t("imported")] : d.label)),
            values: days.map((d) => d.count),
            tooltips: days.map((d) =>
                d.imported ? _t("%s from the attendee import", d.imported) : ""
            ),
        };
    }

    // ------------------------------------------------------------------ navigation

    get toolbar() {
        const manager = this.state.data.is_manager;
        return [
            {
                title: _t("Before the party"),
                buttons: [
                    { key: "register", icon: "fa-user-plus", label: _t("Register attendee") },
                    { key: "import", icon: "fa-upload", label: _t("Import") },
                    { key: "print", icon: "fa-print", label: _t("Print tickets & vouchers") },
                    {
                        key: "comp",
                        icon: "fa-gift",
                        label: _t("Comp vouchers"),
                        disabled: !manager,
                        title: manager ? "" : _t("Event managers only"),
                    },
                    { key: "attendees", icon: "fa-users", label: _t("Attendee list") },
                ],
            },
            {
                title: _t("On the day"),
                buttons: [
                    { key: "checkin", icon: "fa-qrcode", label: _t("Check-in desk"), primary: true },
                    { key: "redeem", icon: "fa-cutlery", label: _t("Redeem vouchers"), primary: true },
                    ...(manager ? [{ key: "presenter", icon: "fa-play", label: _t("Presenter"), primary: true }] : []),
                    ...(this.state.data.is_event_user
                        ? [{ key: "screen", icon: "fa-television", label: _t("Big screen") }]
                        : []),
                    { key: "board", icon: "fa-list-alt", label: _t("Redemptions per person") },
                ],
            },
        ];
    }

    async runAction(key) {
        const eventId = this.state.eventId;
        const ctx = { default_event_id: eventId };
        const reload = { onClose: () => this.load() };
        switch (key) {
            case "presenter":
                return this.action.doAction(await this.orm.call("event.event", "action_ilri_open_presenter", [[eventId]]));
            case "screen":
                return this.action.doAction(await this.orm.call("event.event", "action_ilri_open_screen", [[eventId]]));
            case "register":
                return this.action.doAction("ilri_event_voucher.action_ilri_register_attendee", {
                    additionalContext: ctx,
                });
            case "import":
                return this.action.doAction("ilri_event_voucher.action_ilri_event_attendee_import", {
                    additionalContext: ctx,
                    ...reload,
                });
            case "print":
                return this.action.doAction("ilri_event_voucher.action_ilri_event_ticket_print", {
                    additionalContext: ctx,
                });
            case "comp":
                return this.action.doAction("ilri_event_voucher.action_ilri_comp_vouchers", {
                    additionalContext: ctx,
                    ...reload,
                });
            case "attendees":
                return this.action.doAction(await this.orm.call("event.registration", "action_ilri_attendees", [eventId]));
            case "checkin":
                return this.action.doAction("ilri_event_voucher.action_ilri_scanner_checkin", { additionalContext: ctx });
            case "redeem":
                return this.action.doAction("ilri_event_voucher.action_ilri_scanner_redeem", { additionalContext: ctx });
            case "board":
                return this.action.doAction(
                    await this.orm.call("event.registration", "action_ilri_redemption_board", [eventId])
                );
            case "configuration":
                return this.action.doAction("ilri_event_voucher.action_ilri_configuration", {
                    additionalContext: { default_event_id: eventId },
                });
        }
    }

    openAttendees(title, extraDomain) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: title,
            res_model: "event.registration",
            views: [
                [false, "list"],
                [false, "form"],
            ],
            domain: [["event_id", "=", this.state.eventId], ...extraDomain],
            context: { default_event_id: this.state.eventId },
        });
    }

    openScans(title, extraDomain = []) {
        this.action.doAction({
            type: "ir.actions.act_window",
            name: title,
            res_model: "ilri.voucher.redemption",
            views: [
                [false, "list"],
                [false, "pivot"],
                [false, "graph"],
                [false, "form"],
            ],
            domain: [["event_id", "=", this.state.eventId], ...extraDomain],
        });
    }

    openStaff(row) {
        this.openScans(_t("Scans by %s", row.user),
            row.scanner_id ? [["scanner_id", "=", row.scanner_id]] : [["user_id", "=", row.user_id]]);
    }

    exportCaterer() {
        return this.action.doAction({
            type: "ir.actions.act_url",
            url: `/ilri_voucher/caterer_export?event_id=${this.state.eventId}`,
            target: "download",
        });
    }

    async remindGuests() {
        const action = await this.orm.call("event.event", "action_ilri_send_preference_reminder", [[this.state.eventId]]);
        await this.action.doAction(action);
    }
}

registry.category("actions").add("ilri_voucher_dashboard", IlriVoucherDashboard);
