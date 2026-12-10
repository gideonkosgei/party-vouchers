/** @odoo-module ignore **/
// Presenter (/event/<slug>/present): the evening as a rundown of segments; one big button does exactly the
// next step. The page answers two questions: what is on the big screen now, and what happens when I press
// Next. It polls the server every 1.5 s (the same state the big screen renders), which is also its heartbeat.
//
// Several presenters: every open page is a session (a key kept for the tab). Exactly one session drives;
// the others follow, with every control disabled, and can ask to present or take over. Every command
// carries the session key and the server refuses any other session's commands.
//
// Keys: → PageDown Space = Next (clickers send these), ← PageUp = Back, B = Blank, F = Freeze.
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
    const CONFIRM_MS = 3000;
    const config = JSON.parse(app.dataset.config);
    const base = window.location.pathname.replace(/\/+$/, "");
    const esc = (text) =>
        String(text == null ? "" : text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
    const THUMBS = {
        idle: "Home", programme: "19:30", photos: "Photo", collage: "Prints", numbers: "128", thanks: "“ ”",
        greetings: "Karibu", cultures: "Luo · Kamba", poll: "A · B · C", milestones: "• — •", prizes: "1st", spotlight: "25 yrs",
    };
    const TYPE_LABEL = {
        scene_loop: "Scene loop", title_card: "Title card", vote_category: "Voting", raffle: "Raffle",
        long_service: "Long service", winners: "Winners", announcement: "Announcement", custom: "Custom",
    };

    // the session key: one per browser tab, kept across reloads of that tab
    const session = (() => {
        let key = "";
        try {
            key = window.sessionStorage.getItem("ilri_presenter_session") || "";
        } catch {
            key = "";
        }
        if (!/^[\w-]{8,40}$/.test(key)) {
            const bytes = new Uint8Array(12);
            window.crypto.getRandomValues(bytes);
            key = "p-" + Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
            try {
                window.sessionStorage.setItem("ilri_presenter_session", key);
            } catch {
                // private mode: a new key per load is fine
            }
        }
        return key;
    })();

    let state = null;
    let pending = false;
    let error = "";
    let armed = null; // {action, until}: a side-effect command waiting for its second tap
    let armedTimer = null;
    let previewId = null; // the rundown row opened for a preview
    let dragging = null;
    let rotationShown = "";
    let notesDirty = false;
    let sheetOpen = false;
    let menuOpen = false;
    let polledAt = 0;
    const focusItem = config.kind ? { kind: config.kind, id: config.id } : null;

    async function rpc(path, params) {
        const response = await fetch(base + path, {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ jsonrpc: "2.0", method: "call", params: Object.assign({ session }, params) }),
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
        <header class="p-top">
            <div class="p-top-title">
                <a class="p-back" href="${esc(config.back_url)}" aria-label="Back to the dashboard" title="Back to the dashboard">‹</a>
                <div class="p-top-name"><p class="p-caption">Presenter</p><h1 class="p-title">${esc(config.name)}</h1></div>
                <span class="p-role" id="p_role"></span>
            </div>
            <div class="p-top-tools">
                <div class="p-handover" id="p_handover"></div>
                <span class="p-conn" id="p_conn"></span>
            </div>
        </header>
        <div class="p-banners" id="p_banners"></div>
        <p class="p-error" id="p_error" role="alert" hidden></p>
        <main class="p-grid">
            <aside class="p-left" id="p_left" aria-label="Rundown">
                <div class="p-left-head">
                    <p class="p-caption">Rundown</p>
                    <button type="button" class="p-sheet-close" data-sheet="close" aria-label="Close the rundown">Close ▾</button>
                </div>
                <ol class="p-rundown" id="p_rundown"></ol>
                <button type="button" class="ilri-btn p-add" id="p_add" data-edit="new">+ Add segment</button>
            </aside>
            <section class="p-centre">
                <div class="p-now-head"><p class="p-caption">On the big screen now</p><span class="p-now-label" id="p_label"></span></div>
                <div class="p-preview" id="p_preview">
                    <iframe title="What the big screen shows" src="${esc(config.preview_url)}" tabindex="-1"></iframe>
                    <span class="p-live-badge" id="p_live">● LIVE</span>
                </div>
                <div class="p-next-row">
                    <div class="p-next-thumb" id="p_thumb"></div>
                    <button type="button" class="p-next" id="p_next" data-cmd="next"></button>
                </div>
                <div class="p-phone-row" id="p_phone"></div>
                <div class="p-secondary" id="p_secondary"></div>
                <details class="p-notes" id="p_notes_box" open>
                    <summary class="p-caption">Notes for the MC</summary>
                    <div id="p_notes"></div>
                </details>
            </section>
            <aside class="p-right">
                <div class="p-card p-quick" id="p_quick"></div>
                <div class="p-card p-context" id="p_context" hidden></div>
                <button type="button" class="p-card p-appr-line" id="p_appr_line" data-drawer="open"></button>
                <div class="p-card p-people" id="p_people"></div>
                <details class="p-card p-more" id="p_more">
                    <summary class="p-caption">More controls · scenes, rotation, polls</summary>
                    <div class="p-tiles" id="p_tiles"></div>
                    <div class="p-rotation" id="p_rotation"></div>
                    <div class="p-queue" id="p_queue"></div>
                </details>
            </aside>
        </main>
        <button type="button" class="p-sheet-bar" id="p_sheet_bar" data-sheet="open"></button>
        <div class="p-scrim" id="p_scrim" hidden></div>
        <aside class="p-drawer" id="p_drawer" aria-label="Waiting for approval" hidden>
            <div class="p-drawer-head"><p class="p-caption" id="p_drawer_title">Waiting for approval</p>
                <button type="button" class="ilri-btn" data-drawer="close">Close</button></div>
            <div class="p-drawer-body" id="p_drawer_body"></div>
        </aside>
        <div class="p-dialog" id="p_dialog" role="dialog" aria-modal="true" hidden></div>`;
    const el = (id) => document.getElementById(id);

    // the 1920×1080 big screen scaled to its column
    const previewBox = el("p_preview");
    const frame = previewBox.querySelector("iframe");
    function fitPreview() {
        const scale = previewBox.clientWidth / 1920;
        frame.style.transform = "scale(" + scale + ")";
        previewBox.style.height = 1080 * scale + "px";
    }
    new ResizeObserver(fitPreview).observe(previewBox);
    fitPreview();
    const phone = window.matchMedia("(max-width: 767.98px)");
    if (phone.matches) {
        el("p_notes_box").open = false; // phones: notes collapsed
    }

    const driving = () => Boolean(state && state.control.mine);
    const dis = (cond) => (cond ? " disabled" : "");
    const plural = (n, one, many) => (n === 1 ? one : many.replace("%s", n));
    const liveRow = () => state && state.rundown.find((r) => r.live);

    // ------------------------------------------------------------ header and banners
    function renderTop() {
        const c = state.control;
        const role = el("p_role");
        role.className = "p-role is-" + c.role;
        role.textContent = c.mine ? "Driving" : "Following";
        const n = state.displays;
        const conn = el("p_conn");
        conn.className = "p-conn" + (n ? " is-on" : "");
        conn.innerHTML = '<span class="p-dot"></span>' + esc(n ? plural(n, "1 display", "%s displays") : "No display");
        const box = el("p_handover");
        if (c.mine) {
            const others = state.people.filter((p) => !p.me);
            box.innerHTML =
                (state.owner_handover
                    ? '<button type="button" class="ilri-btn ilri-btn-primary" data-cmd="owner">' +
                      esc("Hand over to " + state.owner_handover.name + " for " + state.owner_handover.title) + "</button>"
                    : "") +
                '<div class="p-menu">' +
                '<button type="button" class="ilri-btn p-menu-btn" data-menu="toggle" aria-expanded="' + menuOpen + '"' + dis(!others.length) + ">Hand over ▾</button>" +
                (menuOpen && others.length
                    ? '<ul class="p-menu-list" role="menu">' +
                      others
                          .map(
                              (p) =>
                                  '<li><button type="button" role="menuitem" data-offer="' + esc(p.key) + '">' +
                                  '<span class="p-avatar">' + esc(p.initials) + "</span><span>" + esc(p.name) +
                                  "<small>" + esc(p.device) + "</small></span></button></li>"
                          )
                          .join("") +
                      "</ul>"
                    : "") +
                "</div>";
        } else {
            const asking = state.handover && state.handover.kind === "ask" && !state.handover.incoming;
            box.innerHTML =
                '<button type="button" class="ilri-btn ilri-btn-primary" data-cmd="ask"' + dis(asking) + ">" + (asking ? "Asked…" : "Ask to present") + "</button>" +
                '<button type="button" class="ilri-btn p-emergency" data-cmd="emergency">Take over now</button>';
        }
    }

    function renderBanners() {
        const c = state.control;
        const parts = [];
        const h = state.handover;
        if (state.test_banner) {
            parts.push('<div class="ilri-test-stripe" role="status"><span>' + esc(state.test_banner.label) + "</span></div>");
        }
        if (state.notice) {
            parts.push(
                '<div class="p-banner"><p>' + esc(state.notice) + '</p><button type="button" class="ilri-btn" data-cmd="notice_ok">OK</button></div>'
            );
        }
        if (h && h.incoming && (h.kind === "offer" || h.kind === "owner")) {
            parts.push(
                '<div class="p-banner is-strong"><p>' +
                    esc(h.from_name + " wants to hand over to you" + (h.segment_title ? " for " + h.segment_title : "") + ".") +
                    '</p><div class="p-banner-actions"><button type="button" class="ilri-btn ilri-btn-primary" data-cmd="handover_accept">Accept</button>' +
                    '<button type="button" class="ilri-btn" data-cmd="handover_decline">Decline</button></div></div>'
            );
        } else if (h && h.incoming && h.kind === "ask") {
            parts.push(
                '<div class="p-banner is-strong"><p>' + esc(h.from_name + " asks to present.") +
                    '</p><div class="p-banner-actions"><button type="button" class="ilri-btn ilri-btn-primary" data-cmd="allow">Allow</button>' +
                    '<button type="button" class="ilri-btn" data-cmd="deny">Not now</button></div></div>'
            );
        } else if (h && !h.incoming) {
            parts.push(
                '<div class="p-banner"><p>' +
                    esc((h.kind === "ask" ? "Waiting for " + h.to_name + " to answer" : "Waiting for " + h.to_name + " to accept") + " · " + h.seconds + " s") +
                    "</p></div>"
            );
        }
        if (!c.mine && c.disconnected) {
            parts.push(
                '<div class="p-banner is-strong"><p>' + esc("Presenter disconnected · " + c.driver.name + " stopped responding.") +
                    '</p><button type="button" class="ilri-btn ilri-btn-primary" data-cmd="takeover">Take over</button></div>'
            );
        } else if (!c.mine && c.driver) {
            const mine = state.my_segment;
            parts.push(
                '<div class="p-banner is-follow"><p><b>' + esc(c.driver.name + " is presenting.") + "</b> You'll see every change live." +
                    (mine ? " " + esc("Your segment: " + mine.title + (mine.time ? " · " + mine.time : "") + ".") : "") + "</p></div>"
            );
        }
        el("p_banners").innerHTML = parts.join("");
    }

    // ------------------------------------------------------------ rundown
    function stepDots(row) {
        if (!row.steps.length || row.steps.length > 40) {
            return "";
        }
        return (
            '<span class="p-dots" aria-hidden="true">' +
            row.steps.map((s) => '<i class="is-' + s.status + '"></i>').join("") +
            "</span>"
        );
    }

    function renderRundown() {
        if (dragging) {
            return;
        }
        const rows = state.rundown;
        const canDrag = state.can_edit;
        el("p_rundown").innerHTML = rows.length
            ? rows
                  .map((r) => {
                      const open = r.id === previewId;
                      return (
                          '<li class="p-seg is-' + r.state + (r.live ? " is-live" : "") + (open ? " is-open" : "") + '" data-seg="' + r.id + '"' +
                          (canDrag ? ' draggable="true"' : "") + ">" +
                          '<button type="button" class="p-seg-main" data-preview="' + r.id + '" aria-expanded="' + open + '">' +
                          '<span class="p-seg-time">' + esc(r.time || "—") + "</span>" +
                          '<span class="p-seg-text"><span class="p-seg-title">' + esc(r.title) + "</span>" +
                          '<span class="p-seg-sum">' + esc(r.summary) + "</span>" + (r.live ? stepDots(r) : "") + "</span>" +
                          (r.owner ? '<span class="p-avatar" title="' + esc(r.owner.name) + '">' + esc(r.owner.initials) + "</span>" : "") +
                          "</button>" +
                          (open ? segmentPreview(r) : "") +
                          "</li>"
                      );
                  })
                  .join("")
            : '<li class="p-empty">The rundown is empty. Add a segment.</li>';
        el("p_add").hidden = !state.can_edit;
        const live = liveRow();
        el("p_sheet_bar").innerHTML =
            '<span class="p-sheet-now">' + esc(live ? live.title + " · " + live.summary : "Rundown") + "</span><span>Rundown ▴</span>";
    }

    function segmentPreview(r) {
        // the live segment: any step is a jump (never a side effect)
        const jump = r.live && driving() && !state.frozen;
        const steps = r.steps
            .map(
                (s, i) =>
                    '<li class="p-pstep is-' + s.status + '"><span class="p-pstep-mark">' + (s.status === "done" ? "✓" : s.status === "current" ? "●" : "") + "</span>" +
                    (jump && s.status !== "current"
                        ? '<button type="button" class="p-pstep-jump" data-jump="' + i + '">' + esc(s.label) + "</button>"
                        : esc(s.label)) +
                    (s.effect ? '<small>' + esc(s.effect) + "</small>" : "") + "</li>"
            )
            .join("");
        return (
            '<div class="p-seg-preview">' +
            '<p class="p-caption">' + esc(TYPE_LABEL[r.type] || r.type) + (r.owner ? " · " + esc(r.owner.name) : "") + "</p>" +
            (steps ? '<ol class="p-psteps">' + steps + "</ol>" : "") +
            (r.notes ? '<p class="p-seg-notes">' + esc(r.notes) + "</p>" : "") +
            '<div class="p-seg-actions">' +
            (r.live
                ? '<span class="p-hint">' + (jump ? "On the big screen now · tap a step to jump there" : "On the big screen now") + "</span>"
                : '<button type="button" class="ilri-btn ilri-btn-primary" data-go="' + r.id + '"' + dis(!driving()) + ">" +
                  (armed && armed.action === "go:" + r.id ? "Tap again: the big screen changes" : "Go to this segment") + "</button>") +
            (state.can_edit ? '<button type="button" class="ilri-btn" data-edit="' + r.id + '">Edit</button>' : "") +
            "</div>" +
            (r.live ? "" : '<p class="p-hint">The big screen changes only when you go to it.</p>') +
            "</div>"
        );
    }

    // ------------------------------------------------------------ centre: now, next, notes
    function renderNow() {
        el("p_label").textContent = state.screen.label;
        el("p_live").textContent = state.frozen ? "❚❚ FROZEN" : state.screen.kind === "blank" ? "● BLANK" : "● LIVE";
        el("p_live").classList.toggle("is-frozen", Boolean(state.frozen));
    }

    function nextCaption(n) {
        if (!n) {
            return "";
        }
        if (n.action === "segment" || n.action === "end") {
            const row = state.rundown.find((r) => r.id === n.segment);
            return row && n.action === "segment" ? TYPE_LABEL[row.type] || "" : "";
        }
        const live = liveRow();
        return live ? live.title : "";
    }

    function renderNext() {
        const n = state.next;
        const thumb = el("p_thumb");
        thumb.innerHTML = n
            ? '<p class="p-caption">' + (driving() ? "Next" : "Coming up") + "</p>" +
              '<span class="p-thumb-kind">' + esc(nextCaption(n)) + "</span>" +
              '<span class="p-thumb-label">' + esc(n.label) + "</span>" +
              (n.detail ? '<span class="p-thumb-kind">' + esc(n.detail) + "</span>" : "")
            : '<p class="p-caption">Next</p><span class="p-thumb-label">End of the rundown</span>';
        const button = el("p_next");
        const isArmed = armed && armed.action === "next";
        let title;
        let sub;
        if (!n) {
            title = "Nothing next";
            sub = "Add a segment to the rundown";
        } else if (n.disabled) {
            title = "Frozen";
            sub = "Unfreeze (F) to go on";
        } else if (isArmed) {
            title = "Tap again to " + (n.verb || "continue");
            sub = (n.effect || "") + " · " + Math.max(Math.ceil((armed.until - Date.now()) / 1000), 1) + " s";
        } else {
            title = "Next: " + n.label;
            sub = n.effect || (n.action === "sub" ? "Within this step" : "No side effects");
        }
        button.innerHTML =
            '<span class="p-next-title">' + esc(title) + (isArmed || !n || n.disabled ? "" : " ▶") + "</span>" +
            '<span class="p-next-sub">' + esc(sub) + "</span>";
        button.disabled = !driving() || !n || Boolean(n.disabled) || pending;
        button.classList.toggle("is-armed", Boolean(isArmed));
        button.classList.toggle("has-effect", Boolean(n && n.confirm));
    }

    function renderSecondary() {
        const live = liveRow();
        const locked = !driving() || state.frozen;
        const atStart = !live || (live.steps.findIndex((x) => x.status === "current") <= 0 && state.screen.step !== "spotlight");
        const undo = state.undo;
        const blank = state.screen.kind === "blank";
        el("p_phone").innerHTML =
            '<button type="button" class="ilri-btn" data-cmd="step_back"' + dis(locked || atStart) + ">◀ Back</button>" +
            '<button type="button" class="ilri-btn' + (blank ? " is-on" : "") + '" data-cmd="' + (blank && state.back ? "back_to" : "blank") + '"' + dis(!driving()) + ">" +
            (blank ? "Unblank" : "Blank") + "</button>";
        el("p_secondary").innerHTML =
            '<button type="button" class="ilri-btn" data-cmd="step_back"' + dis(locked || atStart) + ">◀ Back</button>" +
            '<button type="button" class="ilri-btn" data-cmd="step_restart"' + dis(locked || !live) + ">Restart step</button>" +
            '<button type="button" class="ilri-btn" data-cmd="segment_skip"' + dis(locked || !state.rundown.some((r) => r.state === "pending" || r.live)) + ">Skip segment</button>" +
            (undo
                ? '<button type="button" class="ilri-btn p-undo" data-cmd="undo"' + dis(!driving()) + ">" + esc("Undo last step · " + undo.seconds + " s") + "</button>"
                : "");
    }

    function renderNotes() {
        const live = liveRow();
        const box = el("p_notes");
        const target = live || (state.next && state.rundown.find((r) => r.id === state.next.segment));
        const signature = JSON.stringify([target && target.id, target && target.notes, state.can_edit]);
        if (notesDirty || box.dataset.sig === signature) {
            return;
        }
        box.dataset.sig = signature;
        if (!target) {
            box.innerHTML = '<p class="p-empty">No segment on the big screen yet.</p>';
            return;
        }
        box.innerHTML =
            '<p class="p-notes-for">' + esc(target.title) + "</p>" +
            (state.can_edit
                ? '<textarea class="ilri-input p-notes-text" data-notes="' + target.id + '" rows="4" placeholder="Names to pronounce, cues, reminders…">' + esc(target.notes) + "</textarea>" +
                  '<p class="p-hint" id="p_notes_hint">Saved for every presenter when you leave the box.</p>'
                : '<p class="p-notes-text">' + esc(target.notes || "No notes.") + "</p>");
    }

    // ------------------------------------------------------------ right: quick actions, context, people
    function renderQuick() {
        const locked = !driving();
        const blank = state.screen.kind === "blank";
        el("p_quick").innerHTML =
            '<p class="p-caption">Quick actions</p><div class="p-quick-grid">' +
            '<button type="button" class="p-qa' + (blank ? " is-on" : "") + '" data-cmd="' + (blank && state.back ? "back_to" : "blank") + '"' + dis(locked) + ">" +
            "<b>" + (blank ? "Unblank" : "Blank") + "</b><small>" + (blank ? "back to where we were" : "logo only · B") + "</small></button>" +
            '<button type="button" class="p-qa" data-cmd="announce"' + dis(locked) + "><b>Announce</b><small>a title and a line</small></button>" +
            '<button type="button" class="p-qa' + (state.screen.scene === "photos" && state.back ? " is-on" : "") + '" data-cmd="photo_loop"' + dis(locked) + "><b>Photo loop</b><small>photos, collage, thanks</small></button>" +
            '<button type="button" class="p-qa' + (state.frozen ? " is-on" : "") + '" data-cmd="' + (state.frozen ? "unfreeze" : "freeze") + '"' + dis(locked) + ">" +
            "<b>" + (state.frozen ? "Unfreeze" : "Freeze") + "</b><small>" + (state.frozen ? "Next is paused · F" : "hold the screen · F") + "</small></button>" +
            "</div>" +
            (state.back
                ? '<button type="button" class="ilri-btn ilri-btn-primary p-backto" data-cmd="back_to"' + dis(locked) + ">Back to where we were</button>"
                : "");
    }

    function clock(seconds) {
        const s = Math.max(Math.round(seconds), 0);
        const h = Math.floor(s / 3600);
        const m = Math.floor((s % 3600) / 60);
        const r = s % 60;
        return (h ? h + ":" + String(m).padStart(2, "0") : String(m)) + ":" + String(r).padStart(2, "0");
    }

    function renderContext() {
        const box = el("p_context");
        const c = state.context;
        if (!c) {
            box.hidden = true;
            box.innerHTML = "";
            return;
        }
        box.hidden = false;
        const locked = !driving();
        if (c.kind === "vote") {
            let body;
            if (c.phase === "open") {
                const left = c.closes_in === false ? null : c.closes_in - (Date.now() - polledAt) / 1000;
                body =
                    '<p class="p-caption">Voting closes in</p>' +
                    '<p class="p-timer" id="p_timer">' + esc(left === null ? "Open" : clock(left)) + "</p>" +
                    '<p class="p-hint">' + esc(c.name + " · " + plural(c.votes, "1 vote", "%s votes") + (c.closes ? " · closes " + c.closes : "")) + "</p>" +
                    '<div class="p-ctx-actions"><button type="button" class="ilri-btn" data-cmd="vote_extend"' + dis(locked) + ">+5 min</button>" +
                    '<button type="button" class="ilri-btn' + (armed && armed.action === "vote_close" ? " is-armed" : "") + '" data-cmd="vote_close"' + dis(locked) + ">" +
                    (armed && armed.action === "vote_close" ? "Tap again to close" : "Close now") + "</button></div>";
            } else {
                body =
                    '<p class="p-caption">Voting</p><p class="p-ctx-big">' + esc(c.phase === "draft" ? "Not open yet" : c.phase === "presented" ? "Presented" : "Closed") + "</p>" +
                    '<p class="p-hint">' + esc(c.name + " · " + plural(c.votes, "1 vote", "%s votes")) + "</p>";
            }
            box.innerHTML = body;
        } else if (c.kind === "raffle") {
            box.innerHTML =
                '<p class="p-caption">' + esc("Prize " + c.index + " of " + c.count) + "</p>" +
                '<p class="p-ctx-big">' + esc(c.prize || "Every prize has a winner") + "</p>" +
                (c.winner ? '<p class="p-hint">' + esc("Winner: " + c.winner) + "</p>" : "") +
                (c.can_redraw
                    ? '<div class="p-ctx-actions"><button type="button" class="ilri-btn' + (armed && armed.action === "raffle_redraw" ? " is-armed" : "") + '" data-cmd="raffle_redraw"' + dis(locked) + ">" +
                      (armed && armed.action === "raffle_redraw" ? "Tap again: marks absent, draws again" : "Redraw (absent)") + "</button></div>"
                    : "");
        } else if (c.kind === "service") {
            const h = c.honoree;
            box.innerHTML =
                '<p class="p-caption">Long service awards</p>' +
                (h
                    ? '<p class="p-ctx-big">' + esc(h.name) + "</p>" +
                      (h.absent ? '<p class="p-hint">' + esc(h.on_behalf ? "Receiving on their behalf: " + h.on_behalf : "Marked absent") + "</p>" : "") +
                      '<div class="p-ctx-actions"><button type="button" class="ilri-btn" data-absent="' + h.id + '"' + dis(locked) + ">" +
                      (h.absent ? "Mark present" : "Mark absent") + "</button></div>"
                    : '<p class="p-hint">Honourees appear here when they are on the big screen.</p>') +
                '<label class="p-switch p-ctx-switch"><input type="checkbox" name="svc_auto"' + (c.auto ? " checked" : "") + dis(locked) + "/>" +
                "<span>Spotlights move on by themselves</span></label>";
        } else if (c.kind === "loop") {
            box.innerHTML =
                '<p class="p-caption">Scene loop · ' + esc(c.interval) + " s each</p>" +
                '<p class="p-hint">' + esc(c.scenes.join(" → ")) + "</p>";
        }
    }

    function tickTimer() {
        const t = el("p_timer");
        const c = state && state.context;
        if (t && c && c.kind === "vote" && c.phase === "open" && c.closes_in !== false) {
            t.textContent = clock(c.closes_in - (Date.now() - polledAt) / 1000);
        }
    }

    function renderApprovals() {
        const a = state.approvals;
        const photos = a.items.filter((p) => p.kind === "photo").length;
        el("p_appr_line").innerHTML =
            '<span><b>' + esc(a.count) + "</b> " + esc(a.count === 1 ? "item waiting" : "items waiting") +
            (photos ? '<small>' + esc(plural(photos, "1 photo", "%s photos")) + "</small>" : "") + "</span><span class=\"p-link\">Review ›</span>";
        el("p_drawer_title").textContent = "Waiting for approval · " + a.count;
        el("p_drawer_body").innerHTML = a.items.length
            ? '<ul class="p-appr-list">' +
              a.items
                  .map(
                      (p) =>
                          '<li class="p-appr-row">' +
                          (p.thumb ? '<img class="p-appr-thumb" src="' + esc(p.thumb) + '" alt="" loading="lazy"/>' : '<span class="p-appr-kind">' + esc(p.kind_label) + "</span>") +
                          '<span class="p-appr-text"><span>' + esc(p.text || (p.kind === "photo" ? "(no caption)" : "")) + "</span>" +
                          "<small>" + esc((p.author || "") + (p.time ? " · " + p.time : "")) + "</small></span>" +
                          '<span class="p-appr-btns"><button type="button" class="ilri-btn ilri-btn-primary" data-approve="' + p.id + '">Approve</button>' +
                          '<button type="button" class="ilri-btn" data-hide="' + p.id + '">Hide</button></span></li>'
                  )
                  .join("") +
              "</ul>"
            : '<p class="p-empty">Nothing waiting. Photos, notes and cultures from attendees appear here.</p>';
    }

    function renderPeople() {
        el("p_people").innerHTML =
            '<p class="p-caption">In the presenter</p><ul class="p-people-list">' +
            state.people
                .map(
                    (p) =>
                        '<li><span class="p-avatar' + (p.role === "driving" ? " is-driving" : "") + '">' + esc(p.initials) + "</span>" +
                        '<span class="p-person"><b>' + esc(p.name + (p.me ? " (you)" : "")) + "</b><small>" + esc(p.device) + "</small></span>" +
                        '<span class="p-badge is-' + p.role + (p.stale ? " is-stale" : "") + '">' + (p.stale ? "No signal" : p.role === "driving" ? "Driving" : "Following") + "</span></li>"
                )
                .join("") +
            "</ul>";
    }

    // ------------------------------------------------------------ more controls (scenes, rotation, polls)
    function renderMore() {
        const locked = !driving();
        el("p_tiles").innerHTML =
            '<p class="p-caption">Scenes · tap to show now</p><div class="p-tile-grid">' +
            state.tiles
                .map(
                    (t) =>
                        '<button type="button" class="p-tile' + (t.current ? " is-current" : "") + (t.included ? "" : " is-out") + '" data-scene="' + t.key + '"' + dis(locked) + ">" +
                        '<span class="p-thumb"><span>' + esc(THUMBS[t.key] || "") + "</span></span>" +
                        '<span class="p-tile-name">' + esc(t.name) + "</span></button>"
                )
                .join("") +
            "</div>";
        const r = state.rotation;
        const signature = JSON.stringify([r, locked, state.calm]);
        if (signature !== rotationShown) {
            rotationShown = signature;
            const names = Object.fromEntries(state.tiles.map((t) => [t.key, t.name]));
            const order = r.scenes.concat(state.tiles.map((t) => t.key).filter((k) => !r.scenes.includes(k)));
            el("p_rotation").innerHTML =
                '<div class="p-rotation-head"><p class="p-caption">Auto-rotate</p>' +
                '<label class="p-switch"><input type="checkbox" name="auto"' + (r.auto ? " checked" : "") + dis(locked) + "/><span>" + (r.auto ? "On" : "Off") + "</span></label>" +
                '<select class="ilri-input p-interval" name="interval"' + dis(locked) + ">" +
                ["10", "20", "30", "60"].map((s) => '<option value="' + s + '"' + (r.interval === s ? " selected" : "") + ">" + s + " s</option>").join("") +
                "</select></div>" +
                '<label class="p-switch p-calm"><input type="checkbox" name="calm"' + (state.calm ? " checked" : "") + dis(locked) + "/><span>Calm mode · simple fades</span></label>" +
                '<ol class="p-rot-list">' +
                order
                    .map(
                        (k) =>
                            '<li class="p-rot-row" data-key="' + k + '"><label><input type="checkbox" data-include="' + k + '"' + (r.scenes.includes(k) ? " checked" : "") + dis(locked) + "/> " +
                            esc(names[k] || k) + "</label>" +
                            '<span class="p-rot-move"><button type="button" class="p-mini" data-move="-1" aria-label="Move up"' + dis(locked) + ">▲</button>" +
                            '<button type="button" class="p-mini" data-move="1" aria-label="Move down"' + dis(locked) + ">▼</button></span></li>"
                    )
                    .join("") +
                "</ol>";
        }
        const polls = state.queue.filter((q) => q.kind === "poll");
        el("p_queue").innerHTML = polls.length
            ? '<p class="p-caption">Polls</p><ul class="p-queue-list">' +
              polls
                  .map(
                      (q) =>
                          '<li class="p-queue-row"><span class="p-queue-name">' + esc(q.name) + "<small>" + esc(q.detail) + "</small></span>" +
                          (q.action2 ? '<button type="button" class="ilri-btn" data-poll="' + q.id + '" data-poll-action="' + q.action2 + '"' + dis(locked) + ">" + esc(q.label2) + "</button>" : "") +
                          '<button type="button" class="ilri-btn" data-poll="' + q.id + '" data-poll-action="' + q.action + '"' + dis(locked) + ">" + esc(q.label) + "</button></li>"
                  )
                  .join("") +
              "</ul>"
            : "";
    }

    function render() {
        if (!state) {
            return;
        }
        if (armed && armed.until < Date.now()) {
            armed = null;
        }
        app.classList.toggle("is-following", !driving());
        app.classList.toggle("is-busy", pending);
        app.classList.toggle("is-sheet-open", sheetOpen);
        renderTop();
        renderBanners();
        renderRundown();
        renderNow();
        renderNext();
        renderSecondary();
        renderNotes();
        renderQuick();
        renderContext();
        renderApprovals();
        renderPeople();
        renderMore();
        const box = el("p_error");
        box.hidden = !error;
        box.textContent = error;
        el("p_scrim").hidden = !(sheetOpen || !el("p_drawer").hidden);
    }

    // ------------------------------------------------------------ server
    async function refresh() {
        const params = focusItem && !state ? { kind: focusItem.kind, id: focusItem.id } : {};
        const result = await rpc("/state", params);
        if (!result || result.error) {
            throw new Error("This event no longer exists.");
        }
        accept(result);
    }

    function showLive() {
        // scroll the list only, never the page
        const list = el("p_rundown");
        const row = list.querySelector(".is-live");
        if (row) {
            const offset = row.getBoundingClientRect().top - list.getBoundingClientRect().top;
            list.scrollTop += offset - (list.clientHeight - row.offsetHeight) / 2;
        }
    }

    function accept(result) {
        const first = !state;
        state = result;
        if (first) {
            setTimeout(showLive, 0);
        }
        polledAt = Date.now();
        if (previewId === null && focusItem) {
            // opened from a vote, raffle or the long service list: preview its segment
            const match = state.rundown.find(
                (r) =>
                    (focusItem.kind === "vote" && r.category_id === focusItem.id) ||
                    (focusItem.kind === "raffle" && r.raffle_id === focusItem.id) ||
                    (focusItem.kind === "service" && r.type === "long_service")
            );
            previewId = match ? match.id : -1;
        }
    }

    async function act(action, params) {
        if (pending) {
            return false;
        }
        pending = true;
        error = "";
        disarm();
        render();
        let ok = true;
        try {
            const result = await rpc("/action", Object.assign({ action }, params || {}));
            if (result && !result.error) {
                accept(result);
            }
        } catch (e) {
            error = e.message;
            ok = false;
        } finally {
            pending = false;
            render();
        }
        return ok;
    }

    // ------------------------------------------------------------ two-tap confirmation
    function arm(action) {
        armed = { action, until: Date.now() + CONFIRM_MS };
        clearTimeout(armedTimer);
        const tick = () => {
            if (!armed) {
                return;
            }
            if (armed.until <= Date.now()) {
                armed = null;
            }
            render();
            if (armed) {
                armedTimer = setTimeout(tick, 250);
            }
        };
        tick();
    }
    function disarm() {
        armed = null;
        clearTimeout(armedTimer);
    }
    // a command with a side effect: the first tap arms it, the second (within 3 s) runs it
    function confirmed(action) {
        if (armed && armed.action === action && armed.until > Date.now()) {
            return true;
        }
        arm(action);
        return false;
    }

    function next() {
        const n = state && state.next;
        if (!driving() || !n || n.disabled || pending) {
            return;
        }
        if (n.confirm) {
            if (confirmed("next")) {
                act("step_next", { confirm: true });
            }
            return;
        }
        act("step_next");
    }

    // ------------------------------------------------------------ dialogs
    function openDialog(html, onSubmit) {
        const box = el("p_dialog");
        box.innerHTML = '<form class="p-dialog-card" autocomplete="off">' + html + "</form>";
        box.hidden = false;
        const form = box.querySelector("form");
        form.addEventListener("submit", async (ev) => {
            ev.preventDefault();
            if (await onSubmit(form)) {
                closeDialog();
            }
        });
        form.addEventListener("click", (ev) => {
            if (ev.target.closest("[data-dialog=close]")) {
                closeDialog();
            }
        });
        const first = form.querySelector("input, select, textarea, button[type=submit]");
        if (first) {
            first.focus();
        }
    }
    function closeDialog() {
        el("p_dialog").hidden = true;
        el("p_dialog").innerHTML = "";
    }
    const dialogOpen = () => !el("p_dialog").hidden;

    function announceDialog() {
        openDialog(
            '<p class="p-caption">Announcement</p><h2 class="p-dialog-title">Show an announcement</h2>' +
                '<label class="p-field">Title<input class="ilri-input" name="title" maxlength="80" required placeholder="Dinner is served"/></label>' +
                '<label class="p-field">One line (optional)<input class="ilri-input" name="line" maxlength="160" placeholder="Buffet opens at the Kibaki Grounds tent"/></label>' +
                '<p class="p-hint">It replaces the big screen until you press “Back to where we were”.</p>' +
                '<div class="p-dialog-actions"><button type="button" class="ilri-btn" data-dialog="close">Cancel</button>' +
                '<button type="submit" class="ilri-btn ilri-btn-primary">Show announcement</button></div>',
            (form) => act("announce", { value: { title: form.title.value, line: form.line.value } })
        );
    }

    function emergencyDialog() {
        const driver = state.control.driver;
        openDialog(
            '<p class="p-caption">Take over now</p><h2 class="p-dialog-title">Take over from ' + esc(driver ? driver.name : "the presenter") + "?</h2>" +
                "<p>" + esc((driver ? driver.name : "The presenter") + " stops presenting at once and becomes a follower. Use this in an emergency; it is logged.") + "</p>" +
                '<div class="p-dialog-actions"><button type="button" class="ilri-btn" data-dialog="close">Cancel</button>' +
                '<button type="submit" class="ilri-btn ilri-btn-primary">Take over now</button></div>',
            () => act("emergency", { value: { confirm: true } })
        );
    }

    function segmentDialog(id, preset) {
        const o = state.options;
        const r = id === "new" ? null : state.rundown.find((x) => x.id === Number(id));
        const v = r || { title: "", type: "title_card", line: "", notes: "", scenes: ["idle", "programme", "photos"], interval: "20", planned_time: 0, ...(preset || {}) };
        const suggestions = !r && !preset ? o.suggestions || [] : [];
        const time = v.planned_time ? String(Math.floor(v.planned_time)).padStart(2, "0") + ":" + String(Math.round((v.planned_time % 1) * 60)).padStart(2, "0") : "";
        const opt = (list, current, key, label) =>
            list.map((x) => '<option value="' + esc(x[key]) + '"' + (String(x[key]) === String(current) ? " selected" : "") + ">" + esc(x[label]) + "</option>").join("");
        openDialog(
            '<p class="p-caption">Rundown</p><h2 class="p-dialog-title">' + (r ? "Edit segment" : "Add segment") + "</h2>" +
                suggestions.map((s, i) => '<p class="p-suggest">Suggested: <b>' + esc(s.title) + "</b> · " + esc(String(Math.floor(s.planned_time)).padStart(2, "0") + ":" + String(Math.round((s.planned_time % 1) * 60)).padStart(2, "0")) +
                    ' <button type="button" class="ilri-link" data-suggest="' + i + '">Use</button></p>').join("") +
                '<div class="p-field-row"><label class="p-field">Time<input class="ilri-input" name="time" type="time" value="' + esc(time) + '"/></label>' +
                '<label class="p-field">Type<select class="ilri-input" name="type">' + opt(o.types, v.type, "key", "name") + "</select></label></div>" +
                '<label class="p-field">Title<input class="ilri-input" name="title" maxlength="80" required value="' + esc(v.title) + '"/></label>' +
                '<label class="p-field" data-for="title_card announcement custom">Line on screen<input class="ilri-input" name="line" maxlength="160" value="' + esc(v.line) + '"/></label>' +
                '<label class="p-field" data-for="vote_category">Vote category<select class="ilri-input" name="category_id">' + opt(o.categories, v.category_id, "id", "name") + "</select></label>" +
                '<label class="p-field" data-for="raffle">Raffle<select class="ilri-input" name="raffle_id">' + opt(o.raffles, v.raffle_id, "id", "name") + "</select></label>" +
                '<fieldset class="p-field" data-for="scene_loop"><legend>Scenes</legend><div class="p-scene-pick">' +
                o.scenes.map((s) => '<label><input type="checkbox" name="scenes" value="' + s.key + '"' + (v.scenes.includes(s.key) ? " checked" : "") + "/> " + esc(s.name) + "</label>").join("") +
                '</div><label class="p-field">Seconds per scene<select class="ilri-input" name="interval">' + o.intervals.map((s) => '<option value="' + s + '"' + (s === v.interval ? " selected" : "") + ">" + s + " s</option>").join("") + "</select></label></fieldset>" +
                '<label class="p-field">Presenter<select class="ilri-input" name="presenter_user_id"><option value="">Anyone</option>' + opt(o.presenters, v.owner ? v.owner.id : "", "id", "name") + "</select></label>" +
                '<label class="p-field">Notes for the MC<textarea class="ilri-input" name="notes" rows="3">' + esc(v.notes) + "</textarea></label>" +
                '<div class="p-dialog-actions">' +
                (r && !r.live ? '<button type="button" class="ilri-btn p-delete" data-delete="' + r.id + '">Delete</button>' : "") +
                '<button type="button" class="ilri-btn" data-dialog="close">Cancel</button>' +
                '<button type="submit" class="ilri-btn ilri-btn-primary">' + (r ? "Save" : "Add segment") + "</button></div>",
            (form) => {
                const [h, m] = (form.time.value || "").split(":").map(Number);
                const value = {
                    title: form.title.value, type: form.type.value, line: form.line.value, mc_notes: form.notes.value,
                    planned_time: form.time.value ? h + m / 60 : 0, presenter_user_id: form.presenter_user_id.value || false,
                    category_id: form.category_id.value || false, raffle_id: form.raffle_id.value || false,
                    scenes: [...form.querySelectorAll("input[name=scenes]:checked")].map((x) => x.value), interval: form.interval.value,
                };
                return act("segment_save", r ? { id: r.id, value } : { value });
            }
        );
        const form = el("p_dialog").querySelector("form");
        const sync = () => form.querySelectorAll("[data-for]").forEach((x) => (x.hidden = !x.dataset.for.split(" ").includes(form.type.value)));
        form.type.addEventListener("change", sync);
        sync();
        form.querySelectorAll("[data-suggest]").forEach((b) =>
            b.addEventListener("click", () => segmentDialog("new", suggestions[Number(b.dataset.suggest)]))
        );
        const del = form.querySelector("[data-delete]");
        if (del) {
            del.addEventListener("click", async () => {
                if (del.dataset.armed) {
                    if (await act("segment_delete", { id: r.id })) {
                        closeDialog();
                    }
                } else {
                    del.dataset.armed = "1";
                    del.textContent = "Tap again to delete";
                }
            });
        }
    }

    function absentDialog(id) {
        const h = state.context && state.context.honoree;
        if (h && h.absent) {
            act("service_absent", { value: { id, absent: false } });
            return;
        }
        openDialog(
            '<p class="p-caption">Long service awards</p><h2 class="p-dialog-title">' + esc((h ? h.name : "This honouree") + " is absent") + "</h2>" +
                '<label class="p-field">Receiving on their behalf (optional)<input class="ilri-input" name="on_behalf" maxlength="80"/></label>' +
                '<div class="p-dialog-actions"><button type="button" class="ilri-btn" data-dialog="close">Cancel</button>' +
                '<button type="submit" class="ilri-btn ilri-btn-primary">Mark absent</button></div>',
            (form) => act("service_absent", { value: { id, absent: true, on_behalf: form.on_behalf.value } })
        );
    }

    // ------------------------------------------------------------ events
    const COMMANDS = ["step_back", "step_restart", "segment_skip", "undo", "blank", "back_to", "photo_loop", "freeze", "unfreeze", "vote_extend",
        "ask", "takeover", "notice_ok", "handover_accept", "handover_decline", "allow", "deny"];

    app.addEventListener("click", (ev) => {
        const button = ev.target.closest("button");
        if (!button || button.disabled || !state) {
            if (menuOpen && !ev.target.closest(".p-menu")) {
                menuOpen = false;
                render();
            }
            return;
        }
        const d = button.dataset;
        if (d.menu) {
            menuOpen = !menuOpen;
            render();
            return;
        }
        if (menuOpen && !d.offer) {
            menuOpen = false;
        }
        if (d.offer) {
            menuOpen = false;
            act("handover_offer", { value: { to: d.offer } });
        } else if (d.sheet) {
            sheetOpen = d.sheet === "open";
            render();
            if (sheetOpen) {
                showLive();
            }
        } else if (d.drawer) {
            el("p_drawer").hidden = d.drawer !== "open";
            render();
        } else if (d.preview) {
            const id = Number(d.preview);
            previewId = previewId === id ? -1 : id;
            disarm();
            render();
        } else if (d.go) {
            if (confirmed("go:" + d.go)) {
                act("segment_go", { id: Number(d.go) }).then((ok) => {
                    if (ok) {
                        sheetOpen = false;
                        render();
                    }
                });
            }
        } else if (d.edit) {
            segmentDialog(d.edit);
        } else if (d.approve || d.hide) {
            act(d.approve ? "approve" : "hide", { kind: "post", id: Number(d.approve || d.hide) });
        } else if (d.scene) {
            act("show", { value: { scene: d.scene } });
        } else if (d.poll) {
            act(d.pollAction, { kind: "poll", id: Number(d.poll) });
        } else if (d.absent) {
            absentDialog(Number(d.absent));
        } else if (d.jump) {
            act("step_jump", { value: { index: Number(d.jump) } });
        } else if (d.move) {
            const row = button.closest(".p-rot-row");
            const sibling = d.move === "-1" ? row.previousElementSibling : row.nextElementSibling;
            if (sibling) {
                d.move === "-1" ? sibling.before(row) : sibling.after(row);
                saveRotation();
            }
        } else if (d.cmd) {
            command(d.cmd);
        }
    });

    function command(cmd) {
        if (cmd === "next") {
            next();
        } else if (cmd === "announce") {
            announceDialog();
        } else if (cmd === "emergency") {
            emergencyDialog();
        } else if (cmd === "owner") {
            act("handover_owner", { value: { segment: state.owner_handover.segment } });
        } else if (cmd === "vote_close" || cmd === "raffle_redraw") {
            if (confirmed(cmd)) {
                act(cmd, { confirm: true });
            }
        } else if (COMMANDS.includes(cmd)) {
            act(cmd);
        }
    }

    el("p_scrim").addEventListener("click", () => {
        sheetOpen = false;
        el("p_drawer").hidden = true;
        render();
    });
    el("p_drawer").addEventListener("click", (ev) => {
        const button = ev.target.closest("button");
        if (button && (button.dataset.approve || button.dataset.hide)) {
            act(button.dataset.approve ? "approve" : "hide", { kind: "post", id: Number(button.dataset.approve || button.dataset.hide) });
        } else if (button && button.dataset.drawer === "close") {
            el("p_drawer").hidden = true;
            render();
        }
    });

    // MC notes: saved when the box loses focus
    app.addEventListener("input", (ev) => {
        if (ev.target.dataset.notes) {
            notesDirty = true;
        }
    });
    app.addEventListener(
        "blur",
        (ev) => {
            if (ev.target.dataset && ev.target.dataset.notes && notesDirty) {
                const id = Number(ev.target.dataset.notes);
                const notes = ev.target.value;
                notesDirty = false;
                el("p_notes").dataset.sig = "";
                act("segment_notes", { id, value: { notes } });
            }
        },
        true
    );

    function rotationValue() {
        const box = el("p_rotation");
        const rows = [...box.querySelectorAll(".p-rot-row")];
        return {
            auto: box.querySelector("input[name=auto]").checked,
            interval: box.querySelector("select[name=interval]").value,
            scenes: rows.filter((row) => row.querySelector("input[data-include]").checked).map((row) => row.dataset.key),
        };
    }
    function saveRotation() {
        rotationShown = "";
        act("rotation", { value: rotationValue() });
    }
    el("p_context").addEventListener("change", (ev) => {
        if (ev.target.name === "svc_auto") {
            act("service_auto", { value: { on: ev.target.checked } });
        }
    });
    el("p_rotation").addEventListener("change", (ev) => {
        if (ev.target.name === "calm") {
            act("calm", { value: { on: ev.target.checked } });
        } else if (ev.target.matches("input, select")) {
            saveRotation();
        }
    });

    // drag to reorder the rundown (laptops)
    const list = el("p_rundown");
    list.addEventListener("dragstart", (ev) => {
        dragging = ev.target.closest(".p-seg");
        if (dragging) {
            dragging.classList.add("is-dragging");
            ev.dataTransfer.effectAllowed = "move";
        }
    });
    list.addEventListener("dragover", (ev) => {
        const over = ev.target.closest(".p-seg");
        if (!dragging || !over || over === dragging) {
            return;
        }
        ev.preventDefault();
        const box = over.getBoundingClientRect();
        ev.clientY < box.top + box.height / 2 ? over.before(dragging) : over.after(dragging);
    });
    list.addEventListener("dragend", () => {
        if (dragging) {
            dragging.classList.remove("is-dragging");
            dragging = null;
            act("segment_order", { value: { ids: [...list.querySelectorAll(".p-seg")].map((x) => Number(x.dataset.seg)) } });
        }
    });

    // keyboard and clickers
    document.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape") {
            if (dialogOpen()) {
                closeDialog();
            } else {
                sheetOpen = false;
                menuOpen = false;
                el("p_drawer").hidden = true;
                render();
            }
            return;
        }
        const target = ev.target && ev.target.closest ? ev.target : null;
        if (dialogOpen() || ev.ctrlKey || ev.metaKey || ev.altKey || (target && target.closest("input, textarea, select, [contenteditable]"))) {
            return;
        }
        const key = ev.key;
        if (["ArrowRight", "PageDown", " "].includes(key)) {
            ev.preventDefault();
            next();
        } else if (["ArrowLeft", "PageUp"].includes(key)) {
            ev.preventDefault();
            if (driving() && !state.frozen) {
                act("step_back");
            }
        } else if (key === "b" || key === "B") {
            if (driving()) {
                act(state.screen.kind === "blank" && state.back ? "back_to" : "blank");
            }
        } else if (key === "f" || key === "F") {
            if (driving()) {
                act(state.frozen ? "unfreeze" : "freeze");
            }
        }
    });

    async function poll() {
        if (!pending && !dragging) {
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
    setInterval(tickTimer, 1000);
    poll();

    // for tests and for the curious
    window.ilriPresenter = {
        get state() {
            return state;
        },
        get armed() {
            return armed;
        },
        session,
        act,
        next,
        refresh: () => refresh().then(render),
    };
}
if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ilriPresenter);
} else {
    ilriPresenter();
}
