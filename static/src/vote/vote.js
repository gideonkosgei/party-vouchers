/** @odoo-module ignore **/
// Voting page: "Vote for <name>" on the button once a nominee is picked, and one submit only.
(function () {
    "use strict";
    function ready() {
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
