/** @odoo-module ignore **/
// Voting page: "Vote for <name>" on the button once a nominee is picked, and one submit only.
// Every 5 s it asks whether the category opened or closed, and reloads when it did.
(function () {
    "use strict";
    const POLL_MS = 5000;
    function watchPhase() {
        const main = document.querySelector(".c-vote[data-status-url]");
        if (!main || !main.dataset.phase) {
            return;
        }
        let sending = false;
        document.addEventListener("submit", () => (sending = true));
        async function poll() {
            try {
                const response = await fetch(main.dataset.statusUrl, { cache: "no-store", credentials: "omit" });
                if (response.ok) {
                    const data = await response.json();
                    if (data.phase && data.phase !== main.dataset.phase && !sending) {
                        window.location.reload();
                        return;
                    }
                }
            } catch {
                // venue Wi-Fi hiccup: try again
            }
            setTimeout(poll, POLL_MS);
        }
        setTimeout(poll, POLL_MS);
    }
    // "Voting opens in 12 min": counts down every second (against the server's clock), reloads at zero
    function countdowns() {
        const items = document.querySelectorAll("[data-opens-ms]");
        if (!items.length) {
            return;
        }
        const first = items[0];
        const skew = first.dataset.nowMs ? Number(first.dataset.nowMs) - Date.now() : 0;
        function tick() {
            let reload = false;
            items.forEach((el) => {
                const left = Number(el.dataset.opensMs) - (Date.now() + skew);
                const out = el.querySelector(".c-countdown-value") || el;
                if (left <= 0) {
                    reload = true;
                    out.textContent = "now";
                    return;
                }
                const minutes = Math.ceil(left / 60000);
                if (minutes >= 120) {
                    out.textContent = "in " + Math.floor(minutes / 60) + " h";
                } else if (left >= 60000) {
                    out.textContent = "in " + minutes + " min";
                } else {
                    out.textContent = "in " + Math.ceil(left / 1000) + " s";
                }
            });
            if (reload) {
                setTimeout(() => window.location.reload(), 1500);
                return;
            }
            setTimeout(tick, 1000);
        }
        tick();
    }
    // share pages: the chosen photo's name on the drop zone, and one submit only
    function sharing() {
        const form = document.querySelector(".c-share-form");
        if (!form) {
            return;
        }
        const file = form.querySelector("input[type=file]");
        if (file) {
            file.addEventListener("change", () => {
                const label = file.closest(".c-share-file");
                label.classList.toggle("has-file", Boolean(file.files.length));
                label.querySelector("span").textContent = file.files.length ? file.files[0].name : "Take or choose a photo";
            });
        }
        form.addEventListener("submit", (ev) => {
            if (form.dataset.sent) {
                ev.preventDefault();
                return;
            }
            form.dataset.sent = "1";
            const button = form.querySelector("button[type=submit]");
            if (button) {
                button.disabled = true;
                button.textContent = "Sending…";
            }
        });
    }
    function ready() {
        countdowns();
        sharing();
        watchPhase();
        const form = document.querySelector(".c-vote-form");
        if (!form) {
            return;
        }
        const button = form.querySelector(".c-vote-submit");
        const picked = () => form.querySelector("input[name=nominee_id]:checked");
        const update = () => {
            const input = picked();
            button.disabled = !input;
            button.textContent = input ? "Vote for " + input.dataset.name : "Vote";
        };
        form.addEventListener("change", update);
        form.addEventListener("submit", (ev) => {
            if (!picked() || form.dataset.sent) {
                ev.preventDefault();
                return;
            }
            form.dataset.sent = "1";
            button.disabled = true;
            button.textContent = "Sending…";
        });
        update();
    }
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", ready);
    } else {
        ready();
    }
})();
