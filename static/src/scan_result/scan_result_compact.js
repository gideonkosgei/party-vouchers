/** @odoo-module **/
/* The public scanner page's result and question screen: the same logic as IlriScanResult, laid out to fit
 * one phone screen with no scrolling (body that shrinks to fit + a fixed footer with the buttons).
 * Plain words in the guest's terms: "beer 3 of 4", "Checked in", "Send to the food counter". */

import { _t } from "@web/core/l10n/translation";
import { IlriScanResult } from "./scan_result";

const HISTORY_ROWS = 3;
const MAX_SEGMENTS = 40;

const cap = (text) => (text ? text.charAt(0).toUpperCase() + text.slice(1) : "");
const at = (item) => [item.time, item.station].filter(Boolean).join(" · ");

export class IlriScanResultCompact extends IlriScanResult {
    static template = "ilri_event_voucher.ScanResultCompact";
    static props = {
        ...IlriScanResult.props,
        nextLeft: { type: Number, optional: true }, // seconds before the success returns to the camera
    };

    get icon() {
        return { success: "✓", rejected: "✕", attention: "!", question: "?" }[this.r.severity] || "!";
    }

    get subtitle() {
        return (this.r.subtitle || "").replace(/^Serve: /, _t("Serve "));
    }

    // ------------------------------------------------------------ drink type and quantity

    get selectedOption() {
        return (this.serve.options || []).find((o) => o.key === this.state.beverage) || null;
    }

    upTo(opt) {
        return opt.allowance ? _t("Up to %s", opt.allowance) : _t("Not included");
    }

    /** The type being served: the option picked on a first visit, the locked type later. */
    get drink() {
        const s = this.serve;
        if (s.ask_beverage) {
            const opt = this.selectedOption;
            return opt ? { one: opt.one, many: opt.many, label: opt.label } : null;
        }
        return { one: s.one || _t("drink"), many: s.many || _t("drinks"), label: s.choice_label || "" };
    }

    /** used / allowance / left for the type being served. */
    get counts() {
        const s = this.serve;
        const allowance = (s.ask_beverage ? this.selectedOption?.allowance : s.allowance) || s.allowance || 0;
        const used = s.used || 0;
        return { used, allowance, left: Math.max(0, allowance - used), max: this.limits.max || 1 };
    }

    /** The quantity card: always on HOW MANY …? (it shows which drink this is); on a first visit only
     * when the picked type allows more than one (1 wine: served directly from the type tiles). */
    get showCard() {
        return this.serve.ask_beverage ? !!this.state.beverage && this.counts.max > 1 : true;
    }

    get unitLine() {
        const d = this.drink || { one: _t("drink"), many: _t("drinks") };
        return this.state.quantity === 1 ? _t("%s now", d.one) : _t("%s now", d.many);
    }

    /** "beer 3 of 4" / "beers 3–4 of 4" for the drinks being served now. */
    position(n = this.state.quantity) {
        const d = this.drink || { one: _t("drink"), many: _t("drinks") };
        const { used, allowance } = this.counts;
        return n === 1
            ? _t("%(drink)s %(n)s of %(total)s", { drink: d.one, n: used + 1, total: allowance })
            : _t("%(drinks)s %(a)s–%(b)s of %(total)s", { drinks: d.many, a: used + 1, b: used + n, total: allowance });
    }

    get contextLeft() {
        return this.state.quantity === 1 ? _t("This is %s", this.position()) : cap(this.position());
    }

    get contextRight() {
        return _t("%s left after", Math.max(0, this.counts.left - this.state.quantity));
    }

    get serveAllLabel() {
        const { max, left } = this.counts;
        if (this.serve.ask_beverage) {
            return _t("Serve all %s", max);
        }
        if (max < left) {
            return _t("Serve %s (most in one scan)", max);
        }
        return max === 2 ? _t("Serve both remaining (2)") : _t("Serve all remaining (%s)", max);
    }

    serveAll() {
        this.setQuantity(this.counts.max);
        this.confirmServe();
    }

    /** One segment per drink of the type: had / now / left. */
    get segments() {
        const { used, allowance } = this.counts;
        const total = Math.min(allowance, MAX_SEGMENTS);
        return Array.from({ length: total }, (_, i) =>
            i < used ? "had" : i < used + this.state.quantity ? "now" : "left"
        );
    }

    get serveLabel() {
        const n = this.state.quantity;
        const d = this.drink;
        if (this.serve.ask_beverage) {
            if (!d) {
                return _t("Pick a drink type");
            }
            return n === 1 ? _t("Serve 1 %s", d.label) : _t("Serve %(n)s %(drinks)s", { n, drinks: cap(d.many) });
        }
        return _t("Serve %s", this.position());
    }

    // ------------------------------------------------------------ SERVE WHICH? (plate or dessert)

    get partChoice() {
        return this.r.part_choice || false;
    }

    get partLabel() {
        const opt = (this.partChoice.options || []).find((o) => o.key === this.state.part);
        return opt ? opt.button : _t("Serve");
    }

    servePart() {
        this.props.onAction("serve_part", this.state.part);
    }

    // ------------------------------------------------------------ per-item status

    /** Rows for ENTRY / MEAL / DRINKS (only: a subset). */
    itemRows(only) {
        const items = this.r.items;
        if (!items) {
            return [];
        }
        const current = { checkin: "entry", meal: "meal", dessert: "dessert", drinks: "drinks" }[items.current] || "";
        const refused = ["rejected", "attention"].includes(this.r.severity);
        // the part this scan just served: "Served now · 13:10 · Food A"
        const servedNow = (key, item) =>
            this.r.severity === "success" && current === key && item && item.used
                ? { status: _t("Served now"), detail: at(item), tag: { text: _t("DONE"), cls: "tag-solid" } }
                : null;
        const rows = [];
        const e = items.entry;
        rows.push({
            key: "entry",
            label: _t("Entry"),
            status: e.done ? _t("Checked in") : _t("Not checked in"),
            detail: e.done ? at(e) : "",
            tag: e.done ? { text: _t("DONE"), cls: "tag-solid" } : { text: _t("NOT YET"), cls: "tag-dashed" },
        });
        // the meal voucher: PLATE + DESSERT rows (scanned separately), one MEAL · plate + dessert row (served
        // together) or MEAL (no dessert)
        const mode = items.mode || "none";
        const m = items.meal;
        const plateWord = mode === "separate" ? _t("plates") : _t("meals");
        let meal = servedNow("meal", m);
        if (meal) {
            // just served
        } else if (!m.total) {
            meal = { status: _t("No meal on this ticket"), detail: "", tag: { text: _t("NONE"), cls: "tag-dashed" } };
        } else if (m.used >= m.total) {
            meal = { status: _t("Served"), detail: at(m), tag: { text: _t("DONE"), cls: "tag-solid" } };
        } else if (refused && current !== "meal") {
            meal = { status: _t("Still available"), detail: _t("Send to the food counter"), tag: { text: _t("AVAILABLE"), cls: "tag-outline" } };
        } else {
            meal = {
                status: m.used
                    ? _t("%(used)s of %(total)s %(what)s served", { used: m.used, total: m.total, what: plateWord })
                    : _t("Not served yet"),
                detail: "",
                tag: { text: _t("AVAILABLE"), cls: "tag-outline" },
            };
        }
        const mealLabel = { separate: _t("Plate"), with_plate: _t("Meal · plate + dessert") }[mode] || _t("Meal");
        rows.push({ key: "meal", label: mealLabel, ...meal });
        const s = items.dessert;
        if (mode === "separate" && s && s.total) {
            let dessert = servedNow("dessert", s);
            if (dessert) {
                // just served
            } else if (s.used >= s.total) {
                dessert = { status: _t("Served"), detail: at(s), tag: { text: _t("DONE"), cls: "tag-solid" } };
            } else if (current !== "dessert") {
                dessert = {
                    status: _t("Still available"),
                    detail: _t("Collect at %s", s.where || _t("the dessert table")),
                    tag: { text: _t("AVAILABLE"), cls: "tag-outline" },
                };
            } else {
                dessert = {
                    status: s.used ? _t("%(used)s of %(total)s desserts served", { used: s.used, total: s.total }) : _t("Not served yet"),
                    detail: "",
                    tag: { text: _t("AVAILABLE"), cls: "tag-outline" },
                };
            }
            rows.push({ key: "dessert", label: _t("Dessert"), ...dessert });
        }
        const d = items.drinks;
        let drinks;
        if (!d.total && !d.max) {
            drinks = { status: _t("No drinks on this ticket"), detail: "", tag: { text: _t("NONE"), cls: "tag-dashed" } };
        } else if (!d.chosen) {
            drinks = {
                status: _t("None yet"),
                detail: _t("Up to %s depending on type", d.max),
                tag: { text: _t("AVAILABLE"), cls: "tag-outline" },
            };
        } else {
            drinks = {
                status: _t("%(used)s of %(total)s %(drinks)s served", {
                    used: d.used,
                    total: d.total,
                    drinks: d.total === 1 ? d.one : d.many,
                }),
                detail: "",
                bar: Array.from({ length: Math.min(d.total, MAX_SEGMENTS) }, (_, i) => i < d.used),
                tag: d.left ? { text: _t("%s LEFT", d.left), cls: "tag-outline" } : { text: _t("FINISHED"), cls: "tag-solid" },
            };
        }
        rows.push({ key: "drinks", label: _t("Drinks"), ...drinks });
        return rows
            .filter((row) => !only || only.includes(row.key))
            .map((row) => ({ ...row, current: row.key === current && !this.r.serve }));
    }

    get history() {
        const lines = this.r.voucher_history || [];
        const shown = lines.slice(-HISTORY_ROWS);
        return { shown, more: lines.length - shown.length };
    }

    // ------------------------------------------------------------ footer

    get secondary() {
        const r = this.r;
        if (r.what_to_do) {
            return [{ key: "enter_code", label: _t("Type code") }];
        }
        const labels = {
            undo: this.props.undoLeft ? _t("Undo %ss", this.props.undoLeft) : null,
            serve_more: _t("Serve more"),
            check_in_and_serve: _t("Check in & serve"),
            override: _t("Serve anyway"),
            retry: _t("Retry"),
            meal: _t("Serve meal"),
            dessert: _t("Serve dessert"),
            drinks: _t("Serve drink"),
            request_comp: _t("Request comp"),
            view_history: _t("History"),
        };
        // MEAL, DESSERT OR DRINK? offers all three; otherwise at most two beside the main button
        return (r.actions || [])
            .filter((a) => labels[a])
            .slice(0, r.status === "choose" ? 3 : 2)
            .map((a) => ({ key: a, label: labels[a] }));
    }

    get nextLabel() {
        if (this.r.what_to_do) {
            return _t("Scan again");
        }
        const left = this.props.nextLeft;
        return left ? _t("Scan next ▸ %ss", left) : _t("Scan next ▸");
    }
}
