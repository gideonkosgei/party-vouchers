/** @odoo-module ignore **/
// Presenter (/event/<slug>/present): event managers run the big screen from a phone or a laptop. The
// server stores what the screen shows (a scene, or an item and its step); this page polls it every 1.5 s
// (which also keeps control of the presenter) and the big screen follows within 2 s.
//
// Text next to a ${} placeholder is built with string concatenation: the asset minifier may drop a space
// right before or after a placeholder.
function ilriPresenter() {
    "use strict";
    const app = document.getElementById("p_app");
    if (!app) {
        return;
    }
    const POLL_MS = 1500;
    const config = JSON.parse(app.dataset.config);
    const base = window.location.pathname.replace(/\/+$/, "");
    const esc = (text) =>
        String(text == null ? "" : text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
    const THUMBS = {
        idle: "Home", programme: "19:30", photos: "Photo", collage: "Prints", numbers: "128", thanks: "“ ”",
        greetings: "Karibu", cultures: "Luo · Kamba", poll: "A · B · C", milestones: "• — •", prizes: "1st", spotlight: "25 yrs",
    };

    let selected = config.kind ? { kind: config.kind, id: config.id } : null; // the item the steps are for
    let state = null;
    let pending = false;
    let error = "";
    let dragging = null;
    let rotationShown = "";

    async function rpc(path, params) {
        const response = await fetch(base + path, {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ jsonrpc: "2.0", method: "call", params }),
        });
        if (response.status === 404 || response.redirected) {
            throw new Error("You were signed out. Reload the page.");
        }
        const data = await response.json();
        if (data.error) {
            throw new Error((data.error.data && data.error.data.message) || data.error.message);
        }
        return data.result;
    }

    // ------------------------------------------------------------ static skeleton (the preview and inputs stay put)
    app.innerHTML = `
        <header class="p-head">
            <div class="p-head-title">
                <a class="p-back" href="${esc(config.back_url)}" aria-label="Back to the dashboard" title="Back to the dashboard">‹</a>
                <div><p class="p-caption">Big screen · Scenes</p><h1 class="p-title">${esc(config.name)}</h1></div>
            </div>
            <div class="p-head-status" id="p_status"></div>
        </header>
        <div class="p-control" id="p_control" hidden></div>
        <p class="p-error" id="p_error" role="alert" hidden></p>
        <main class="p-main">
            <section class="p-col p-col-screen">
                <div class="p-preview" id="p_preview">
                    <iframe title="What the big screen shows" src="${esc(config.preview_url)}" tabindex="-1"></iframe>
                </div>
                <p class="p-caption p-preview-label" id="p_label"></p>
                <div class="p-transport" id="p_transport"></div>
                <div class="p-item" id="p_item" hidden></div>
                <form class="p-card p-announce" id="p_announce" autocomplete="off">
                    <p class="p-caption">Announcement</p>
                    <input class="ilri-input" name="title" maxlength="80" placeholder="Title, e.g. Dinner is served" required/>
                    <input class="ilri-input" name="line" maxlength="160" placeholder="One line, e.g. Buffet opens at the Kibaki Grounds tent"/>
                    <button type="submit" class="ilri-btn">Show announcement</button>
                </form>
            </section>
            <section class="p-col p-col-scenes">
                <div class="p-card"><p class="p-caption">Scenes · tap to show now</p><div class="p-tiles" id="p_tiles"></div></div>
                <div class="p-card p-rotation" id="p_rotation"></div>
            </section>
            <aside class="p-col p-col-side">
                <div class="p-card p-queue" id="p_queue"></div>
                <div class="p-card p-approvals" id="p_approvals"></div>
            </aside>
        </main>`;
    const el = (id) => document.getElementById(id);

    // the 960×540 big screen scaled to its column
    const previewBox = el("p_preview");
    const frame = previewBox.querySelector("iframe");
    function fitPreview() {
        const scale = previewBox.clientWidth / 1920;
        frame.style.transform = "scale(" + scale + ")";
        previewBox.style.height = 1080 * scale + "px";
    }
    new ResizeObserver(fitPreview).observe(previewBox);
    fitPreview();

    const locked = () => !state || !state.control.mine;
    const dis = (cond) => (cond ? " disabled" : "");

    // ------------------------------------------------------------ rendering
    function renderStatus() {
        const n = state.displays;
        el("p_status").innerHTML =
            '<span class="p-conn' + (n ? " is-on" : "") + '"><span class="p-dot"></span>' +
            esc(n ? "Big screen connected · " + (n === 1 ? "1 display" : n + " displays") : "No big screen connected") + "</span>" +
            '<span class="p-live">' + esc("● Live: " + state.screen.label) + "</span>";
        el("p_label").textContent = "On screen: " + state.screen.label;
    }

    function renderControl() {
        const box = el("p_control");
        if (state.control.mine) {
            box.hidden = true;
            box.innerHTML = "";
            return;
        }
        box.hidden = false;
        box.innerHTML =
            "<p>" + esc(state.control.holder + " is presenting. Take control from " + state.control.holder + "?") + "</p>" +
            '<button type="button" class="ilri-btn ilri-btn-primary" data-act="take">Take control</button>';
    }

    function renderTransport() {
        const r = state.rotation;
        const interrupted = state.screen.interrupted;
        const pauseLabel = interrupted ? "Resume rotation" : r.paused ? "Resume rotation" : "Pause rotation";
        el("p_transport").innerHTML =
            '<button type="button" class="ilri-btn" data-act="scene_prev"' + dis(locked()) + ">◀ Previous</button>" +
            '<button type="button" class="ilri-btn ilri-btn-primary p-next" data-act="scene_next"' + dis(locked()) + ">Next scene ▶</button>" +
            '<button type="button" class="ilri-btn" data-act="' + (interrupted || r.paused ? "resume" : "pause") + '"' + dis(locked()) + ">" + esc(pauseLabel) + "</button>" +
            '<button type="button" class="ilri-btn" data-act="blank"' + dis(locked()) + ">Blank screen</button>" +
            (interrupted && r.resume ? '<p class="p-hint">' + esc("Rotation resumes with " + r.resume) + "</p>" : "");
    }

    function renderTiles() {
        el("p_tiles").innerHTML = state.tiles
            .map(
                (t) =>
                    '<button type="button" class="p-tile' + (t.current ? " is-current" : "") + (t.next ? " is-next" : "") +
                    (t.included ? "" : " is-out") + '" data-scene="' + t.key + '"' + dis(locked()) + ">" +
                    '<span class="p-thumb"><span>' + esc(THUMBS[t.key] || "") + "</span></span>" +
                    '<span class="p-tile-name">' + esc(t.name) + "</span>" +
                    '<span class="p-tile-status">' + esc(t.status) + "</span></button>"
            )
            .join("");
    }

    function renderRotation() {
        const r = state.rotation;
        const names = Object.fromEntries(state.tiles.map((t) => [t.key, t.name]));
        const order = r.scenes.concat(state.tiles.map((t) => t.key).filter((k) => !r.scenes.includes(k)));
        const signature = JSON.stringify([r, locked(), state.calm]);
        if (signature === rotationShown || dragging) {
            return; // unchanged, or a drag is in progress
        }
        rotationShown = signature;
        el("p_rotation").innerHTML =
            '<div class="p-rotation-head"><p class="p-caption">Auto-rotate</p>' +
            '<label class="p-switch"><input type="checkbox" name="auto"' + (r.auto ? " checked" : "") + dis(locked()) + "/><span>" + (r.auto ? "On" : "Off") + "</span></label>" +
            '<select class="ilri-input p-interval" name="interval"' + dis(locked()) + ">" +
            ["10", "20", "30", "60"].map((s) => '<option value="' + s + '"' + (r.interval === s ? " selected" : "") + ">" + s + " s</option>").join("") +
            "</select></div>" +
            '<div class="p-calm"><label class="p-switch"><input type="checkbox" name="calm"' + (state.calm ? " checked" : "") + dis(locked()) + "/><span>Calm mode</span></label>" +
            '<span class="p-hint">Simple fades on the big screen, no movement</span></div>' +
            '<ol class="p-rot-list">' +
            order
                .map(
                    (k) =>
                        '<li class="p-rot-row" draggable="' + (locked() ? "false" : "true") + '" data-key="' + k + '">' +
                        '<span class="p-grip" aria-hidden="true">⋮⋮</span>' +
                        '<label><input type="checkbox" data-include="' + k + '"' + (r.scenes.includes(k) ? " checked" : "") + dis(locked()) + "/> " +
                        esc(names[k] || k) + "</label>" +
                        '<span class="p-rot-move"><button type="button" class="p-mini" data-move="-1" aria-label="Move up"' + dis(locked()) + ">▲</button>" +
                        '<button type="button" class="p-mini" data-move="1" aria-label="Move down"' + dis(locked()) + ">▼</button></span></li>"
                )
                .join("") +
            "</ol>";
    }

    function absentLine(s) {
        return s.absent ? '<small class="p-absent-line">' + esc(s.on_behalf ? "Receiving on their behalf: " + s.on_behalf : "Absent") + "</small>" : "";
    }

    function renderItem() {
        const box = el("p_item");
        const item = state.item;
        if (!item) {
            box.hidden = true;
            box.innerHTML = "";
            return;
        }
        box.hidden = false;
        const service = item.kind === "service";
        // long service: every step jumps there; honorees have an Absent switch
        const steps = item.steps
            .map(
                (s) =>
                    '<li class="p-step is-' + s.status + (service ? " is-" + s.step : "") + '"><span class="p-step-mark" aria-hidden="true">' + (s.status === "done" ? "✓" : "") + "</span>" +
                    (service && s.status !== "current"
                        ? '<button type="button" class="p-step-label p-step-jump" data-jump="' + esc(s.key) + '"' + dis(locked()) + ">" + esc(s.label) + absentLine(s) + "</button>"
                        : '<span class="p-step-label">' + esc(s.label) + absentLine(s) + "</span>") +
                    (s.status === "current" ? '<span class="p-step-on">on screen</span>' : "") +
                    (s.step === "honoree"
                        ? '<button type="button" class="p-mini p-absent' + (s.absent ? " is-on" : "") + '" data-absent="' + s.ref + '" aria-pressed="' + (s.absent ? "true" : "false") + '"' + dis(locked()) + ">Absent</button>"
                        : "") +
                    "</li>"
            )
            .join("");
        const kindLabel = item.kind === "raffle" ? "Raffle" : service ? "Big screen segment" : "Voting";
        const next = item.next;
        box.innerHTML =
            '<p class="p-caption">' + esc(kindLabel + (item.kind === "raffle" && item.prize ? " · " + item.prize : "")) + "</p>" +
            '<h2 class="p-item-name">' + esc(item.name) + "</h2>" +
            (item.notice ? '<p class="p-notice">' + esc(item.notice) + "</p>" : "") +
            (item.kind === "vote" && item.phase === "open"
                ? '<p class="p-notice">Voting is open. <button type="button" class="ilri-link" data-act="live"' + dis(locked()) + ">Show live results</button></p>"
                : "") +
            (service
                ? '<label class="p-switch p-svc-auto"><input type="checkbox" name="svc_auto"' + (item.auto ? " checked" : "") + dis(locked()) + "/><span>Spotlights move on by themselves</span></label>"
                : "") +
            '<ol class="p-steps' + (service ? " p-steps-long" : "") + '">' + steps + "</ol>" +
            '<div class="p-actions"><button type="button" class="ilri-btn" data-act="back"' + dis(locked() || !item.can_back) + ">◀ Back</button>" +
            (!item.on_screen && !item.notice
                ? '<button type="button" class="ilri-btn ilri-btn-primary p-next" data-act="present"' + dis(locked()) + ">Show on screen ▶</button>"
                : '<button type="button" class="ilri-btn ilri-btn-primary p-next" data-act="next"' + dis(locked() || !next) + ">" + esc("Next ▶ " + (next ? next.label : "Done")) + "</button>") +
            "</div>" +
            '<div class="p-actions p-actions-2">' +
            (item.can_redraw ? '<button type="button" class="ilri-btn" data-act="redraw"' + dis(locked()) + ">Redraw (absent)</button>" : "") +
            (item.on_screen ? '<button type="button" class="ilri-btn" data-act="resume"' + dis(locked()) + ">Done · back to rotation</button>" : "") +
            "</div>";
    }

    function renderQueue() {
        el("p_queue").innerHTML =
            '<p class="p-caption">Up next</p><ul class="p-queue-list">' +
            state.queue
                .map(
                    (q, i) =>
                        '<li class="p-queue-row' + (selected && q.kind === selected.kind && q.id === selected.id ? " is-selected" : "") + '">' +
                        '<button type="button" class="p-queue-pick" data-pick="' + i + '"><span class="p-queue-name">' + esc(q.name) + "</span>" +
                        '<span class="p-queue-detail">' + esc(q.detail) + "</span></button>" +
                        (q.action2 ? '<button type="button" class="ilri-btn" data-queue2="' + i + '"' + dis(locked()) + ">" + esc(q.label2) + "</button>" : "") +
                        '<button type="button" class="ilri-btn" data-queue="' + i + '"' + dis(locked()) + ">" + esc(q.label) + "</button></li>"
                )
                .join("") +
            "</ul>";
    }

    function renderApprovals() {
        const a = state.approvals;
        el("p_approvals").innerHTML =
            '<p class="p-caption">' + esc("Waiting for approval · " + a.count) + "</p>" +
            (a.items.length
                ? '<ul class="p-appr-list">' +
                  a.items
                      .map(
                          (p) =>
                              '<li class="p-appr-row">' +
                              (p.thumb ? '<img class="p-appr-thumb" src="' + esc(p.thumb) + '" alt="" loading="lazy"/>' : '<span class="p-appr-kind">' + esc(p.kind_label) + "</span>") +
                              '<span class="p-appr-text"><span>' + esc(p.text || (p.kind === "photo" ? "(no caption)" : "")) + "</span>" +
                              "<small>" + esc((p.author || "") + (p.time ? " · " + p.time : "")) + "</small></span>" +
                              '<button type="button" class="ilri-btn ilri-btn-primary" data-approve="' + p.id + '">Approve</button>' +
                              '<button type="button" class="ilri-btn" data-hide="' + p.id + '">Hide</button></li>'
                      )
                      .join("") +
                  "</ul>"
                : '<p class="p-empty">Nothing waiting. Photos, notes and cultures from attendees appear here.</p>');
    }

    function render() {
        if (!state) {
            return;
        }
        renderStatus();
        renderControl();
        renderTransport();
        renderItem();
        renderTiles();
        renderRotation();
        renderQueue();
        renderApprovals();
        const box = el("p_error");
        box.hidden = !error;
        box.textContent = error;
        app.classList.toggle("is-busy", pending);
        el("p_announce").querySelectorAll("input, button").forEach((x) => (x.disabled = locked()));
    }

    // ------------------------------------------------------------ server
    async function refresh() {
        const result = await rpc("/state", selected && ["raffle", "vote", "service"].includes(selected.kind) ? { kind: selected.kind, id: selected.id } : {});
        if (!result || result.error) {
            throw new Error("This event no longer exists.");
        }
        state = result;
        if (!selected && state.item) {
            selected = { kind: state.item.kind, id: state.item.id };
        }
    }

    async function act(action, kind, id, value) {
        if (pending) {
            return;
        }
        pending = true;
        error = "";
        render();
        try {
            const params = { action };
            if (kind) {
                params.kind = kind;
                params.id = id;
            }
            if (value !== undefined) {
                params.value = value;
            }
            const result = await rpc("/action", params);
            if (result && !result.error) {
                state = result;
            }
        } catch (e) {
            error = e.message;
        } finally {
            pending = false;
            render();
        }
    }

    function rotationValue() {
        const rows = [...el("p_rotation").querySelectorAll(".p-rot-row")];
        return {
            auto: el("p_rotation").querySelector("input[name=auto]").checked,
            interval: el("p_rotation").querySelector("select[name=interval]").value,
            scenes: rows.filter((row) => row.querySelector("input[data-include]").checked).map((row) => row.dataset.key),
        };
    }
    function saveRotation() {
        rotationShown = "";
        act("rotation", null, null, rotationValue());
    }

    // ------------------------------------------------------------ events
    app.addEventListener("click", (ev) => {
        const button = ev.target.closest("button");
        if (!button || button.disabled || !state) {
            return;
        }
        const d = button.dataset;
        if (d.approve || d.hide) {
            act(d.approve ? "approve" : "hide", "post", Number(d.approve || d.hide));
            return;
        }
        if (d.scene) {
            act("show", null, null, { scene: d.scene });
            return;
        }
        if (d.jump) {
            const [step, ref] = d.jump.split(":");
            act("jump", "service", 0, { step, id: Number(ref) });
            return;
        }
        if (d.absent) {
            const row = state.item && state.item.steps.find((s) => s.step === "honoree" && s.ref === Number(d.absent));
            if (row && row.absent) {
                act("absent", "service", 0, { id: Number(d.absent), absent: false });
            } else {
                const name = window.prompt("Absent. Who receives the award on their behalf? (optional)", "");
                if (name !== null) {
                    act("absent", "service", 0, { id: Number(d.absent), absent: true, on_behalf: name });
                }
            }
            return;
        }
        if (d.move) {
            const row = button.closest(".p-rot-row");
            const sibling = d.move === "-1" ? row.previousElementSibling : row.nextElementSibling;
            if (sibling) {
                d.move === "-1" ? sibling.before(row) : sibling.after(row);
                saveRotation();
            }
            return;
        }
        if (d.act) {
            const action = d.act;
            if (["take", "blank", "scene_next", "scene_prev", "pause", "resume"].includes(action)) {
                act(action, selected && selected.kind, selected && selected.id);
            } else if (action === "redraw") {
                if (window.confirm("Mark this winner absent and draw again for the same prize?")) {
                    act("redraw", selected.kind, selected.id);
                }
            } else {
                act(action, selected.kind, selected.id);
            }
            return;
        }
        const index = d.queue !== undefined ? d.queue : d.queue2 !== undefined ? d.queue2 : d.pick;
        const q = state.queue[Number(index)];
        if (!q) {
            return;
        }
        if (q.kind === "raffle" || q.kind === "vote" || q.kind === "service") {
            selected = { kind: q.kind, id: q.id };
        }
        if (d.queue !== undefined || d.queue2 !== undefined) {
            const action = d.queue2 !== undefined ? q.action2 : q.action;
            if (q.kind === "scene") {
                act("show", null, null, { scene: q.id });
            } else {
                act(action, q.kind === "idle" ? null : q.kind, q.id);
            }
        } else if (q.kind === "raffle" || q.kind === "vote" || q.kind === "service") {
            pending = true;
            refresh()
                .catch((e) => (error = e.message))
                .finally(() => {
                    pending = false;
                    render();
                });
        }
    });

    el("p_item").addEventListener("change", (ev) => {
        if (ev.target.name === "svc_auto") {
            act("auto", "service", 0, { on: ev.target.checked });
        }
    });
    el("p_rotation").addEventListener("change", (ev) => {
        if (ev.target.name === "calm") {
            act("calm", null, null, { on: ev.target.checked });
        } else if (ev.target.matches("input, select")) {
            saveRotation();
        }
    });
    // drag to reorder the scenes of the rotation (laptops); phones use ▲ ▼
    el("p_rotation").addEventListener("dragstart", (ev) => {
        dragging = ev.target.closest(".p-rot-row");
        if (dragging) {
            dragging.classList.add("is-dragging");
            ev.dataTransfer.effectAllowed = "move";
        }
    });
    el("p_rotation").addEventListener("dragover", (ev) => {
        const over = ev.target.closest(".p-rot-row");
        if (!dragging || !over || over === dragging) {
            return;
        }
        ev.preventDefault();
        const box = over.getBoundingClientRect();
        ev.clientY < box.top + box.height / 2 ? over.before(dragging) : over.after(dragging);
    });
    el("p_rotation").addEventListener("dragend", () => {
        if (dragging) {
            dragging.classList.remove("is-dragging");
            dragging = null;
            saveRotation();
        }
    });

    el("p_announce").addEventListener("submit", (ev) => {
        ev.preventDefault();
        const form = ev.target;
        act("announce", null, null, { title: form.title.value, line: form.line.value });
    });

    async function poll() {
        if (!pending) {
            try {
                await refresh();
                if (!pending) {
                    error = error && error.startsWith("You were signed out") ? "" : error;
                    render();
                }
            } catch (e) {
                error = e.message;
                render();
            }
        }
        setTimeout(poll, POLL_MS);
    }
    poll();
}
if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ilriPresenter);
} else {
    ilriPresenter();
}
