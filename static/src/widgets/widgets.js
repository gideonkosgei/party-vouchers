/** @odoo-module **/

import { Component } from "@odoo/owl";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

const fields = registry.category("fields");
const viewWidgets = registry.category("view_widgets");

export function initials(name) {
    return (name || "?").split(/\s+/).filter(Boolean).slice(0, 2).map((p) => p[0]).join("").toUpperCase() || "?";
}

export const STATUS = {
    not_arrived: { icon: "○", label: _t("Not arrived"), cls: "ilri-badge-dashed" },
    checked_in: { icon: "●", label: _t("Checked in"), cls: "ilri-badge-outline" },
    partly_used: { icon: "◐", label: _t("Partly used"), cls: "ilri-badge-outline" },
    all_used: { icon: "✓", label: _t("All used"), cls: "ilri-badge-solid" },
    cancelled: { icon: "", label: _t("Cancelled"), cls: "ilri-badge-cancelled" },
};

// ---------------------------------------------------------------- option cards (selection)
let cardsId = 0;
export class IlriOptionCards extends Component {
    static template = "ilri_event_voucher.OptionCards";
    static props = { ...standardFieldProps, kind: { type: String, optional: true } };

    setup() {
        this.groupName = `ilri_cards_${cardsId++}`;
    }
    get options() {
        const data = this.props.record.data.ilri_option_data;
        if (this.props.kind && data && data[this.props.kind]) {
            return data[this.props.kind];
        }
        return this.props.record.fields[this.props.name].selection;
    }
    get value() {
        return this.props.record.data[this.props.name];
    }
    select(value) {
        this.props.record.update({ [this.props.name]: value });
    }
}
fields.add("ilri_option_cards", {
    component: IlriOptionCards,
    supportedTypes: ["selection"],
    extractProps: ({ options }) => ({ kind: options.kind }),
});

// ---------------------------------------------------------------- stepper (integer)
export class IlriStepper extends Component {
    static template = "ilri_event_voucher.Stepper";
    static props = { ...standardFieldProps, min: { type: Number, optional: true }, max: { type: Number, optional: true } };
    static defaultProps = { min: 0, max: 99 };

    get value() {
        return this.props.record.data[this.props.name] || 0;
    }
    step(delta) {
        const value = Math.min(this.props.max, Math.max(this.props.min, this.value + delta));
        this.props.record.update({ [this.props.name]: value });
    }
}
fields.add("ilri_stepper", {
    component: IlriStepper,
    supportedTypes: ["integer"],
    extractProps: ({ options }) => ({ min: options.min ?? 0, max: options.max ?? 99 }),
});

// ---------------------------------------------------------------- attendee list cells
export class IlriAttendeeCell extends Component {
    static template = "ilri_event_voucher.AttendeeCell";
    static props = { ...standardFieldProps };
    get data() {
        return this.props.record.data;
    }
    get initials() {
        return initials(this.data.name);
    }
    get arrived() {
        return !["not_arrived", "cancelled", false, undefined].includes(this.data.attendee_status);
    }
}
fields.add("ilri_attendee_cell", { component: IlriAttendeeCell, supportedTypes: ["char"] });

export class IlriStatusBadge extends Component {
    static template = "ilri_event_voucher.StatusBadge";
    static props = { ...standardFieldProps };
    get status() {
        return STATUS[this.props.record.data[this.props.name]] || null;
    }
}
fields.add("ilri_status_badge", { component: IlriStatusBadge, supportedTypes: ["selection"] });

export class IlriPreference extends Component {
    static template = "ilri_event_voucher.Preference";
    static props = { ...standardFieldProps };
    /** Beverage: the drink locked at the first drink wins over the registered preference. */
    get locked() {
        const data = this.props.record.data;
        return this.props.name === "drink_preference" && !!data.drink_choice_locked && !!data.drink_choice;
    }
    get label() {
        const name = this.locked ? "drink_choice" : this.props.name;
        const value = this.props.record.data[name];
        const options = this.props.record.fields[name].selection;
        const found = options.find((o) => o[0] === value);
        return found ? found[1] : "";
    }
}
fields.add("ilri_preference", { component: IlriPreference, supportedTypes: ["selection"] });

export class IlriTime extends Component {
    static template = "ilri_event_voucher.Time";
    static props = { ...standardFieldProps };
    get text() {
        const value = this.props.record.data[this.props.name];
        return value ? value.toFormat("HH:mm") : "—";
    }
}
fields.add("ilri_time", { component: IlriTime, supportedTypes: ["datetime"] });

export class IlriMealDot extends Component {
    static template = "ilri_event_voucher.MealDot";
    static props = { ...standardFieldProps };
    get data() {
        return this.props.record.data;
    }
    get time() {
        const at = this.data.meal_redeemed_at;
        return at ? at.toFormat("HH:mm") : "—";
    }
}
fields.add("ilri_meal_dot", { component: IlriMealDot, supportedTypes: ["integer"] });

export class IlriDrinkSegments extends Component {
    static template = "ilri_event_voucher.DrinkSegments";
    static props = { ...standardFieldProps };
    get used() {
        return this.props.record.data.drinks_count || 0;
    }
    get total() {
        return this.props.record.data.drinks_allowance || 0;
    }
    get segments() {
        return Array.from({ length: Math.min(this.total, 12) }, (_, i) => i < this.used);
    }
}
fields.add("ilri_drink_segments", { component: IlriDrinkSegments, supportedTypes: ["integer"] });

export class IlriActivity extends Component {
    static template = "ilri_event_voucher.Activity";
    static props = { ...standardFieldProps };
    get text() {
        const data = this.props.record.data;
        const at = data.last_activity_datetime;
        if (at && at.hasSame(luxon.DateTime.now(), "day")) {
            return at.toFormat("HH:mm");
        }
        return data.last_activity_label || "—";
    }
}
fields.add("ilri_activity", { component: IlriActivity, supportedTypes: ["char"] });

// ---------------------------------------------------------------- row menu (⋯)
export class IlriRowMenu extends Component {
    static template = "ilri_event_voucher.RowMenu";
    static components = { Dropdown, DropdownItem };
    static props = { ...standardWidgetProps };

    setup() {
        this.action = useService("action");
        this.orm = useService("orm");
    }
    get items() {
        const record = this.props.record;
        const cancelled = record.data.state === "cancel";
        return [
            { key: "open", label: _t("Open") },
            { key: "action_ilri_resend_ticket", label: _t("Resend ticket"), hidden: cancelled },
            { key: "action_ilri_print_ticket", label: _t("Print ticket & vouchers"), hidden: cancelled },
            { key: "action_ilri_add_comp", label: _t("Add comp allowance"), hidden: cancelled },
            { key: "action_ilri_cancel", label: _t("Cancel registration"), hidden: cancelled, danger: true },
        ].filter((i) => !i.hidden);
    }
    async run(item) {
        const record = this.props.record;
        if (item.key === "open") {
            return record.model.env.services?.action
                ? this.action.switchView("form", { resId: record.resId })
                : null;
        }
        if (item.key === "action_ilri_cancel" && !window.confirm(_t("Cancel the registration of %s?", record.data.name))) {
            return;
        }
        const result = await this.orm.call("event.registration", item.key, [[record.resId]]);
        if (result && typeof result === "object") {
            await this.action.doAction(result, { onClose: () => record.model.load() });
        }
        await record.model.load();
    }
}
viewWidgets.add("ilri_row_menu", { component: IlriRowMenu });
