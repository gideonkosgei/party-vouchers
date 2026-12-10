/** @odoo-module **/

import { Component, onMounted, onWillStart, onWillUnmount, useRef, useState } from "@odoo/owl";
import { IlriCameraScanner, normaliseCode } from "../camera/camera_scanner";
import { _t } from "@web/core/l10n/translation";
import { ConnectionLostError } from "@web/core/network/rpc";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";
import { playCue } from "../scan_result/scan_result";
import { IlriScanResultCompact } from "../scan_result/scan_result_compact";


export class IlriScanner extends Component {
    static template = "ilri_event_voucher.Scanner";
    static components = { IlriCameraScanner, IlriScanResultCompact };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.input = useRef("input");
        const params = this.props.action.params || {};
        const context = this.props.action.context || {};
        this.mode = params.mode || context.ilri_scan_mode || "redeem";
        this.eventId = context.default_event_id || params.event_id || false;
        this.typing = [];
        this.state = useState({
            scanner: null,
            result: null,
            code: "",
            busy: false,
            now: "",
            undo: null, // {id, until}
            undoLeft: 0,
            nextLeft: 0,
            cameraOn: false,
            last: null, // {code, type, source} for retry / check-in & serve / override
        });
        onWillStart(async () => {
            this.state.scanner = await this.orm.call("ilri.voucher.redemption", "get_scanner_state", [], {
                event_id: this.eventId,
            });
            this.eventId = this.eventId || this.state.scanner.event_id;
        });
        onMounted(() => {
            this.tick();
            this.clock = setInterval(() => this.tick(), 500);
            this.onKey = (ev) => this.onGlobalKey(ev);
            document.addEventListener("keydown", this.onKey, true);
            this.focus();
        });
        onWillUnmount(() => {
            clearInterval(this.clock);
            clearTimeout(this.dismissTimer);
            document.removeEventListener("keydown", this.onKey, true);
        });
    }

    get title() {
        return this.mode === "checkin" ? _t("Check-in desk") : _t("Redeem vouchers");
    }
    get station() {
        const s = this.state.scanner;
        return s && s.stations.find((st) => st.id === s.station_id);
    }

    tick() {
        const now = luxon.DateTime.now();
        this.state.now = now.toFormat("HH:mm");
        if (this.state.undo) {
            const left = Math.max(0, Math.ceil((this.state.undo.until - Date.now()) / 1000));
            this.state.undoLeft = left;
            if (!left) {
                this.state.undo = null;
            }
        }
        if (this.dismissAt) {
            this.state.nextLeft = Math.max(0, Math.ceil((this.dismissAt - Date.now()) / 1000));
        }
    }

    focus() {
        if (this.input.el && !this.state.result) {
            this.input.el.focus();
        }
    }

    /** Keyboard (USB) scanners type into whatever has focus: while a result is shown, the first
     * key dismisses it and goes into the scan box, so the next scan needs no click. */
    onGlobalKey(ev) {
        const target = ev.target;
        const typing = target && ["INPUT", "SELECT", "TEXTAREA"].includes(target.tagName) && target !== this.input.el;
        if (typing || ev.ctrlKey || ev.metaKey || ev.altKey || this.state.cameraOn) {
            return;
        }
        if (this.state.result && ev.key.length === 1 && !document.querySelector(".modal")) {
            ev.preventDefault();
            this.next();
            this.state.code = ev.key;
            this.typing = [Date.now()];   // this key starts the burst of the next scan
        } else if (this.state.result && ev.key === "Escape") {
            this.next();
        }
    }

    async changeStation(ev) {
        const id = parseInt(ev.target.value) || false;
        await this.orm.call("ilri.voucher.redemption", "set_scanner_station", [id]);
        this.state.scanner.station_id = id;
        this.focus();
    }

    onInputKey(ev) {
        if (ev.key.length === 1) {
            this.typing.push(Date.now());
        }
    }

    onSubmit(ev) {
        ev.preventDefault();
        const code = normaliseCode(this.state.code);
        const times = this.typing;
        this.typing = [];
        const gaps = times.slice(1).map((t, i) => t - times[i]);
        if (code) {
            this.scan(code, { source: times.length >= 5 && Math.max(...gaps) < 60 ? "keyboard" : "manual" });
        }
    }

    camera() {
        this.state.cameraOn = true;
    }

    closeCamera() {
        this.state.cameraOn = false;
        this.state.result = null;
        setTimeout(() => this.focus(), 0);
    }

    onCameraCode(code, source) {
        return this.scan(code, { source });
    }

    voucherType() {
        return this.mode === "checkin" ? "checkin" : null;
    }

    async scan(code, extra = {}) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.code = "";
        const type = extra.type || this.voucherType();
        this.state.last = { code, type, source: extra.source || "manual" };
        clearTimeout(this.dismissTimer);
        try {
            if (!navigator.onLine) {
                throw new ConnectionLostError("/web/dataset/call_kw");
            }
            const result = await this.orm.silent.call("ilri.voucher.redemption", "redeem", [code, type], {
                station_id: this.state.scanner.station_id || false,
                event_id: this.eventId,
                check_in: Boolean(extra.checkIn),
                override_reason: extra.override || null,
                device_time: luxon.DateTime.now().toISO(),
                source: extra.source || "manual",
                beverage: extra.beverage || null,
                quantity: extra.quantity || null,
                serve_more: Boolean(extra.serveMore),
                confirm: Boolean(extra.confirm),
                part: extra.part || null,
            });
            if (result.status === "choose") {
                // MEAL (, DESSERT) OR DRINK?: just the choices
                result.actions = (result.actions || []).filter((a) => a !== "view_history");
            }
            this.show(result);
        } catch (error) {
            if (error instanceof ConnectionLostError || error.name === "ConnectionLostError" || !navigator.onLine) {
                this.show({
                    status: "offline",
                    severity: "attention",
                    title: _t("NOT RECORDED. CHECK CONNECTION"),
                    subtitle: _t("Nothing was saved. Do not serve until the scan is confirmed."),
                    info: "",
                    message: "",
                    code,
                    attendee: false,
                    allowance: false,
                    actions: ["retry"],
                });
            } else {
                this.state.busy = false;
                throw error;
            }
        } finally {
            this.state.busy = false;
        }
    }

    show(result) {
        this.state.result = result;
        if (this.state.scanner) {
            this.state.scanner.test_mode = result.test_mode || false;   // a test run: joined or left on this scan
        }
        if (result.severity === "success" && (result.actions || []).includes("undo") && result.redemption_id) {
            this.state.undo = { id: result.redemption_id, until: Date.now() + 1000 * (result.undo_seconds || 10) };
            this.tick();
        }
        this.cue(result);
        if (result.severity === "success") {
            // the success stays on screen (countdown bar) for the event's time; 0: until Scan next is tapped
            const seconds = result.auto_return ?? 3;
            if (seconds > 0) {
                this.dismissAt = Date.now() + 1000 * seconds;
                this.state.nextLeft = seconds;
                this.dismissTimer = setTimeout(() => this.next(), 1000 * seconds);
            }
        } else {
            this.dismissAt = null;
            this.state.nextLeft = 0;
        }
    }

    cue(result) {
        playCue(result);
    }

    next() {
        clearTimeout(this.dismissTimer);
        this.dismissAt = null;
        this.state.nextLeft = 0;
        this.state.result = null;
        setTimeout(() => this.focus(), 0);
    }

    async onAction(key, value) {
        const reason = value;
        const result = this.state.result;
        const last = this.state.last || {};
        switch (key) {
            case "undo":
                return this.undo();
            case "retry":
                return this.scan(result.code || last.code, { type: last.type, source: last.source });
            case "check_in_and_serve":
                return this.scan(result.code, { type: last.type || result.voucher_type, checkIn: true, source: last.source });
            case "override":
                return this.scan(result.code, { type: result.voucher_type, override: reason, source: last.source });
            case "meal":
            case "dessert":
            case "drinks":
                return this.scan(result.code, { type: key, source: last.source });
            case "serve":
                // the answer to WHICH DRINK? / SERVE HOW MANY? / ONLY n LEFT
                return this.scan(result.code, {
                    type: last.type || result.voucher_type,
                    source: last.source,
                    beverage: value && value.beverage,
                    quantity: value && value.quantity,
                });
            case "confirm_redeem":
                // CONFIRM LAST MEAL / DRINK: staff confirmed the guest's last item
                return this.scan(result.code || last.code, {
                    type: last.type || result.voucher_type,
                    source: last.source,
                    confirm: true,
                    part: result.part || null,
                });
            case "serve_part":
                // SERVE WHICH?: the plate or the dessert (one scan never serves both)
                return this.scan(result.code || last.code, { type: "meal", source: last.source, part: value });
            case "serve_more":
                // ALREADY SERVED JUST NOW: open the quantity step again (the repeat-scan check is skipped)
                return this.scan(result.code || last.code, { type: "drinks", source: last.source, serveMore: true });
            case "scan_again":
                return this.next();
            case "enter_code":
                if (this.state.cameraOn) {
                    this.closeCamera();
                }
                return this.next();
            case "view_history": {
                const action = await this.orm.call("event.registration", "action_ilri_full_log", [
                    [result.registration_id],
                ]);
                return this.action.doAction(action);
            }
            case "request_comp":
                return this.action.doAction("ilri_event_voucher.action_ilri_comp_vouchers", {
                    additionalContext: {
                        default_event_id: this.eventId || false,
                        default_issue_mode: "existing",
                        default_registration_id: result.registration_id,
                    },
                });
        }
    }

    async undo() {
        const undo = this.state.undo;
        if (!undo) {
            return;
        }
        const answer = await this.orm.call("ilri.voucher.redemption", "undo", [undo.id]);
        this.state.undo = null;
        clearTimeout(this.dismissTimer);
        const previous = this.state.result || {};
        this.show({
            ...previous,
            ...answer,
            actions: [],
            info: "",
            voucher_type: previous.voucher_type,
        });
        this.state.scanner = await this.orm.call("ilri.voucher.redemption", "get_scanner_state", [], {
            event_id: this.eventId,
        });
    }
}

registry.category("actions").add("ilri_scanner", IlriScanner);
