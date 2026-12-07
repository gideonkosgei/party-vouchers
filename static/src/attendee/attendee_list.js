/** @odoo-module **/

import { onWillStart, onWillUpdateProps, useState } from "@odoo/owl";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { KanbanController } from "@web/views/kanban/kanban_controller";
import { kanbanView } from "@web/views/kanban/kanban_view";
import { ListController } from "@web/views/list/list_controller";
import { listView } from "@web/views/list/list_view";

// Status chips: each is a saved filter of the search view, so they combine with the search bar.
const CHIPS = [
    { key: "all", label: _t("All"), filter: null },
    { key: "not_arrived", label: _t("Not arrived"), filter: "ilri_st_not_arrived" },
    { key: "checked_in", label: _t("Checked in"), filter: "ilri_st_checked_in" },
    { key: "partly_used", label: _t("Partly used"), filter: "ilri_st_partly_used" },
    { key: "all_used", label: _t("All used"), filter: "ilri_st_all_used" },
    { key: "comps", label: _t("Comps"), filter: "ilri_comp" },
    { key: "cancelled", label: _t("Cancelled"), filter: "ilri_st_cancelled" },
];
const CHIP_FILTERS = CHIPS.map((c) => c.filter).filter(Boolean);
const MENUS = [
    {
        key: "dietary",
        label: _t("Dietary"),
        items: [
            { filter: "ilri_meal_non_veg", label: _t("Non-vegetarian") },
            { filter: "ilri_meal_veg", label: _t("Vegetarian") },
            { filter: "ilri_meal_none", label: _t("Not specified") },
        ],
    },
    {
        key: "beverage",
        label: _t("Beverage"),
        items: [
            { filter: "ilri_drink_juice_soda", label: _t("Juice / Soda") },
            { filter: "ilri_drink_wine", label: _t("Wine") },
            { filter: "ilri_drink_beer", label: _t("Beer") },
            { filter: "ilri_drink_none", label: _t("Not specified") },
        ],
    },
    {
        key: "groupby",
        label: _t("Group by"),
        items: [
            { filter: "ilri_group_status", label: _t("Status") },
            { filter: "ilri_group_dietary", label: _t("Dietary") },
            { filter: "ilri_group_beverage", label: _t("Beverage") },
            { filter: "ilri_group_comp_flag", label: _t("Comp") },
        ],
    },
];

/** Shared by the list and kanban controllers: the header band, chips and filter menus. */
function useAttendeeHeader(component) {
    const orm = useService("orm");
    const action = useService("action");
    const state = useState({ counts: {}, event: "" });
    const searchModel = component.env.searchModel;

    async function loadCounts() {
        const domain = searchModel.globalDomain || [];
        const [counts, event] = await Promise.all([
            orm.call("event.registration", "ilri_status_counts", [domain]),
            orm.call("event.event", "ilri_attendee_caption", [domain]),
        ]);
        state.counts = counts;
        state.event = event;
    }
    onWillStart(loadCounts);
    onWillUpdateProps(loadCounts);

    function item(name) {
        return searchModel.getSearchItems((i) => i.name === name)[0];
    }
    return {
        state,
        chips: CHIPS,
        menus: MENUS,
        isActive(name) {
            const found = name && item(name);
            return Boolean(found && found.isActive);
        },
        activeChip() {
            const chip = CHIPS.find((c) => c.filter && this.isActive(c.filter));
            return chip ? chip.key : "all";
        },
        selectChip(chip) {
            for (const name of CHIP_FILTERS) {
                const found = item(name);
                if (found && found.isActive && name !== chip.filter) {
                    searchModel.toggleSearchItem(found.id);
                }
            }
            const target = chip.filter && item(chip.filter);
            if (target && !target.isActive) {
                searchModel.toggleSearchItem(target.id);
            }
        },
        toggle(name) {
            const found = item(name);
            if (found) {
                searchModel.toggleSearchItem(found.id);
            }
        },
        register() {
            return action.doAction("ilri_event_voucher.action_ilri_register_attendee", {
                additionalContext: { default_event_id: component.props.context.default_event_id },
                onClose: () => component.model.load(),
            });
        },
        import() {
            return action.doAction("ilri_event_voucher.action_ilri_event_attendee_import", {
                additionalContext: { default_event_id: component.props.context.default_event_id },
                onClose: () => component.model.load(),
            });
        },
    };
}

export class IlriAttendeeListController extends ListController {
    static template = "ilri_event_voucher.AttendeeListView";
    static components = { ...ListController.components, Dropdown, DropdownItem };
    setup() {
        super.setup();
        this.header = useAttendeeHeader(this);
    }
    async exportAll() {
        await this.onExportData();
    }
}

export class IlriAttendeeKanbanController extends KanbanController {
    static template = "ilri_event_voucher.AttendeeKanbanView";
    static components = { ...KanbanController.components, Dropdown, DropdownItem };
    setup() {
        super.setup();
        this.header = useAttendeeHeader(this);
    }
}

registry.category("views").add("ilri_attendee_list", { ...listView, Controller: IlriAttendeeListController });
registry.category("views").add("ilri_attendee_kanban", { ...kanbanView, Controller: IlriAttendeeKanbanController });
