/** @odoo-module **/
// Staff sign-in: the "Show" button inside the password field shows or hides the password.

document.addEventListener("click", (ev) => {
    const button = ev.target.closest(".o_ilri_pw_toggle");
    if (!button) {
        return;
    }
    const input = document.getElementById(button.getAttribute("aria-controls"));
    if (!input) {
        return;
    }
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    button.textContent = show ? "Hide" : "Show";
    button.setAttribute("aria-pressed", String(show));
    button.setAttribute("aria-label", show ? "Hide password" : "Show password");
    input.focus();
});
