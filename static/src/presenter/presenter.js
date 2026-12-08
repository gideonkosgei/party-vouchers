/** @odoo-module ignore **/
// Presenter (/event/<slug>/present): event managers step through what the big screen reveals, from a
// phone or a laptop. The server stores the screen state (item + step); this page polls it every 1.5 s
// (which also keeps control of the presenter) and the big screen follows within 1-2 s.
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

    let selected = config.kind ? { kind: config.kind, id: config.id } : null; // the item the steps are for
    let state = null;
    let pending = false;
    let error = "";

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

    // ------------------------------------------------------------ static skeleton (the preview stays put)
    app.innerHTML = `
        <header class="p-head">
            <div class="p-head-title">
                <a class="p-back" href="${esc(config.back_url)}" aria-label="Back to Raffles and voting">‹</a>
                <div><p class="p-caption">${esc(config.name)}</p><h1 class="p-title">Present</h1></div>
            </div>
            <div class="p-head-status" id="p_status"></div>
        </header>
        <div class="p-control" id="p_control" hidden></div>
        <p class="p-error" id="p_error" role="alert" hidden></p>
        <main class="p-main">
            <section class="p-preview-col">
                <div class="p-preview" id="p_preview">
                    <iframe title="What the big screen shows" src="${esc(config.preview_url)}" tabindex="-1"></iframe>
                </div>
                <p class="p-caption p-preview-label" id="p_label"></p>
            </section>
            <section class="p-steps-col">
                <div class="p-item" id="p_item"></div>
                <div class="p-queue" id="p_queue"></div>
            </section>
        </main>`;
    const el = (id) => document.getElementById(id);

    // the 1920×1080 preview scaled to its column
    const previewBox = el("p_preview");
    const frame = previewBox.querySelector("iframe");
    function fitPreview() {
        const scale = previewBox.clientWidth / 1920;
        frame.style.transform = `scale(${scale})`;
        previewBox.style.height = `${1080 * scale}px`;
    }
    new ResizeObserver(fitPreview).observe(previewBox);
    fitPreview();

    // ------------------------------------------------------------ rendering
    function renderStatus() {
        const n = state.displays;
        el("p_status").innerHTML = `
            <span class="p-conn${n ? " is-on" : ""}"><span class="p-dot"></span>${
                n ? "Big screen connected · " + (n === 1 ? "1 display" : n + " displays") : "No big screen connected"
            }</span>
            ${state.screen.live ? '<span class="p-live">● Live on screen</span>' : ""}`;
        el("p_label").textContent = `On screen: ${state.screen.label}`;
    }

    function renderControl() {
        const box = el("p_control");
        if (state.control.mine) {
            box.hidden = true;
            box.innerHTML = "";
            return;
        }
        box.hidden = false;
        box.innerHTML = `
            <p><b>${esc(state.control.holder)}</b> is presenting. Taking control from ${esc(state.control.holder)}?</p>
            <button type="button" class="ilri-btn ilri-btn-primary" data-act="take">Take control</button>`;
    }

    function renderItem() {
        const box = el("p_item");
        const item = state.item;
        const locked = !state.control.mine;
        if (!item) {
            box.innerHTML = `
                <p class="p-caption">Now presenting</p>
                <p class="p-item-empty">Pick a raffle or a category below.</p>
                <div class="p-actions"><button type="button" class="ilri-btn" data-act="blank" ${locked ? "disabled" : ""}>Blank screen</button></div>`;
            return;
        }
        const steps = item.steps
            .map(
                (s) => `<li class="p-step is-${s.status}">
                    <span class="p-step-mark" aria-hidden="true">${s.status === "done" ? "✓" : ""}</span>
                    <span class="p-step-label">${esc(s.label)}</span>
                    ${s.status === "current" ? '<span class="p-step-on">on screen</span>' : ""}</li>`
            )
            .join("");
        const kindLabel = item.kind === "raffle" ? "Raffle" : "Voting";
        const next = item.next;
        box.innerHTML = `
            <p class="p-caption">${kindLabel}${item.kind === "raffle" && item.prize ? ` · ${esc(item.prize)}` : ""}</p>
            <h2 class="p-item-name">${esc(item.name)}</h2>
            ${item.notice ? `<p class="p-notice">${esc(item.notice)}</p>` : ""}
            ${item.kind === "vote" && item.phase === "open"
                ? `<p class="p-notice">Voting is open. <button type="button" class="ilri-link" data-act="live" ${locked ? "disabled" : ""}>Show live results</button></p>`
                : ""}
            <ol class="p-steps">${steps}</ol>
            <div class="p-actions">
                <button type="button" class="ilri-btn" data-act="back" ${locked || !item.can_back ? "disabled" : ""}>◀ Back</button>
                ${!item.on_screen && !item.notice
                    ? `<button type="button" class="ilri-btn ilri-btn-primary p-next" data-act="present" ${locked ? "disabled" : ""}>Show on screen ▶</button>`
                    : `<button type="button" class="ilri-btn ilri-btn-primary p-next" data-act="next" ${locked || !next ? "disabled" : ""}>Next ▶ ${esc(next ? next.label : "Done")}</button>`}
            </div>
            <div class="p-actions p-actions-2">
                ${item.can_redraw ? `<button type="button" class="ilri-btn" data-act="redraw" ${locked ? "disabled" : ""}>Redraw (absent)</button>` : ""}
                <button type="button" class="ilri-btn" data-act="blank" ${locked ? "disabled" : ""}>Blank screen</button>
            </div>`;
    }

    function renderQueue() {
        const locked = !state.control.mine;
        el("p_queue").innerHTML = `
            <p class="p-caption">Up next</p>
            <ul class="p-queue-list">${state.queue
                .map(
                    (q, i) => `<li class="p-queue-row${
                        selected && q.kind === selected.kind && q.id === selected.id ? " is-selected" : ""
                    }">
                        <button type="button" class="p-queue-pick" data-pick="${i}">
                            <span class="p-queue-name">${esc(q.name)}</span>
                            <span class="p-queue-detail">${esc(q.detail)}</span>
                        </button>
                        <button type="button" class="ilri-btn" data-queue="${i}" ${locked ? "disabled" : ""}>${esc(q.label)}</button>
                    </li>`
                )
                .join("")}</ul>`;
    }

    function render() {
        if (!state) {
            return;
        }
        renderStatus();
        renderControl();
        renderItem();
        renderQueue();
        const box = el("p_error");
        box.hidden = !error;
        box.textContent = error;
        app.classList.toggle("is-busy", pending);
    }

    // ------------------------------------------------------------ server
    async function refresh() {
        const result = await rpc("/state", selected ? { kind: selected.kind, id: selected.id } : {});
        if (!result || result.error) {
            throw new Error("This event no longer exists.");
        }
        state = result;
        if (!selected && state.item) {
            selected = { kind: state.item.kind, id: state.item.id };
        }
    }

    async function act(action, kind, id) {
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

    app.addEventListener("click", (ev) => {
        const button = ev.target.closest("button");
        if (!button || button.disabled || !state) {
            return;
        }
        if (button.dataset.act) {
            const action = button.dataset.act;
            if (action === "take" || action === "blank") {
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
        const index = button.dataset.queue !== undefined ? button.dataset.queue : button.dataset.pick;
        const q = state.queue[Number(index)];
        if (!q) {
            return;
        }
        selected = q.kind === "idle" ? null : { kind: q.kind, id: q.id };
        if (button.dataset.queue !== undefined) {
            act(q.action, q.kind === "idle" ? null : q.kind, q.id);
        } else {
            pending = true;
            refresh()
                .catch((e) => (error = e.message))
                .finally(() => {
                    pending = false;
                    render();
                });
        }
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
