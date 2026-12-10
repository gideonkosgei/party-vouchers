/** @odoo-module **/
/* Per-event Configuration page: sticky section navigation with scroll-spy, white cards, and a black
 * save bar while there are unsaved changes. Managers edit; everyone else reads. */

import { Component, onMounted, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

export const SECTIONS = [
    { group: _t("Event"), items: [{ id: "details", label: _t("Event details") }] },
    {
        group: _t("Vouchers"),
        items: [
            { id: "vouchers", label: _t("Vouchers & allowances") },
            { id: "scanning", label: _t("Scanning rules") },
        ],
    },
    {
        group: _t("People"),
        items: [
            { id: "stations", label: _t("Stations & staff") },
            { id: "roles", label: _t("Roles & access") },
        ],
    },
    {
        group: _t("Guests"),
        items: [
            { id: "registration", label: _t("Registration form") },
            { id: "catering", label: _t("Catering options") },
            { id: "comps", label: _t("Complimentary") },
        ],
    },
    {
        group: _t("Communication"),
        items: [
            { id: "ticket", label: _t("Ticket design") },
            { id: "emails", label: _t("Emails & reminders") },
        ],
    },
    {
        group: _t("Data"),
        items: [
            { id: "test_runs", label: _t("Test runs") },
            { id: "data", label: _t("Data & export") },
        ],
    },
];

const ALLOWANCE_KEYS = ["ilri_meal_allowance", "ilri_drinks_allowance", "beverages"];
const STATION_SERVES = [
    ["plate", _t("Plate")],
    ["dessert", _t("Dessert")],
    ["plate_and_dessert", _t("Plate + dessert (asks)")],
];
const DESSERT_MODES = [
    { key: "none", title: _t("No dessert"), text: _t("Meal voucher covers the plate only.") },
    { key: "with_plate", title: _t("With the plate"), text: _t("One scan serves plate and dessert together.") },
    {
        key: "separate",
        title: _t("Scanned separately"),
        text: _t("Plate and dessert are each scanned once. The station decides which; counters serving both ask."),
    },
];
const STATION_TYPES = [
    ["gate", _t("Gate")],
    ["bar", _t("Bar")],
    ["food", _t("Food")],
    ["roaming", _t("Roaming")],
];

const norm = (value) => (value || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
const hours = (value) => {
    const v = Number(value) || 0;
    return `${String(Math.floor(v)).padStart(2, "0")}:${String(Math.round((v % 1) * 60)).padStart(2, "0")}`;
};
const parseHours = (text) => {
    const m = /^(\d{1,2})(?::(\d{2}))?$/.exec((text || "").trim());
    return m ? Math.min(23.99, Number(m[1]) + Number(m[2] || 0) / 60) : 0;
};

/** Small dialog used for stations, scanners and the copy wizard: the body comes from a template. */
export class IlriConfigDialog extends Component {
    static template = "ilri_event_voucher.ConfigDialog";
    static components = { Dialog };
    static props = {
        title: String,
        caption: { type: String, optional: true },
        body: String,
        ctx: Object,
        confirmLabel: { type: String, optional: true },
        canConfirm: { type: Function, optional: true },
        onConfirm: Function,
        close: Function,
    };
    setup() {
        this.state = useState({ error: "", busy: false });
        this.ctx = useState(this.props.ctx);
    }
    async confirm() {
        this.state.busy = true;
        this.state.error = "";
        try {
            const keep = await this.props.onConfirm(this.ctx);
            if (keep !== true) {
                this.props.close();
            }
        } catch (error) {
            this.state.error = error.data?.message || error.message;
        } finally {
            this.state.busy = false;
        }
    }
}

export class IlriConfiguration extends Component {
    static template = "ilri_event_voucher.Configuration";
    static components = {};
    static props = { ...standardActionServiceProps };

    setup() {
        // helpers the templates call bare (value(name), set(...)): a click handler inside a t-call body can
        // call them without the component as `this`, so bind them once
        for (const name of ["value", "set", "label", "help", "selection", "step", "datetimeLocal"]) {
            if (typeof this[name] === "function") {
                this[name] = this[name].bind(this);
            }
        }
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.root = useRef("root");
        this.sections = SECTIONS;
        this.stationTypes = STATION_TYPES;
        this.dessertModes = DESSERT_MODES;
        this.hours = hours;
        this.state = useState({
            data: null,
            draft: {},
            beverages: [],
            active: "details",
            saving: false,
            newPin: null,
            optionInput: { meal: "", drink: "" },
            renaming: null,
            roleUser: "",
            roleKey: "service",
            invite: { name: "", email: "", role: "service" },
            invited: "",
            testRun: {
                name: "",
                count: 20,
                hours: 2,
                stations: [],
                allowReal: true,
                override: false,
                reason: "",
            },
        });
        onWillStart(async () => {
            const eventId = this.props.action.context?.default_event_id || this.props.action.params?.event_id;
            await this.load(eventId);
        });
        useSetupAction({
            beforeLeave: () => this.confirmLeave(),
            beforeUnload: (ev) => {
                if (this.changeCount) {
                    ev.preventDefault();
                    ev.returnValue = "";
                }
            },
        });
        onMounted(() => {
            this.scroller = this.root.el.querySelector(".ilri-config-main");
            this.onScroll = () => this.spy();
            this.scroller?.addEventListener("scroll", this.onScroll, { passive: true });
        });
        onWillUnmount(() => this.scroller?.removeEventListener("scroll", this.onScroll));
    }

    // ------------------------------------------------------------ data

    async load(eventId) {
        this.apply(await this.orm.call("event.event", "ilri_config_load", [], { event_id: eventId || false }));
    }

    apply(data) {
        this.state.data = data;
        this.state.draft = {};
        this.state.beverages = (data.beverages || []).map((b) => ({ ...b }));
        if (data.new_pin) {
            this.state.newPin = data.new_pin;
        }
    }

    get d() {
        return this.state.data;
    }
    get canEdit() {
        return this.d.can_edit;
    }
    value(name) {
        return name in this.state.draft ? this.state.draft[name] : this.d.values[name];
    }
    set(name, value) {
        if (!this.canEdit) {
            return;
        }
        const original = this.d.values[name];
        if (JSON.stringify(original) === JSON.stringify(value)) {
            delete this.state.draft[name];
        } else {
            this.state.draft[name] = value;
        }
    }
    label(name) {
        return this.d.fields[name]?.string || name;
    }
    help(name) {
        return this.d.fields[name]?.help || "";
    }
    selection(name) {
        return this.d.fields[name]?.selection || [];
    }
    get beveragesChanged() {
        const clean = (rows) => JSON.stringify(rows.map((r) => [r.id || 0, r.beverage, Number(r.drinks)]));
        return clean(this.state.beverages) !== clean(this.d.beverages || []);
    }
    get changeCount() {
        if (!this.d || !this.d.event) {
            return 0;
        }
        return Object.keys(this.state.draft).length + (this.beveragesChanged ? 1 : 0);
    }

    // ------------------------------------------------------------ live totals (Vouchers & allowances)

    drinksFor(code, label) {
        const line = this.state.beverages.find((b) => {
            const n = norm(b.beverage);
            return n && (n === norm(code) || n === norm(label));
        });
        return line ? Number(line.drinks) || 0 : Number(this.value("ilri_drinks_allowance")) || 0;
    }
    get totals() {
        const t = this.d.totals;
        const meal = Number(this.value("ilri_meal_allowance")) || 0;
        const meals = t.regular * meal + t.fixed_meals;
        const drinks = t.by_drink.reduce((sum, row) => sum + row.count * this.drinksFor(row.code, row.label), 0) + t.fixed_drinks;
        const mealLimit = Number(this.value("ilri_meal_limit")) || 0;
        const drinkLimit = Number(this.value("ilri_drink_limit")) || 0;
        return {
            meals,
            drinks,
            mealLimit,
            drinkLimit,
            mealOver: mealLimit && meals > mealLimit,
            drinkOver: drinkLimit && drinks > drinkLimit,
        };
    }
    step(name, delta, min = 0, max = 10) {
        this.set(name, Math.max(min, Math.min(max, (Number(this.value(name)) || 0) + delta)));
    }
    stepBeverage(row, delta) {
        if (this.canEdit) {
            row.drinks = Math.max(0, Math.min(10, (Number(row.drinks) || 0) + delta));
        }
    }
    addBeverage() {
        this.state.beverages.push({ id: false, beverage: "", drinks: Number(this.value("ilri_drinks_allowance")) || 0 });
    }
    removeBeverage(row) {
        this.state.beverages.splice(this.state.beverages.indexOf(row), 1);
    }

    // ------------------------------------------------------------ navigation

    go(id) {
        const el = this.root.el.querySelector(`#ilri_cfg_${id}`);
        if (el && this.scroller) {
            this.scroller.scrollTo({ top: el.offsetTop - 16, behavior: "smooth" });
        }
        this.state.active = id;
    }
    spy() {
        const top = this.scroller.scrollTop + 60;
        let current = "details";
        for (const el of this.root.el.querySelectorAll(".ilri-config-section")) {
            if (el.offsetTop <= top) {
                current = el.dataset.section;
            }
        }
        if (this.scroller.scrollTop + this.scroller.clientHeight >= this.scroller.scrollHeight - 4) {
            current = "data";
        }
        this.state.active = current;
    }

    async switchEvent(ev) {
        const id = parseInt(ev.target.value);
        if (await this.confirmLeave()) {
            await this.load(id);
        } else {
            ev.target.value = this.d.event.id;
        }
    }

    confirmLeave() {
        if (!this.changeCount) {
            return true;
        }
        return new Promise((resolve) => {
            this.dialog.add(
                ConfirmationDialog,
                {
                    title: _t("Unsaved changes"),
                    body: _t("You have %s unsaved change(s). Leave without saving?", this.changeCount),
                    confirmLabel: _t("Discard and leave"),
                    cancelLabel: _t("Stay"),
                    confirm: () => resolve(true),
                    cancel: () => resolve(false),
                },
                { onClose: () => resolve(false) }
            );
        });
    }

    // ------------------------------------------------------------ save bar

    discard() {
        this.state.draft = {};
        this.state.beverages = (this.d.beverages || []).map((b) => ({ ...b }));
    }

    async save() {
        const changes = { ...this.state.draft };
        if (this.beveragesChanged) {
            changes.beverages = this.state.beverages;
        }
        const allowance = Object.keys(changes).some((k) => ALLOWANCE_KEYS.includes(k));
        let applyExisting = true;
        if (allowance && this.d.totals.attendees) {
            applyExisting = await new Promise((resolve) => {
                this.dialog.add(
                    ConfirmationDialog,
                    {
                        title: _t("Apply to existing %s attendees?", this.d.totals.attendees),
                        body: _t(
                            "Yes: everyone gets the new allowance, except the %s attendee(s) with a manual override. " +
                                "No: only new registrations get it; existing attendees keep theirs.",
                            this.d.totals.overrides
                        ),
                        confirmLabel: _t("Yes, apply to everyone"),
                        cancelLabel: _t("No, new attendees only"),
                        confirm: () => resolve(true),
                        cancel: () => resolve(false),
                    },
                    { onClose: () => resolve(null) }
                );
            });
            if (applyExisting === null) {
                return;
            }
        }
        this.state.saving = true;
        try {
            this.apply(
                await this.orm.call("event.event", "ilri_config_save", [[this.d.event.id], changes], {
                    apply_existing: applyExisting,
                })
            );
            this.notification.add(_t("Settings saved"), { type: "success" });
        } finally {
            this.state.saving = false;
        }
    }

    async call(method, ...args) {
        const data = await this.orm.call("event.event", method, [[this.d.event.id], ...args]);
        if (data && data.events) {
            const pending = { draft: this.state.draft, beverages: this.state.beverages };
            this.apply(data);
            // server-side actions (stations, options...) keep the unsaved settings
            this.state.draft = pending.draft;
            if (JSON.stringify(pending.beverages) !== JSON.stringify(this.d.beverages)) {
                this.state.beverages = pending.beverages;
            }
        }
        return data;
    }

    // ------------------------------------------------------------ copy settings

    copySettings() {
        const events = this.d.events.filter((e) => e.id !== this.d.event.id);
        this.dialog.add(IlriConfigDialog, {
            title: _t("Copy settings"),
            caption: this.d.event.caption,
            body: "ilri_event_voucher.ConfigCopyBody",
            ctx: { events, source: events[0]?.id || false },
            confirmLabel: _t("Copy settings"),
            onConfirm: async (ctx) => {
                await this.call("ilri_config_copy_from", parseInt(ctx.source));
                this.notification.add(_t("Settings copied"), { type: "success" });
            },
        });
    }

    // ------------------------------------------------------------ stations

    editStation(station) {
        const s = station || { id: false, name: "", type: "bar", serves: "plate", service_start: 0, service_end: 0, staff: [] };
        this.dialog.add(IlriConfigDialog, {
            title: station ? _t("Edit station") : _t("Add station"),
            caption: this.d.event.caption,
            body: "ilri_event_voucher.ConfigStationBody",
            ctx: {
                values: {
                    ...s,
                    staff: s.staff.map((u) => u.id),
                    from: s.service_start ? hours(s.service_start) : "",
                    until: s.service_end ? hours(s.service_end) : "",
                },
                users: this.d.users,
                types: STATION_TYPES,
                serves: STATION_SERVES,
                toggleUser: (values, id) => {
                    const i = values.staff.indexOf(id);
                    i >= 0 ? values.staff.splice(i, 1) : values.staff.push(id);
                },
            },
            confirmLabel: station ? _t("Save station") : _t("Add station"),
            onConfirm: async (ctx) => {
                const v = ctx.values;
                await this.call("ilri_config_station_save", v.id || false, {
                    name: v.name,
                    type: v.type,
                    staff: v.staff,
                    serves: v.serves || "plate",
                    service_start: parseHours(v.from),
                    service_end: parseHours(v.until),
                    ...(v.id ? { active: v.active } : {}),
                });
            },
        });
    }
    async toggleStation(station) {
        await this.call("ilri_config_station_save", station.id, {
            name: station.name,
            type: station.type,
            serves: station.serves,
            staff: station.staff.map((u) => u.id),
            service_start: station.service_start,
            service_end: station.service_end,
            active: !station.active,
        });
    }

    // ------------------------------------------------------------ scanner PINs

    addScanner(scanner) {
        const stations = this.d.stations.filter((s) => s.active);
        this.dialog.add(IlriConfigDialog, {
            title: scanner ? _t("Edit scanner") : _t("Add scanner"),
            caption: this.d.event.caption,
            body: "ilri_event_voucher.ConfigScannerBody",
            ctx: {
                values: { name: scanner?.name || "", stations: (scanner?.stations || []).map((s) => s.id), pin: "" },
                isNew: !scanner,
                stations,
                toggle: (values, id) => {
                    const i = values.stations.indexOf(id);
                    i >= 0 ? values.stations.splice(i, 1) : values.stations.push(id);
                },
            },
            confirmLabel: scanner ? _t("Save") : _t("Add & create PIN"),
            onConfirm: async (ctx) => {
                await this.call("ilri_config_scanner_save", scanner?.id || false, ctx.values);
            },
        });
    }
    async scannerAction(scanner, action) {
        if (action === "set_pin") {
            // choose the PIN, or leave it empty for a random one
            this.dialog.add(IlriConfigDialog, {
                title: scanner.has_pin ? _t("Reset PIN for %s", scanner.name) : _t("Set PIN for %s", scanner.name),
                caption: this.d.event.caption,
                body: "ilri_event_voucher.ConfigPinBody",
                ctx: { values: { pin: "" }, reset: scanner.has_pin },
                confirmLabel: scanner.has_pin ? _t("Reset PIN") : _t("Set PIN"),
                onConfirm: async (ctx) => {
                    await this.call("ilri_config_scanner_action", scanner.id, action, (ctx.values.pin || "").trim() || false);
                },
            });
            return;
        }
        await this.call("ilri_config_scanner_action", scanner.id, action);
    }
    async copyPin() {
        try {
            await navigator.clipboard.writeText(this.state.newPin.pin);
            this.notification.add(_t("PIN copied"), { type: "info" });
        } catch {
            this.notification.add(_t("Copy is not available here: note the PIN down."), { type: "warning" });
        }
    }
    async copyScanUrl() {
        try {
            await navigator.clipboard.writeText(this.d.event.scan_url);
            this.notification.add(_t("Scanner link copied"), { type: "info" });
        } catch {
            // the link is shown on the page
        }
    }
    statusBadge(scanner) {
        return {
            active: { cls: "ilri-badge-solid", label: _t("ACTIVE") },
            locked: { cls: "ilri-badge-outline", label: _t("LOCKED · %s MIN", scanner.locked_minutes) },
            no_pin: { cls: "ilri-badge-dashed", label: _t("PIN NOT SET") },
            disabled: { cls: "ilri-badge-struck", label: _t("DISABLED") },
            expired: { cls: "ilri-badge-struck", label: _t("EXPIRED") },
        }[scanner.status];
    }

    // ------------------------------------------------------------ roles, options, data

    async setRole(userId, role) {
        await this.call("ilri_config_role_set", parseInt(userId), role || false);
    }
    get assignableRoles() {
        return this.d.roles.filter((role) => role.key !== "older");
    }
    async inviteUser() {
        const { name, email, role } = this.state.invite;
        const data = await this.call("ilri_config_user_invite", name, email, role);
        if (data?.invited) {
            this.state.invited = data.invited;
            Object.assign(this.state.invite, { name: "", email: "" });
        }
    }
    async addRole() {
        if (this.state.roleUser) {
            await this.setRole(this.state.roleUser, this.state.roleKey);
            this.state.roleUser = "";
        }
    }
    async option(action, kind, option, extra = {}) {
        await this.call("ilri_config_option", action, kind, option?.id || false, extra.name || false);
        this.state.optionInput[kind] = "";
        this.state.renaming = null;
    }
    setOptionInput(kind, text) {
        this.state.optionInput[kind] = text;
    }
    async moveOption(kind, option, delta) {
        const list = this.d.options[kind].filter((o) => o.active);
        const i = list.indexOf(option);
        const j = i + delta;
        if (j < 0 || j >= list.length) {
            return;
        }
        [list[i], list[j]] = [list[j], list[i]];
        await this.call("ilri_config_option", "reorder", kind, false, false, list.map((o) => o.id));
    }
    toggleCategory(code) {
        const current = (this.value("ilri_comp_categories") || "").split(",").filter(Boolean);
        const i = current.indexOf(code);
        i >= 0 ? current.splice(i, 1) : current.push(code);
        this.set("ilri_comp_categories", current.join(","));
    }
    hasCategory(code) {
        return (this.value("ilri_comp_categories") || "").split(",").includes(code);
    }
    toggleApprover(user) {
        const current = [...(this.value("ilri_comp_approver_ids") || [])];
        const i = current.findIndex((u) => u.id === user.id);
        i >= 0 ? current.splice(i, 1) : current.push({ id: user.id, name: user.name });
        this.set("ilri_comp_approver_ids", current);
    }
    addApprover(ev) {
        const user = this.d.users.find((u) => u.id === parseInt(ev.target.value));
        if (user) {
            this.toggleApprover(user);
        }
        ev.target.value = "";
    }
    setSeats(ev) {
        const n = parseInt(ev.target.value) || 0;
        this.set("seats_max", n);
        this.set("seats_limited", n > 0);
    }
    isApprover(user) {
        return (this.value("ilri_comp_approver_ids") || []).some((u) => u.id === user.id);
    }
    get nonApprovers() {
        return this.d.users.filter((u) => !this.isApprover(u));
    }
    datetimeLocal(name) {
        const v = this.value(name);
        if (!v) {
            return "";
        }
        return luxon.DateTime.fromSQL(v, { zone: "utc" }).setZone(this.value("date_tz") || "local").toFormat("yyyy-LL-dd'T'HH:mm");
    }
    setDatetime(name, text) {
        if (!text) {
            return this.set(name, false);
        }
        const dt = luxon.DateTime.fromISO(text, { zone: this.value("date_tz") || "local" }).toUTC();
        this.set(name, dt.toFormat("yyyy-LL-dd HH:mm:ss"));
    }
    async uploadLogo(ev) {
        const file = ev.target.files[0];
        if (!file) {
            return;
        }
        const data = await new Promise((resolve) => {
            const reader = new FileReader();
            reader.onload = () => resolve(reader.result.split(",")[1]);
            reader.readAsDataURL(file);
        });
        this.state.draft.ilri_ticket_logo = data;
    }
    get hashtagPreview() {
        return "#" + (this.value("ilri_hashtag") || "ILRIStaffParty").replace(/^#+/, "");
    }
    get logoUrl() {
        if (this.state.draft.ilri_ticket_logo) {
            return `data:image/png;base64,${this.state.draft.ilri_ticket_logo}`;
        }
        if (this.d.event.logo) {
            return `/web/image/event.event/${this.d.event.id}/ilri_ticket_logo?unique=${encodeURIComponent(this.d.event.write_date)}`;
        }
        return "/ilri_event_voucher/static/src/img/ilri_cgiar_logo.png";
    }
    async previewTicket() {
        const action = await this.orm.call("event.event", "ilri_config_preview_ticket", [[this.d.event.id]]);
        return this.action.doAction(action);
    }
    async resendOldTickets() {
        const answer = await this.orm.call("event.event", "ilri_config_resend_tickets", [[this.d.event.id]]);
        this.state.data.qr = answer.qr;
        this.notification.add(answer.message, { type: "info" });
    }
    async sendTest() {
        const answer = await this.orm.call("event.event", "ilri_config_send_test_ticket", [[this.d.event.id]]);
        this.notification.add(answer.message, { type: "success" });
    }
    editTemplate(row) {
        if (row.template_id) {
            this.action.doAction({
                type: "ir.actions.act_window",
                res_model: row.template_model,
                res_id: row.template_id,
                views: [[false, "form"]],
                target: "new",
            });
        }
    }
    exportUrl(kind) {
        const id = this.d.event.id;
        return {
            catering: `/ilri_voucher/caterer_export?event_id=${id}`,
            attendees: `/ilri_voucher/export/${id}/attendees`,
            scans: `/ilri_voucher/export/${id}/scans`,
            comps: `/ilri_voucher/export/${id}/comps`,
        }[kind];
    }
    resetScans() {
        this.dialog.add(IlriConfigDialog, {
            title: _t("Reset test scans"),
            caption: this.d.event.caption,
            body: "ilri_event_voucher.ConfigResetBody",
            ctx: { typed: "" },
            confirmLabel: _t("Remove all scans"),
            onConfirm: async (ctx) => {
                await this.call("ilri_config_reset_test_scans", ctx.typed);
                this.notification.add(_t("Test scans removed"), { type: "success" });
            },
        });
    }
    // ------------------------------------------------------------ test runs

    toggleTestStation(id) {
        const list = this.state.testRun.stations;
        const index = list.indexOf(id);
        if (index >= 0) {
            list.splice(index, 1);
        } else {
            list.push(id);
        }
    }
    async startTestRun() {
        const t = this.state.testRun;
        try {
            await this.call("ilri_config_test_run_start", {
                name: t.name,
                test_ticket_count: Number(t.count) || 0,
                duration_hours: Number(t.hours) || 2,
                station_ids: t.stations,
                allow_real_tickets: t.allowReal,
                override: t.override,
                override_reason: t.reason,
            });
        } catch (error) {
            this.notification.add(error.data?.message || error.message, { type: "danger" });
            return;
        }
        Object.assign(t, { name: "", override: false, reason: "" });
        this.notification.add(_t("Test run started: scanners at its stations are in training mode"), {
            type: "success",
        });
    }
    async printTestTickets(run) {
        const action = await this.orm.call("event.event", "ilri_config_test_run_print", [
            [this.d.event.id],
            run.id,
        ]);
        await this.action.doAction(action);
    }
    resetTestRun(run) {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Reset scans"),
            body: _t(
                "Deletes this run's practice scans, votes, answers, posts and draws. The test tickets are kept and can be scanned again."
            ),
            confirmLabel: _t("Reset scans"),
            confirm: async () => {
                const data = await this.call("ilri_config_test_run_reset", run.id);
                this.notification.add(_t("%s practice scans removed", data?.reset_count ?? 0), {
                    type: "success",
                });
            },
            cancel: () => {},
        });
    }
    async endTestRun(run) {
        const card = await this.orm.call("event.event", "ilri_config_test_run_counts", [
            [this.d.event.id],
            run.id,
        ]);
        this.dialog.add(IlriConfigDialog, {
            title: _t("End test run & clear data"),
            caption: card.name,
            body: "ilri_event_voucher.ConfigTestRunEndBody",
            ctx: { typed: "", counts: card.counts, tickets: card.tickets },
            confirmLabel: _t("End & clear"),
            canConfirm: (ctx) => ctx.typed.trim() === "CLEAR",
            onConfirm: async (ctx) => {
                const data = await this.call("ilri_config_test_run_end", run.id, ctx.typed.trim());
                this.notification.add(_t("Test run ended: %s", data?.ended || ""), { type: "success" });
            },
        });
    }
    testRunScanLines(counts) {
        const labels = {
            checkin: _t("check-ins"),
            plate: _t("plates"),
            dessert: _t("desserts"),
            drinks: _t("drinks"),
            other: _t("other"),
        };
        return Object.entries(counts?.scans_by_type || {}).map(([key, n]) => `${n} ${labels[key] || key}`);
    }

    deleteData() {
        this.dialog.add(IlriConfigDialog, {
            title: _t("Delete event data"),
            caption: this.d.event.caption,
            body: "ilri_event_voucher.ConfigDeleteBody",
            ctx: {
                event: this.d.event.name,
                count: this.d.registration_count ?? 0,
                attendees: false,
                password: "",
                typed: "",
            },
            confirmLabel: _t("Delete"),
            onConfirm: async (ctx) => {
                if (ctx.typed.trim().toUpperCase() !== "DELETE") {
                    throw new Error(_t("Type DELETE to confirm."));
                }
                if (!ctx.password) {
                    throw new Error(_t("Enter your password."));
                }
                const data = await this.call("ilri_config_delete_data", ctx.password, ctx.typed, ctx.attendees);
                const n = data?.deleted || {};
                this.notification.add(
                    ctx.attendees
                        ? _t("Deleted %(scans)s scans and %(attendees)s attendees", n)
                        : _t("Deleted %(scans)s scans", n),
                    { type: "success" }
                );
            },
        });
    }
}

registry.category("actions").add("ilri_configuration", IlriConfiguration);
