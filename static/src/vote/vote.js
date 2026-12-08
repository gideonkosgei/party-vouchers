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
    function ready() {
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
