/** @odoo-module **/

import { Component, onWillUpdateProps, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";

export const AUDIO = "/ilri_event_voucher/static/src/audio/";
export const VIBRATE = { success: [80], success_double: [80, 80, 80], rejected: [700], attention: [120, 90, 120] };
const sounds = {};

/** Sound and vibration for a scan result (the event can turn them off). */
export function playCue(result) {
    if (result.cues === false) {
        return;
    }
    if (result.severity === "question") {
        return; // a question before serving: no buzz
    }
    const name =
        result.severity === "success" ? (result.status === "drink_final" ? "success_double" : "success") : result.severity;
    try {
        sounds[name] = sounds[name] || new Audio(`${AUDIO}${name}.wav`);
        sounds[name].currentTime = 0;
        sounds[name].play().catch(() => {});
    } catch {
        // no audio on this device
    }
    if (navigator.vibrate) {
        navigator.vibrate(VIBRATE[name] || [100]);
    }
}

/** The result panel shown after every scan. Props: result (redeem() answer), handlers. */
export class IlriScanResult extends Component {
    static template = "ilri_event_voucher.ScanResult";
    static props = {
        result: Object,
        undoLeft: { type: Number, optional: true },
        canOverride: { type: Boolean, optional: true },
        onNext: Function,
        onAction: Function,
    };

    setup() {
        this.state = useState({ reason: "", askReason: false, beverage: false, quantity: 1, part: "plate" });
        this.resetServe(this.props.result);
        onWillUpdateProps((next) => {
            if (next.result !== this.props.result) {
                this.resetServe(next.result);
            }
        });
    }
    resetServe(result) {
        const serve = result && result.serve;
        let beverage = (serve && (serve.beverage || serve.preselect)) || false;
        const option = serve && (serve.options || []).find((o) => o.key === beverage);
        if (option && !option.max) {
            beverage = false; // the registered drink is not in this guest's allowance
        }
        this.state.beverage = beverage;
        this.state.quantity = (serve && serve.default) || 1;
        this.state.part = (result && result.part_choice && result.part_choice.default) || "plate";
    }
    get serve() {
        return this.r.serve || false;
    }
    /** Allowance, most per scan and quick picks: the chosen drink's own when a drink is being chosen. */
    get limits() {
        const s = this.serve;
        const option = s.ask_beverage && (s.options || []).find((o) => o.key === this.state.beverage);
        return option ? { allowance: option.allowance, max: option.max, chips: option.chips } : s;
    }
    chooseBeverage(option) {
        if (!option.max) {
            return;
        }
        this.state.beverage = option.key;
        this.setQuantity(this.state.quantity);
    }
    setQuantity(n) {
        const max = this.limits.max || 1;
        this.state.quantity = Math.max(1, Math.min(max, n));
    }
    get chips() {
        const s = this.limits;
        return (s.chips || []).map((n) => ({ n, label: n === s.max && n > 1 ? _t("All %s", n) : String(n) }));
    }
    get serveSegments() {
        const s = { ...this.limits, used: this.serve.used };
        const total = Math.min(s.allowance || 0, 24);
        return Array.from({ length: total }, (_, i) =>
            i < s.used ? "used" : i < s.used + this.state.quantity ? "serving" : "stays"
        );
    }
    get serveLabel() {
        const s = this.serve;
        const n = this.state.quantity;
        if (s.ask_beverage) {
            return this.limits.max > 1 ? _t("Confirm & serve %s", n) : _t("Confirm & serve drink 1");
        }
        return n === 1 ? _t("Serve 1 drink") : _t("Serve %s drinks", n);
    }
    get serveDisabled() {
        return !!(this.serve.ask_beverage && !this.state.beverage);
    }
    confirmServe() {
        if (this.serveDisabled) {
            return;
        }
        this.props.onAction("serve", {
            beverage: this.serve.ask_beverage ? this.state.beverage : this.serve.beverage || null,
            quantity: this.state.quantity,
        });
    }
    get r() {
        return this.props.result;
    }
    get icon() {
        return { success: "✓", rejected: "✕", attention: "!", question: "?" }[this.r.severity] || "!";
    }
    get tiles() {
        const a = this.r.allowance;
        if (!a) {
            return [];
        }
        const tile = (key, label, left, total) => ({
            key,
            label,
            left,
            total,
            segments: Array.from({ length: Math.min(total, 12) }, (_, i) => i < total - left),
            current: this.r.voucher_type === key,
        });
        const tiles = [tile("meal", _t("Meal"), a.meal_left, a.meal_total)];
        if (a.dessert_total && this.r.dessert_mode === "separate") {
            tiles.push(tile("dessert", _t("Dessert"), a.dessert_left, a.dessert_total));
        }
        tiles.push(tile("drinks", _t("Drinks"), a.drink_left, a.drink_total));
        return tiles;
    }
    get secondary() {
        const labels = {
            undo: this.props.undoLeft ? _t("Undo (%ss)", this.props.undoLeft) : null,
            view_history: _t("View history"),
            check_in_and_serve: _t("Check in & serve"),
            request_comp: _t("Request comp"),
            override: _t("Redeem anyway"),
            retry: _t("Retry"),
            meal: _t("Serve meal"),
            dessert: _t("Serve dessert"),
            drinks: _t("Serve drink"),
            enter_code: _t("Enter code"),
        };
        return (this.r.actions || [])
            .filter((a) => labels[a] && !(this.r.fully_used && a === "view_history"))
            .map((a) => ({ key: a, label: labels[a] }));
    }
    act(key) {
        if (key === "override") {
            this.state.askReason = true;
            return;
        }
        this.props.onAction(key);
    }
    confirmOverride() {
        if (this.state.reason.trim()) {
            this.props.onAction("override", this.state.reason.trim());
        }
    }
}
