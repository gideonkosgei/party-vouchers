/** @odoo-module ignore **/
// Big screen (/event/<slug>/screen): shows what the managers chose in Raffles & voting (idle, a raffle
// draw or a category's results). Polls the server every 2 s. The raffle winner is already stored on the
// server when the name shuffle starts: the shuffle is decoration only.
function ilriScreen() {
    "use strict";
    const POLL_MS = 2000;
    const SHUFFLE_MS = 2600;
    const stage = document.getElementById("c_screen");
    if (!stage) {
        return;
    }
    const body = document.getElementById("c_body");
    const motto = document.getElementById("c_motto");
    const url = stage.dataset.stateUrl;
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const esc = (text) =>
        String(text == null ? "" : text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

    // ------------------------------------------------------------ 16:9 stage and cursor
    function fit() {
        const scale = Math.min(window.innerWidth / 1920, window.innerHeight / 1080);
        const x = (window.innerWidth - 1920 * scale) / 2;
        const y = (window.innerHeight - 1080 * scale) / 2;
        stage.style.transform = `translate(${x}px, ${y}px) scale(${scale})`;
    }
    window.addEventListener("resize", fit);
    fit();
    let cursorTimer;
    function wake() {
        document.body.classList.remove("c-cursor-hidden");
        clearTimeout(cursorTimer);
        cursorTimer = setTimeout(() => document.body.classList.add("c-cursor-hidden"), 3000);
    }
    window.addEventListener("mousemove", wake);
    wake();

    // ------------------------------------------------------------ rendering
    let shown = ""; // what the body shows: "idle", "raffle:<id>:<draw id>", "vote:<id>"
    let busy = false; // a raffle reveal is playing
    const confettiDone = new Set();

    function setMotto(data) {
        if (data.live) {
            motto.classList.add("is-live");
            motto.innerHTML = '<span class="c-screen-live-dot"></span>Live results';
        } else {
            motto.classList.remove("is-live");
            motto.textContent = data.motto;
        }
    }

    function renderIdle(idle) {
        const lines = idle.theme_lines || [];
        const details = [["Date", idle.date], ["Time", idle.time], ["Venue", idle.venue]].filter((d) => d[1]);
        body.innerHTML = `
            <section class="c-idle c-fade">
                <p class="c-eyebrow">${esc(idle.year)} ILRI Kenya End-of-Year Staff Celebration</p>
                <h1 class="c-idle-title"><span>${esc(lines[0] || "")}</span>${lines.length > 1 ? `<em>${esc(lines.slice(1).join(" "))}</em>` : ""}</h1>
                ${details.length ? `<div class="c-divider"></div><dl class="c-idle-details">${details
                    .map((d) => `<div class="c-idle-detail"><dt>${d[0]}</dt><dd>${esc(d[1])}</dd></div>`)
                    .join("")}</dl>` : ""}
            </section>`;
    }

    function raffleSkeleton(r) {
        body.innerHTML = `
            <section class="c-raffle">
                <p class="c-eyebrow c-fade">${esc(r.name)} · Prize ${r.prize_index} of ${r.prize_count}</p>
                <p class="c-raffle-intro c-fade">And the winner is…</p>
                <p class="c-raffle-name" aria-live="assertive"></p>
                <div class="c-raffle-after" style="visibility: hidden">
                    <p class="c-eyebrow c-raffle-ticket"></p>
                    <div class="c-divider"></div>
                    <p class="c-raffle-hint">Please come to the stage to collect your prize</p>
                </div>
            </section>`;
        return {
            intro: body.querySelector(".c-raffle-intro"),
            name: body.querySelector(".c-raffle-name"),
            after: body.querySelector(".c-raffle-after"),
        };
    }

    function reveal(parts, draw) {
        parts.name.className = "c-raffle-name is-winner";
        parts.name.textContent = draw.name;
        parts.after.querySelector(".c-raffle-ticket").textContent = `Ticket No. ${draw.ticket}`;
        parts.after.style.visibility = "visible";
        parts.after.classList.add("c-fade");
    }

    async function playDraw(r) {
        busy = true;
        try {
            const parts = raffleSkeleton(r);
            if (r.draw.redraw) {
                parts.intro.textContent = "Redrawing…";
                await sleep(1600);
                parts.intro.textContent = "And the winner is…";
            }
            const names = r.names.length ? r.names : [r.draw.name];
            parts.name.className = "c-raffle-name is-shuffling";
            const start = Date.now();
            let i = Math.floor(Math.random() * names.length);
            while (Date.now() - start < SHUFFLE_MS) {
                parts.name.textContent = names[i++ % names.length];
                const t = (Date.now() - start) / SHUFFLE_MS;
                await sleep(60 + 220 * t * t); // slows down towards the end
            }
            reveal(parts, r.draw);
        } finally {
            busy = false;
        }
    }

    function renderRaffle(r, animate) {
        const key = `raffle:${r.id}:${r.draw ? r.draw.id : "none"}`;
        if (key === shown) {
            return;
        }
        const sameRaffle = shown.startsWith(`raffle:${r.id}:`);
        shown = key;
        if (r.draw && animate && sameRaffle) {
            playDraw(r);
        } else if (r.draw) {
            reveal(raffleSkeleton(r), r.draw);
        } else {
            const parts = raffleSkeleton(r);
            parts.name.className = "c-raffle-wait";
            parts.name.textContent = r.prize ? `${r.prize}` : "";
        }
    }

    function confetti() {
        const layer = document.createElement("div");
        layer.className = "c-confetti";
        const colours = ["#79211C", "#D9C29A", "#E9D9B8", "#79211C", "#C9A877"];
        for (let i = 0; i < 90; i++) {
            const piece = document.createElement("i");
            piece.style.left = `${35 + Math.random() * 30}%`;
            piece.style.background = colours[i % colours.length];
            piece.style.setProperty("--dx", `${(Math.random() - 0.5) * 1400}px`);
            piece.style.setProperty("--rot", `${Math.random() * 900 - 450}deg`);
            piece.style.animationDelay = `${Math.random() * 0.4}s`;
            layer.appendChild(piece);
        }
        stage.appendChild(layer);
        setTimeout(() => layer.remove(), 4200);
    }

    function voteRows(v) {
        const max = Math.max(1, ...v.rows.map((row) => row.votes));
        return v.rows
            .map((row) => {
                const leader = row.rank === 1 && row.votes > 0;
                return `<li class="c-votes-row${leader ? " is-leader" : ""}" data-id="${row.id}">
                    <span class="c-votes-rank">${row.rank}</span>
                    <span class="c-votes-who"><span class="c-votes-name">${esc(row.name)}${
                        leader && v.published ? '<span class="c-votes-winner">Winner</span>' : ""
                    }</span><span class="c-votes-ticket">No. ${esc(row.ticket)}</span></span>
                    <span class="c-votes-track"><span class="c-votes-fill" data-width="${(100 * row.votes) / max}" style="width: 0"></span>
                        <span class="c-votes-label"><b>${row.pct}%</b> · ${row.votes}</span></span>
                </li>`;
            })
            .join("");
    }

    function voteFoot(v) {
        const left =
            v.phase === "open"
                ? `Vote with your ticket QR${v.closes ? ` · closes ${esc(v.closes)}` : ""}`
                : v.published ? "Final results" : "Voting closed";
        return `<span>${left}</span><span>Updated ${esc(v.updated)}</span>`;
    }

    function renderVote(v) {
        const key = `vote:${v.id}:${v.show ? 1 : 0}:${v.published ? 1 : 0}:${v.rows.map((r) => r.id).join(",")}`;
        const count = `<b>${v.total}</b> ${v.total === 1 ? "vote" : "votes"}${v.phase === "open" ? " so far" : ""}`;
        if (key === shown) {
            // same rows in the same order: move the bars and update the figures
            body.querySelector(".c-votes-count").innerHTML = count;
            body.querySelector(".c-votes-foot").innerHTML = voteFoot(v);
            const max = Math.max(1, ...v.rows.map((row) => row.votes));
            v.rows.forEach((row) => {
                const li = body.querySelector(`.c-votes-row[data-id="${row.id}"]`);
                if (li) {
                    li.querySelector(".c-votes-rank").textContent = row.rank;
                    li.querySelector(".c-votes-fill").style.width = `${(100 * row.votes) / max}%`;
                    li.querySelector(".c-votes-label").innerHTML = `<b>${row.pct}%</b> · ${row.votes}`;
                }
            });
            return;
        }
        shown = key;
        const title = `${esc(v.title)}${v.accent ? `<em>${esc(v.accent)}</em>` : ""}`;
        body.innerHTML = `
            <section class="c-votes c-fade">
                <header class="c-votes-head"><h1 class="c-votes-title">${title}</h1><span class="c-votes-count">${count}</span></header>
                ${v.show
                    ? `<ol class="c-votes-rows">${voteRows(v)}</ol>`
                    : `<div class="c-votes-soon"><p>Results coming soon</p><p>Vote with the QR code on your ticket</p></div>`}
                <footer class="c-votes-foot">${voteFoot(v)}</footer>
            </section>`;
        requestAnimationFrame(() =>
            requestAnimationFrame(() =>
                body.querySelectorAll(".c-votes-fill").forEach((fill) => (fill.style.width = `${fill.dataset.width}%`))
            )
        );
        if (v.published && !confettiDone.has(v.id)) {
            confettiDone.add(v.id);
            confetti();
        }
    }

    function render(data, animate) {
        setMotto(data);
        if (busy) {
            return; // the reveal finishes first; the next poll catches up
        }
        if (data.kind === "raffle") {
            renderRaffle(data.raffle, animate);
        } else if (data.kind === "vote") {
            renderVote(data.vote);
        } else if (shown !== "idle") {
            shown = "idle";
            renderIdle(data.idle);
        }
    }

    // ------------------------------------------------------------ polling
    async function poll() {
        try {
            const response = await fetch(url, { cache: "no-store", credentials: "omit" });
            if (response.status === 403) {
                body.innerHTML = '<section class="c-votes-soon"><p>This screen link was replaced</p><p>Open the big screen again from Raffles &amp; voting.</p></section>';
                shown = "refused";
                return; // stop polling
            }
            if (response.ok) {
                render(await response.json(), true);
            }
        } catch {
            // network hiccup at the venue: keep showing the last state
        }
        setTimeout(poll, POLL_MS);
    }

    render(JSON.parse(stage.dataset.first), false);
    setTimeout(poll, POLL_MS);
}
// the bundle is loaded in <head>: start once the stage exists
if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ilriScreen);
} else {
    ilriScreen();
}
