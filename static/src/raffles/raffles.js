/** @odoo-module **/
/* Raffles & voting (client action ilri_raffles): raffle cards with draws and an inline pool editor,
 * vote categories with turnout and results, and the big screen switch. Managers act; event users read.
 * Winners are drawn on the server only. */

import { Component, onWillStart, onWillUnmount, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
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

// ------------------------------------------------------------ nominee photo: upload or camera, then crop
const PHOTO_TYPES = ["image/jpeg", "image/png", "image/webp", "image/heic", "image/heif"];
const PHOTO_MAX = 10 * 1024 * 1024;

// the crop as CSS: the same focal point and zoom in every shape (circle, portrait card)
export function cropStyle(crop) {
    const c = crop || { x: 50, y: 50, zoom: 1 };
    return "object-position:" + c.x + "% " + c.y + "%;transform:scale(" + c.zoom + ");transform-origin:" + c.x + "% " + c.y + "%";
}

export class IlriNomineePhotoDialog extends Component {
    static template = "ilri_event_voucher.NomineePhotoDialog";
    static components = { Dialog };
    static props = ["eventId?", "name", "src?", "crop?", "onUse", "onRemove?", "close"];

    setup() {
        this.orm = useService("orm");
        const crop = this.props.crop || {};
        this.state = useState({
            src: this.props.src || "", data: "", busy: false, error: "",
            crop: { x: crop.x ?? 50, y: crop.y ?? 50, zoom: crop.zoom ?? 1 },
        });
        this.touch = window.matchMedia && window.matchMedia("(pointer: coarse)").matches;
        this.drag = null;
        this.cropStyle = cropStyle;
    }
    get hasPhoto() {
        return Boolean(this.state.src);
    }
    async onFile(ev) {
        const file = ev.target.files && ev.target.files[0];
        ev.target.value = "";
        if (!file) {
            return;
        }
        this.state.error = "";
        const heic = /\.(heic|heif)$/i.test(file.name);
        if (!PHOTO_TYPES.includes(file.type) && !heic) {
            this.state.error = _t("Choose a JPG, PNG, WEBP or HEIC photo.");
            return;
        }
        if (file.size > PHOTO_MAX) {
            this.state.error = _t("This photo is larger than 10 MB.");
            return;
        }
        this.state.busy = true;
        try {
            const dataUrl = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(reader.result);
                reader.onerror = reject;
                reader.readAsDataURL(file);
            });
            // the server turns it upright, resizes it to 1200 px and strips EXIF (location included)
            const result = await this.orm.call("event.event", "ilri_photo_prepare", [dataUrl.split(",")[1]]);
            this.state.data = result.data;
            this.state.src = "data:image/jpeg;base64," + result.data;
            this.state.crop = { x: 50, y: 50, zoom: 1 };
        } catch (error) {
            this.state.error = (error && error.data && error.data.message) || _t("This photo could not be read.");
        } finally {
            this.state.busy = false;
        }
    }
    onZoom(ev) {
        this.state.crop.zoom = Number(ev.target.value);
    }
    onDown(ev) {
        if (!this.hasPhoto) {
            return;
        }
        ev.currentTarget.setPointerCapture(ev.pointerId);
        const box = ev.currentTarget.getBoundingClientRect();
        this.drag = { x: ev.clientX, y: ev.clientY, cx: this.state.crop.x, cy: this.state.crop.y, w: box.width, h: box.height };
    }
    onMove(ev) {
        if (!this.drag) {
            return;
        }
        const d = this.drag;
        const z = this.state.crop.zoom;
        const clamp = (v) => Math.round(Math.min(100, Math.max(0, v)) * 10) / 10;
        // dragging the picture right shows more of its left: the focal point moves left
        this.state.crop.x = clamp(d.cx - ((ev.clientX - d.x) / d.w) * (100 / z));
        this.state.crop.y = clamp(d.cy - ((ev.clientY - d.y) / d.h) * (100 / z));
    }
    onUp() {
        this.drag = null;
    }
    onKey(ev) {
        const moves = { ArrowLeft: [-2, 0], ArrowRight: [2, 0], ArrowUp: [0, -2], ArrowDown: [0, 2] };
        const move = moves[ev.key];
        if (move) {
            ev.preventDefault();
            this.state.crop.x = Math.min(100, Math.max(0, this.state.crop.x + move[0]));
            this.state.crop.y = Math.min(100, Math.max(0, this.state.crop.y + move[1]));
        }
    }
    use() {
        const values = { crop: { ...this.state.crop } };
        if (this.state.data) {
            values.data = this.state.data;
        }
        this.props.onUse(values, this.state.src);
        this.props.close();
    }
    remove() {
        if (this.props.onRemove) {
            this.props.onRemove();
        }
        this.props.close();
    }
}

// ------------------------------------------------------------ Add nominees (pick, open to everyone, import)
export class IlriNomineesDialog extends Component {
    static template = "ilri_event_voucher.NomineesDialog";
    static components = { Dialog };
    static props = ["eventId", "category", "onSave", "close"];

    setup() {
        this.orm = useService("orm");
        const c = this.props.category;
        this.current = new Set(c.nominees.map((p) => p.id));
        this.people = Object.fromEntries(c.nominees.map((p) => [p.id, p]));
        this.cropStyle = cropStyle;
        this.dialog = useService("dialog");
        this.state = useState({
            photos: {}, // registration id: {data, crop, remove, src}: saved with the nominees
            mode: c.nominee_mode === "any_attendee" ? "any" : "pick",
            search: "", rows: [], count: 0, picked: {},
            importText: "", preview: null,
            options: {
                nominees_checked_in: c.nominees_checked_in, allow_self_vote: c.allow_self_vote,
                show_photos: c.show_photos, finalist_count: c.finalist_count || 5,
                finalists_on: (c.finalist_count || 0) > 0,
            },
            busy: false,
        });
        onWillStart(() => this.load());
    }
    get locked() {
        return this.props.category.locked;
    }
    async load() {
        const result = await this.orm.call("event.event", "ilri_attendee_search", [[this.props.eventId], this.state.search, 80]);
        this.state.rows = result.rows;
        this.state.count = result.count;
    }
    onSearch(ev) {
        this.state.search = ev.target.value;
        clearTimeout(this.timer);
        this.timer = setTimeout(() => this.load(), 250);
    }
    initials(name) {
        const parts = (name || "").split(/\s+/).filter((p) => /^\p{L}/u.test(p));
        return parts.length ? (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase() : "?";
    }
    isCurrent(person) {
        return this.current.has(person.id);
    }
    toggle(person) {
        if (this.isCurrent(person) || this.locked) {
            return;
        }
        if (this.state.picked[person.id]) {
            delete this.state.picked[person.id];
        } else {
            this.state.picked[person.id] = person;
        }
    }
    get pickedCount() {
        return Object.keys(this.state.picked).length;
    }
    isSelected(person) {
        return this.isCurrent(person) || Boolean(this.state.picked[person.id]);
    }
    // the photo shown in a row's slot: one chosen in this dialog, else the saved one
    photoOf(person) {
        const pending = this.state.photos[person.id];
        if (pending) {
            return pending.remove ? null : { src: pending.src, crop: pending.crop };
        }
        const saved = this.people[person.id];
        return saved && saved.photo_url ? { src: saved.photo_url, crop: saved.crop } : null;
    }
    editPhoto(person) {
        const photo = this.photoOf(person);
        this.dialog.add(IlriNomineePhotoDialog, {
            eventId: this.props.eventId, name: person.name,
            src: photo ? photo.src : "", crop: photo ? photo.crop : undefined,
            onUse: (values, src) => {
                const previous = this.state.photos[person.id];
                // a re-crop of a photo chosen here keeps its data
                this.state.photos[person.id] = { ...values, data: values.data || (previous && previous.data) || undefined, src };
            },
            onRemove: () => {
                this.state.photos[person.id] = { remove: true };
            },
        });
    }
    async previewImport() {
        this.state.preview = await this.orm.call("event.event", "ilri_nominee_import_preview", [[this.props.eventId], this.state.importText]);
    }
    get importNew() {
        return (this.state.preview?.matched || []).filter((p) => !this.isCurrent(p));
    }
    get addCount() {
        if (this.state.mode === "pick") {
            return this.pickedCount;
        }
        if (this.state.mode === "import") {
            return this.importNew.length;
        }
        return 0;
    }
    get saveLabel() {
        if (this.state.mode === "any") {
            return _t("Open to everyone");
        }
        if (!this.addCount) {
            return _t("Save");
        }
        return this.addCount === 1 ? _t("Add 1 nominee") : _t("Add %s nominees", this.addCount);
    }
    async save() {
        const o = this.state.options;
        const values = {
            nominees_checked_in: o.nominees_checked_in, allow_self_vote: o.allow_self_vote, show_photos: o.show_photos,
            finalist_count: o.finalists_on ? Number(o.finalist_count) || 0 : 0,
        };
        const photos = {};
        for (const [id, photo] of Object.entries(this.state.photos)) {
            photos[id] = photo.remove ? { remove: true } : { data: photo.data, crop: photo.crop };
        }
        if (Object.keys(photos).length) {
            values.photos = photos;
        }
        if (!this.locked) {
            if (this.state.mode === "any") {
                values.nominee_mode = "any_attendee";
            } else {
                values.nominee_mode = "selected";
                values.add_ids = this.state.mode === "pick"
                    ? Object.keys(this.state.picked).map(Number)
                    : this.importNew.map((p) => p.id);
            }
        }
        this.state.busy = true;
        try {
            await this.props.onSave(values);
            this.props.close();
        } finally {
            this.state.busy = false;
        }
    }
}

// ------------------------------------------------------------ schedule (opens_at / closes_at)
export class IlriScheduleDialog extends Component {
    static template = "ilri_event_voucher.ScheduleDialog";
    static components = { Dialog };
    static props = ["category", "onSave", "close"];
    setup() {
        this.state = useState({ opens_at: this.props.category.opens_at, closes_at: this.props.category.closes_at });
    }
    async save() {
        await this.props.onSave({ opens_at: this.state.opens_at, closes_at: this.state.closes_at });
        this.props.close();
    }
}

// ------------------------------------------------------------ results for managers only
export class IlriPrivateResults extends Component {
    static template = "ilri_event_voucher.PrivateResults";
    static components = { Dialog };
    static props = ["eventId", "categoryId", "close"];
    setup() {
        this.orm = useService("orm");
        this.state = useState({ data: null });
        onWillStart(async () => {
            this.state.data = await this.orm.call("event.event", "ilri_vote_results_private", [[this.props.eventId], this.props.categoryId]);
        });
    }
    width(row) {
        const max = Math.max(1, ...this.state.data.rows.map((r) => r.votes));
        return `width: ${Math.max(2, (100 * row.votes) / max)}%`;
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
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.cropStyle = cropStyle;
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
    lifecycle(category) {
        const steps = [["draft", _t("Set up")], ["open", _t("Open")], ["closed", _t("Closed")], ["presented", _t("Presented")]];
        const index = steps.findIndex((s) => s[0] === category.phase);
        return steps.map(([key, label], i) => ({ key, label, status: i < index ? "done" : i === index ? "current" : "todo" }));
    }
    get screenLabel() {
        return this.d.event.screen_label || _t("Event details");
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
        // the launcher: link, QR, open full screen, connected displays
        return this.action.doAction({
            type: "ir.actions.client", tag: "ilri_screen_launcher", target: "new",
            params: { event_id: this.d.event.id },
        });
    }
    openPresenter(kind, id) {
        const query = kind ? `?kind=${kind}&id=${id}` : "";
        window.open(this.d.event.present_url + query, "ilri_presenter");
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
        this.edit("vote", { id: false, name: "", description: "", results_visible_to: "big_screen_only" });
    }
    editCategory(category) {
        this.edit("vote", { id: category.id, name: category.name, description: category.description,
                            results_visible_to: category.results_visible_to });
    }
    async saveCategory() {
        const draft = this.state.editing.draft;
        const isNew = !this.state.editing.id;
        const data = await this.call("ilri_vote_save", this.state.editing.id || false, {
            name: draft.name, description: draft.description, results_visible_to: draft.results_visible_to,
        });
        this.cancelEdit();
        const saved = isNew && data.votes.find((v) => v.id === data.saved_id);
        if (saved) {
            this.addNominees(saved);
        }
    }
    addNominees(category) {
        this.dialog.add(IlriNomineesDialog, {
            eventId: this.d.event.id,
            category,
            onSave: (values) => this.call("ilri_vote_nominees", category.id, values),
        });
    }
    removeNominee(category, person) {
        return this.call("ilri_vote_nominee_remove", category.id, person.id);
    }
    nomineePhoto(category, person) {
        this.dialog.add(IlriNomineePhotoDialog, {
            eventId: this.d.event.id, name: person.name, src: person.photo_url || "", crop: person.crop,
            onUse: (values) => this.call("ilri_vote_nominee_photo", category.id, person.id, values),
            onRemove: () => this.call("ilri_vote_nominee_photo", category.id, person.id, { remove: true }),
        });
    }
    schedule(category) {
        this.dialog.add(IlriScheduleDialog, {
            category,
            onSave: (values) => this.call("ilri_vote_action", category.id, "schedule", values),
        });
    }
    privateResults(category) {
        this.dialog.add(IlriPrivateResults, { eventId: this.d.event.id, categoryId: category.id });
    }
    reopen(category) {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Reopen %s?", category.name),
            body: _t("Voting opens again. The %s votes already cast are kept.", category.vote_count),
            confirmLabel: _t("Reopen voting"),
            confirm: () => this.voteAction(category, "reopen"),
            cancel: () => {},
        });
    }
    deleteCategory(category) {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Delete %s?", category.name),
            body: _t("The category and its nominees are removed."),
            confirmLabel: _t("Delete"),
            confirm: () => this.voteAction(category, "delete"),
            cancel: () => {},
        });
    }
    async voteAction(category, action) {
        await this.call("ilri_vote_action", category.id, action);
        if (action === "extend") {
            const updated = this.d.votes.find((v) => v.id === category.id);
            this.notification.add(_t("%s now closes at %s.", category.name, updated?.closes_label || ""), { type: "info" });
        }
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
