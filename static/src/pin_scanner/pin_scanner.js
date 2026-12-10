/** @odoo-module **/
/* Public scanner page (/voucher/scan/<event>): PIN lock screen, station picker, scan screen.
 * No Odoo login: the server keeps the session (httpOnly cookie) and answers every call. */

import { App, Component, onMounted, onWillUnmount, useEffect, useRef, useState, whenReady } from "@odoo/owl";
import { normaliseCode } from "../camera/camera_scanner";
import { IlriCameraView } from "../camera/camera_view";
import { makeEnv, startServices } from "@web/env";
import { _t } from "@web/core/l10n/translation";
import { MainComponentsContainer } from "@web/core/main_components_container";
import { ConnectionLostError, rpc } from "@web/core/network/rpc";
import { getTemplate } from "@web/core/templates";
import { playCue } from "../scan_result/scan_result";
import { IlriScanResultCompact } from "../scan_result/scan_result_compact";

const PIN_LENGTH = 4;
const BURST_MS = 35; // keys closer than this come from a barcode scanner, not a person
const MODE_KEY = "ilri_scan_mode"; // camera | type: the last one chosen on this phone
const TOAST_MS = 5000;
const RECENT_ROWS = 3;

function savedMode() {
    let mode = null;
    try {
        mode = window.localStorage.getItem(MODE_KEY);
    } catch {
        // private mode
    }
    if (mode === "camera" || mode === "type") {
        return mode;
    }
    return navigator.mediaDevices && navigator.mediaDevices.getUserMedia ? "camera" : "type";
}

export class IlriPinScanner extends Component {
    static template = "ilri_event_voucher.PinScanner";
    static components = { IlriCameraView, IlriScanResultCompact, MainComponentsContainer };
    static props = { info: Object };

    setup() {
        const info = this.props.info;
        this.input = useRef("input");
        this.state = useState({
            info,
            phase: info.closed ? "closed" : info.signed_in ? (info.station_id ? "scan" : "station") : "lock",
            pin: "",
            message: "",
            shake: false,
            forgot: false,
            busy: false,
            now: "",
            code: "",
            result: null,
            undo: null,
            undoLeft: 0,
            mode: savedMode(),
            facing: "environment",
            cameraKey: 1,
            nextLeft: 0,
            last: null,
            // a QR link opened on this phone (/v/<token>): redeemed once signed in and at a station
            pending: info.pending || null,
            confirm: null,
        });
        this.typing = [];
        this.lastActivity = Date.now();
        this.lastKeyAt = 0;
        this.burst = false;
        // messages are a toast: gone after a few seconds
        useEffect(
            (message) => {
                if (!message || this.state.phase === "lock" || this.state.phase === "closed") {
                    return;
                }
                const timer = setTimeout(() => {
                    if (this.state.message === message) {
                        this.state.message = "";
                    }
                }, TOAST_MS);
                return () => clearTimeout(timer);
            },
            () => [this.state.message]
        );
        onMounted(() => {
            this.tick();
            this.clock = setInterval(() => this.tick(), 500);
            this.onKey = (ev) => this.onGlobalKey(ev);
            this.onPointer = () => (this.lastActivity = Date.now());
            document.addEventListener("keydown", this.onKey, true);
            document.addEventListener("pointerdown", this.onPointer, true);
            this.focus();
            this.runPending();
        });
        onWillUnmount(() => {
            clearInterval(this.clock);
            clearTimeout(this.dismissTimer);
            document.removeEventListener("keydown", this.onKey, true);
            document.removeEventListener("pointerdown", this.onPointer, true);
        });
    }

    // ------------------------------------------------------------ basics

    get url() {
        return `/voucher/scan/${this.state.info.slug}`;
    }
    get station() {
        const info = this.state.info;
        return (info.stations || []).find((s) => s.id === info.station_id);
    }
    get dots() {
        return Array.from({ length: PIN_LENGTH }, (_, i) => i < this.state.pin.length);
    }
    get keys() {
        return ["1", "2", "3", "4", "5", "6", "7", "8", "9"];
    }
    get cameraShown() {
        const st = this.state;
        return st.phase === "scan" && st.mode === "camera" && !st.result && !st.busy && !st.confirm;
    }
    get recent() {
        return (this.state.info.recent || []).slice(0, RECENT_ROWS);
    }

    async call(route, params = {}) {
        if (!navigator.onLine) {
            throw new ConnectionLostError(route);
        }
        const answer = await rpc(`${this.url}${route}`, params, { silent: true });
        if (answer && answer.refused) {
            this.refused(answer);
            return null;
        }
        return answer;
    }

    refused(answer) {
        if (answer.refused === "locked") {
            this.toLock("");
        } else if (answer.refused === "closed" || answer.refused === "missing") {
            this.state.phase = "closed";
            this.state.info.closed = answer.message;
        } else if (answer.refused === "station") {
            this.state.result = null;
            this.state.phase = "station";
            this.state.message = answer.message;
        } else {
            this.state.message = answer.message;
        }
    }

    tick() {
        const now = luxon.DateTime.now().setZone(this.state.info.tz || "local");
        this.state.now = now.isValid ? now.toFormat("HH:mm") : luxon.DateTime.now().toFormat("HH:mm");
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
        const idle = (this.state.info.idle_minutes || 2) * 60000;
        if (["scan", "station"].includes(this.state.phase) && Date.now() - this.lastActivity > idle) {
            this.lock("idle");
        }
    }

    focus() {
        setTimeout(() => {
            if (this.state.phase === "scan" && this.state.mode === "type" && !this.state.result && this.input.el) {
                this.input.el.focus();
            }
        }, 0);
    }

    // ------------------------------------------------------------ keyboard

    onGlobalKey(ev) {
        this.lastActivity = Date.now();
        if (ev.ctrlKey || ev.metaKey || ev.altKey) {
            return;
        }
        const phase = this.state.phase;
        if (phase === "lock") {
            return this.onLockKey(ev);
        }
        if (phase !== "scan") {
            return;
        }
        // USB scanners type into whatever has focus: the first key of a new scan dismisses the result and
        // goes on in the code field (the camera view reads scanners itself while it is shown)
        if (this.state.result && ev.key.length === 1 && !document.querySelector(".modal")) {
            if (ev.target && ev.target.id === "ilri_override_reason") {
                return;
            }
            ev.preventDefault();
            this.setMode("type");
            this.next();
            this.state.code = ev.key;
            this.typing = [Date.now()];   // this key starts the burst of the next scan
        } else if (this.state.result && ev.key === "Escape") {
            this.next();
        }
    }

    /** Digits fill the PIN; a burst of fast keys (a barcode scanner) is a scan while locked: ignored. */
    onLockKey(ev) {
        const now = Date.now();
        const fast = now - this.lastKeyAt < BURST_MS;
        this.lastKeyAt = now;
        if (fast || (ev.key.length === 1 && !/\d/.test(ev.key))) {
            this.burst = true;
        }
        if (this.burst) {
            ev.preventDefault();
            this.state.pin = "";
            clearTimeout(this.burstTimer);
            this.burstTimer = setTimeout(() => (this.burst = false), 300);
            return;
        }
        if (/^\d$/.test(ev.key)) {
            ev.preventDefault();
            // wait a moment: a scanner's second key would arrive within BURST_MS and cancel this one
            const digit = ev.key;
            setTimeout(() => !this.burst && this.press(digit), BURST_MS + 5);
        } else if (ev.key === "Backspace") {
            ev.preventDefault();
            this.del();
        }
    }

    // ------------------------------------------------------------ PIN

    press(digit) {
        if (this.state.busy || this.state.pin.length >= PIN_LENGTH) {
            return;
        }
        this.state.message = "";
        this.state.forgot = false;
        this.state.pin += digit;
        if (this.state.pin.length === PIN_LENGTH) {
            this.login();
        }
    }

    del() {
        this.state.pin = this.state.pin.slice(0, -1);
    }

    async login() {
        this.state.busy = true;
        try {
            const answer = await this.call("/login", { pin: this.state.pin });
            if (!answer) {
                this.state.pin = "";
                return;
            }
            if (!answer.ok) {
                this.state.message = answer.message;
                this.state.shake = true;
                setTimeout(() => (this.state.shake = false), 450);
                if (navigator.vibrate) {
                    navigator.vibrate([200, 80, 200]);
                }
                this.state.pin = "";
                return;
            }
            Object.assign(this.state.info, answer);
            this.state.pin = "";
            this.lastActivity = Date.now();
            this.state.phase = answer.station_id ? "scan" : "station";
            this.focus();
            this.runPending();
        } catch (error) {
            this.state.pin = "";
            this.state.message =
                error instanceof ConnectionLostError ? _t("No connection. Try again.") : error.data?.message || error.message;
        } finally {
            this.state.busy = false;
        }
    }

    toLock(message) {
        clearTimeout(this.dismissTimer);
        this.dismissAt = null;
        this.state.confirm = null;
        this.state.phase = "lock";
        this.state.result = null;
        this.state.undo = null;
        this.state.pin = "";
        this.state.code = "";
        this.state.message = message || "";
    }

    async lock(reason = "lock") {
        this.toLock(reason === "idle" ? _t("Locked after %s minutes without activity.", this.state.info.idle_minutes) : "");
        try {
            await rpc(`${this.url}/lock`, { reason }, { silent: true });
        } catch {
            // the server ends idle sessions on its own
        }
    }

    /** Not a staff phone any more: ends the session and removes the device marker, so a ticket QR opened
     * on this phone shows the attendee's page instead of the PIN keypad. */
    async signOutDevice() {
        if (!window.confirm(_t("Sign out of this device? Ticket QR codes opened on this phone will show the guest's ticket page."))) {
            return;
        }
        this.state.busy = true;
        try {
            await rpc(`${this.url}/forget`, {}, { silent: true });
        } catch {
            // the cookies are removed by the server; nothing else to do
        } finally {
            this.state.busy = false;
        }
        this.state.pending = null;
        this.toLock(_t("Signed out of this device."));
    }

    // ------------------------------------------------------------ station

    async pickStation(id) {
        const answer = await this.call("/station", { station_id: id });
        if (answer) {
            Object.assign(this.state.info, answer);
            this.state.message = "";
            this.state.phase = "scan";
            this.focus();
            this.runPending();
        }
    }

    // ------------------------------------------------------------ QR links opened on this phone

    /** Redeem the QR link this page was opened with, once signed in and at a station. JavaScript
     * only: link-preview bots load the page but never run this, so they cannot redeem. */
    async runPending() {
        const pending = this.state.pending;
        if (!pending || this.state.phase !== "scan") {
            return;
        }
        this.state.pending = null;
        // a reload must not redeem again (the repeat-scan window also guards it on the server)
        window.history.replaceState({}, "", this.url);
        if (this.state.info.confirm_before_redeem) {
            const peek = await this.call("/peek", { token: pending.token });
            this.state.confirm = { token: pending.token, ...(peek || {}) };
            return;
        }
        await this.scan(pending.token, { source: "phone_link" });
    }

    confirmRedeem() {
        const confirm = this.state.confirm;
        this.state.confirm = null;
        if (confirm) {
            this.scan(confirm.token, { source: "phone_link", confirm: true });
        }
    }

    cancelConfirm() {
        this.state.confirm = null;
        this.focus();
    }

    // ------------------------------------------------------------ scanning

    /** Key times in the code field: a scanner gun types a whole code in a burst. */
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
        const burst = times.length >= 5 && Math.max(...gaps) < 60;
        if (code) {
            this.scan(code, { source: burst ? "keyboard" : "manual" });
        }
    }

    setMode(mode) {
        this.state.mode = mode;
        try {
            window.localStorage.setItem(MODE_KEY, mode);
        } catch {
            // private mode
        }
    }

    camera() {
        this.state.message = "";
        this.setMode("camera");
    }

    typeCode() {
        this.setMode("type");
        this.focus();
    }

    switchCamera() {
        this.state.facing = this.state.facing === "environment" ? "user" : "environment";
        this.state.cameraKey++;
    }

    /** ✕ in the top bar: back to the station picker; on the station picker it locks the scanner. */
    exit() {
        if (this.state.phase === "station") {
            return this.lock();
        }
        clearTimeout(this.dismissTimer);
        this.dismissAt = null;
        this.state.result = null;
        this.state.confirm = null;
        this.state.phase = "station";
    }

    topRight() {
        if (this.cameraShown) {
            this.switchCamera();
        } else {
            this.refresh();
        }
    }

    onCameraCode(code, source) {
        return this.scan(code, { source });
    }

    async scan(code, extra = {}) {
        if (this.state.busy || this.state.phase !== "scan") {
            return; // locked: scans are ignored
        }
        this.state.busy = true;
        this.state.code = "";
        this.state.message = "";
        this.state.last = { code, type: extra.type || null, source: extra.source || "manual" };
        clearTimeout(this.dismissTimer);
        this.dismissAt = null;
        try {
            const result = await this.call("/redeem", {
                code,
                voucher_type: extra.type || null,
                check_in: Boolean(extra.checkIn),
                device_time: luxon.DateTime.now().toISO(),
                source: extra.source || "manual",
                beverage: extra.beverage || null,
                quantity: extra.quantity || null,
                serve_more: Boolean(extra.serveMore),
                confirm: Boolean(extra.confirm),
                part: extra.part || null,
            });
            if (result) {
                this.show(result);
            }
        } catch (error) {
            if (error instanceof ConnectionLostError || !navigator.onLine) {
                this.show({
                    status: "offline",
                    severity: "attention",
                    title: _t("NOT RECORDED. CHECK CONNECTION"),
                    subtitle: _t("Nothing was saved. Do not serve until the scan is confirmed."),
                    code,
                    attendee: false,
                    allowance: false,
                    actions: ["retry"],
                });
            } else {
                this.state.message = error.data?.message || error.message;
            }
        } finally {
            this.state.busy = false;
        }
    }

    show(result) {
        this.state.result = result;
        // a test run: the phone joins or leaves it on this scan
        this.state.info.test_mode = result.test_mode || false;
        if (result.test_notice) {
            this.state.message = result.test_notice;
        }
        if (result.severity === "success" && (result.actions || []).includes("undo") && result.redemption_id) {
            this.state.undo = { id: result.redemption_id, until: Date.now() + 1000 * (result.undo_seconds || 10) };
            this.tick();
        }
        playCue(result);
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

    next() {
        clearTimeout(this.dismissTimer);
        this.dismissAt = null;
        this.state.nextLeft = 0;
        this.state.result = null;
        this.focus();
        this.refresh();
    }

    async refresh() {
        try {
            const answer = await this.call("/state");
            if (answer && answer.signed_in) {
                Object.assign(this.state.info, answer);
                if (answer.test_notice) {
                    this.state.message = answer.test_notice;
                }
            } else if (answer) {
                this.toLock("");
            }
        } catch {
            // offline: keep what is shown
        }
    }

    async onAction(key, value) {
        const result = this.state.result || {};
        const last = this.state.last || {};
        switch (key) {
            case "undo":
                return this.undo();
            case "retry":
                return this.scan(result.code || last.code, { type: last.type, source: last.source });
            case "check_in_and_serve":
                return this.scan(result.code, { type: last.type || result.voucher_type, checkIn: true, source: last.source });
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
                this.setMode("type");
                return this.next();
        }
    }

    async undo() {
        const undo = this.state.undo;
        if (!undo) {
            return;
        }
        try {
            const answer = await this.call("/undo", { redemption_id: undo.id });
            this.state.undo = null;
            clearTimeout(this.dismissTimer);
            this.dismissAt = null;
            this.state.nextLeft = 0;
            if (answer) {
                const previous = this.state.result || {};
                this.show({ ...previous, ...answer, actions: [], info: "", voucher_type: previous.voucher_type });
            }
        } catch (error) {
            this.state.message = error.data?.message || error.message;
        }
    }
}

export async function mountPinScanner(info) {
    await whenReady();
    const env = makeEnv();
    await startServices(env);
    const app = new App(IlriPinScanner, {
        getTemplate,
        env,
        props: { info },
        dev: env.debug,
        translateFn: _t,
        translatableAttributes: ["data-tooltip"],
    });
    return app.mount(document.body);
}
