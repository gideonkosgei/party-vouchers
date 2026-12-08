/** @odoo-module **/
/* Raffles & voting (client action ilri_raffles): raffle cards with draws and an inline pool editor,
 * vote categories with turnout and results, and the big screen switch. Managers act; event users read.
 * Winners are drawn on the server only. */

import { Component, onWillStart, onWillUnmount, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { DomainSelector } from "@web/core/domain_selector/domain_selector";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_service";

const REFRESH_MS = 15000;

// ------------------------------------------------------------ attendee picker (pool, nominees)
export class IlriAttendeePicker extends Component {
    static template = "ilri_event_voucher.AttendeePicker";
    static components = { Dialog };
    static props = ["eventId", "title", "selected", "onDone", "close"];

    setup() {
        this.orm = useService("orm");
        this.state = useState({ search: "", rows: [], count: 0, picked: {} });
        for (const person of this.props.selected) {
            this.state.picked[person.id] = person;
        }
        onWillStart(() => this.load());
    }
    async load() {
        const result = await this.orm.call("event.event", "ilri_attendee_search", [[this.props.eventId], this.state.search, 60]);
        this.state.rows = result.rows;
        this.state.count = result.count;
    }
    onSearch(ev) {
        this.state.search = ev.target.value;
        clearTimeout(this.timer);
        this.timer = setTimeout(() => this.load(), 250);
    }
    toggle(person) {
        if (this.state.picked[person.id]) {
            delete this.state.picked[person.id];
        } else {
            this.state.picked[person.id] = person;
        }
    }
    get pickedList() {
        return Object.values(this.state.picked);
    }
    done() {
        this.props.onDone(this.pickedList);
        this.props.close();
    }
}

// ------------------------------------------------------------ typed confirmation (reset)
export class IlriTypedConfirm extends Component {
    static template = "ilri_event_voucher.TypedConfirm";
    static components = { Dialog };
    static props = ["title", "body", "expected", "confirmLabel", "onConfirm", "close"];
    setup() {
        this.state = useState({ text: "" });
    }
    get ok() {
        return this.state.text.trim().toLowerCase() === this.props.expected.trim().toLowerCase();
    }
    async confirm() {
        await this.props.onConfirm(this.state.text);
        this.props.close();
    }
}

// ------------------------------------------------------------ the page
export class IlriRaffles extends Component {
    static template = "ilri_event_voucher.Raffles";
    static components = { DomainSelector };
    static props = { ...standardActionServiceProps };

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.state = useState({
            data: null,
            tab: this.props.action.params?.tab || "raffles",
            editing: null, // { kind: 'raffle' | 'vote', id, draft }
            poolCount: null,
            busy: false,
            openLog: {},
        });
        onWillStart(async () => {
            const eventId = this.props.action.context?.default_event_id || this.props.action.params?.event_id;
            await this.load(eventId);
        });
        this.timer = setInterval(() => {
            if (!this.state.editing && !this.state.busy && !document.hidden) {
                this.load(this.d.event?.id);
            }
        }, REFRESH_MS);
        onWillUnmount(() => clearInterval(this.timer));
    }

    get d() {
        return this.state.data;
    }
    get canEdit() {
        return this.d.can_edit;
    }

    async load(eventId) {
        this.state.data = await this.orm.call("event.event", "ilri_raffles_load", [eventId || false]);
    }
    async call(method, ...args) {
        this.state.busy = true;
        try {
            const data = await this.orm.call("event.event", method, [[this.d.event.id], ...args]);
            if (data && data.events) {
                this.state.data = data;
            }
            return data;
        } finally {
            this.state.busy = false;
        }
    }
    switchEvent(ev) {
        this.state.editing = null;
        this.load(parseInt(ev.target.value));
    }

    // ------------------------------------------------------------ labels
    raffleBadge(raffle) {
        return {
            live: ["ilri-badge-solid", _t("LIVE")],
            ready: ["ilri-badge-outline", _t("READY")],
            draft: ["ilri-badge-dashed", _t("DRAFT")],
            done: ["ilri-badge-struck", _t("DONE")],
        }[raffle.state];
    }
    voteBadge(category) {
        return {
            open: ["ilri-badge-solid", _t("OPEN")],
            scheduled: ["ilri-badge-outline", _t("OPENS LATER")],
            draft: ["ilri-badge-dashed", _t("DRAFT")],
            closed: ["ilri-badge-outline", _t("CLOSED")],
            published: ["ilri-badge-struck", _t("PUBLISHED")],
        }[category.phase];
    }
    get screenLabel() {
        const state = this.d.event.screen_state || "idle";
        const [kind, id] = state.split(":");
        if (kind === "raffle") {
            const raffle = this.d.raffles.find((r) => String(r.id) === id);
            return raffle ? _t("Raffle · %s", raffle.name) : _t("Idle");
        }
        if (kind === "vote") {
            const category = this.d.votes.find((v) => String(v.id) === id);
            return category ? _t("Results · %s", category.name) : _t("Idle");
        }
        return _t("Idle (event details)");
    }
    nextPrize(raffle) {
        return raffle.prizes.find((p) => !p.winner);
    }
    lastWinner(raffle) {
        const drawn = raffle.log.find((l) => l.state === "winner");
        return drawn;
    }

    // ------------------------------------------------------------ big screen
    openScreen() {
        window.open(this.d.event.screen_url, "ilri_big_screen");
    }
    show(state) {
        return this.call("ilri_screen_show", state);
    }
    newScreenLink() {
        this.dialog.add(IlriTypedConfirm, {
            title: _t("New big screen link"),
            body: _t("The screen open now stops updating. Type NEW to make a new link."),
            expected: "NEW",
            confirmLabel: _t("Make a new link"),
            onConfirm: () => this.call("ilri_screen_new_key"),
        });
    }

    // ------------------------------------------------------------ raffles
    newRaffle() {
        this.state.tab = "raffles";
        this.edit("raffle", {
            id: false, name: "", prizes: [{ name: _t("1st prize") }], pool_mode: "all_checked_in", selected: [],
            pool_domain: "[]", must_be_checked_in: true, exclude_previous_winners: true, include_comps: false,
            state: "draft",
        });
    }
    editRaffle(raffle) {
        this.edit("raffle", {
            ...raffle, prizes: raffle.prizes.map((p) => ({ name: p.name, locked: !!p.winner })),
            selected: [...raffle.selected],
        });
    }
    edit(kind, values) {
        this.state.editing = { kind, id: values.id, draft: JSON.parse(JSON.stringify(values)) };
        if (kind === "raffle") {
            this.refreshPool();
        }
    }
    cancelEdit() {
        this.state.editing = null;
        this.state.poolCount = null;
    }
    isEditing(kind, id) {
        return this.state.editing && this.state.editing.kind === kind && this.state.editing.id === id;
    }
    setPool(key, value) {
        this.state.editing.draft[key] = value;
        this.refreshPool();
    }
    poolValues(draft) {
        return {
            pool_mode: draft.pool_mode, pool_domain: draft.pool_domain,
            must_be_checked_in: draft.must_be_checked_in, exclude_previous_winners: draft.exclude_previous_winners,
            include_comps: draft.include_comps, selected_ids: draft.selected.map((p) => p.id),
        };
    }
    refreshPool() {
        clearTimeout(this.poolTimer);
        this.poolTimer = setTimeout(async () => {
            const editing = this.state.editing;
            if (!editing || editing.kind !== "raffle") {
                return;
            }
            this.state.poolCount = await this.orm.call("event.event", "ilri_raffle_pool_count",
                [[this.d.event.id], editing.id || false, this.poolValues(editing.draft)]);
        }, 200);
    }
    addPrize() {
        const prizes = this.state.editing.draft.prizes;
        const ordinals = [_t("1st prize"), _t("2nd prize"), _t("3rd prize")];
        prizes.push({ name: ordinals[prizes.length] || _t("%sth prize", prizes.length + 1) });
    }
    removePrize(index) {
        this.state.editing.draft.prizes.splice(index, 1);
    }
    pickPool() {
        this.dialog.add(IlriAttendeePicker, {
            eventId: this.d.event.id,
            title: _t("Attendees in the pool"),
            selected: this.state.editing.draft.selected,
            onDone: (people) => this.setPool("selected", people),
        });
    }
    onDomain(domain) {
        this.setPool("pool_domain", domain);
    }
    async saveRaffle(markReady = false) {
        const draft = this.state.editing.draft;
        const values = {
            name: draft.name, prizes: draft.prizes.map((p) => p.name), ...this.poolValues(draft),
        };
        if (markReady) {
            values.state = "ready";
        }
        await this.call("ilri_raffle_save", this.state.editing.id || false, values);
        this.cancelEdit();
    }
    async raffleAction(raffle, action) {
        const data = await this.call("ilri_raffle_action", raffle.id, action);
        if (action === "draw" || action === "redraw") {
            const updated = data.raffles.find((r) => r.id === raffle.id);
            const winner = updated && updated.log.find((l) => l.state === "winner");
            if (winner) {
                this.notification.add(_t("%(prize)s: %(name)s (No. %(ticket)s)", winner), { type: "success" });
            }
        }
    }
    resetRaffle(raffle) {
        this.dialog.add(IlriTypedConfirm, {
            title: _t("Reset %s", raffle.name),
            body: _t("All draws of this raffle become void (they stay in the log) and everyone is back in the pool. Type the raffle name to confirm."),
            expected: raffle.name,
            confirmLabel: _t("Reset raffle"),
            onConfirm: (text) => this.call("ilri_raffle_action", raffle.id, "reset", text),
        });
    }
    exportUrl(kind) {
        return `/ilri_voucher/raffle_export/${this.d.event.id}/${kind}`;
    }
    toggleLog(raffle) {
        this.state.openLog[raffle.id] = !this.state.openLog[raffle.id];
    }

    // ------------------------------------------------------------ voting
    newCategory() {
        this.state.tab = "voting";
        this.edit("vote", {
            id: false, name: "", description: "", opens_at: "", closes_at: "", nominee_mode: "selected",
            nominees: [], allow_self_vote: false, show_live_results: true, results_visible_to: "big_screen_only",
        });
    }
    editCategory(category) {
        this.edit("vote", { ...category, nominees: [...category.nominees] });
    }
    pickNominees() {
        this.dialog.add(IlriAttendeePicker, {
            eventId: this.d.event.id,
            title: _t("Nominees"),
            selected: this.state.editing.draft.nominees,
            onDone: (people) => (this.state.editing.draft.nominees = people),
        });
    }
    async saveCategory() {
        const draft = this.state.editing.draft;
        await this.call("ilri_vote_save", this.state.editing.id || false, {
            name: draft.name, description: draft.description, opens_at: draft.opens_at, closes_at: draft.closes_at,
            nominee_mode: draft.nominee_mode, nominee_ids: draft.nominees.map((p) => p.id),
            allow_self_vote: draft.allow_self_vote, show_live_results: draft.show_live_results,
            results_visible_to: draft.results_visible_to,
        });
        this.cancelEdit();
    }
    voteAction(category, action) {
        return this.call("ilri_vote_action", category.id, action);
    }
    voteSetting(key, value) {
        return this.call("ilri_vote_settings", { [key]: value });
    }
    barWidth(category, row) {
        const max = Math.max(1, ...category.results.map((r) => r.votes));
        return `width: ${Math.max(2, (100 * row.votes) / max)}%`;
    }
}

registry.category("actions").add("ilri_raffles", IlriRaffles);
