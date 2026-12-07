/** @odoo-module **/

import { registry } from "@web/core/registry";

// The ILRI monochrome theme applies to Odoo's own widgets only inside the Events app:
// body.ilri-theme is set while that app is open, or while an event / voucher screen is shown
// (an action opened from a link has no app yet). Other apps keep Odoo's look.
const EVENTS_APP = "event.event_main_menu";

function isEventAction(action) {
    if (!action) {
        return false;
    }
    const model = action.res_model || "";
    const tag = action.tag || "";
    return model.startsWith("event.") || model.startsWith("ilri.") || tag.startsWith("ilri_");
}

export const ilriThemeService = {
    dependencies: ["menu", "action"],
    start(env, { menu, action }) {
        const apply = () => {
            const app = menu.getCurrentApp();
            const controller = action.currentController;
            const on = app ? app.xmlid === EVENTS_APP : isEventAction(controller && controller.action);
            document.body.classList.toggle("ilri-theme", Boolean(on));
        };
        env.bus.addEventListener("MENUS:APP-CHANGED", apply);
        env.bus.addEventListener("ACTION_MANAGER:UI-UPDATED", apply);
        apply();
        return { apply };
    },
};

registry.category("services").add("ilri_theme", ilriThemeService);
