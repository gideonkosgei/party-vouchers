/** @odoo-module **/
/* widget="ilri_cropped_photo" on a photo field (nominees, long service honorees): the photo in a circle with
 * its crop; a click opens the same dialog as the nominee photo slots (upload or camera, then position and
 * zoom). Needs photo_crop and photo_unique in the view. */
import { Component, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { IlriNomineePhotoDialog, cropStyle } from "@ilri_event_voucher/raffles/raffles";

export class IlriCroppedPhotoField extends Component {
    static template = "ilri_event_voucher.CroppedPhotoField";
    static props = { ...standardFieldProps };

    setup() {
        this.dialog = useService("dialog");
        this.cropStyle = cropStyle;
        this.state = useState({ preview: "" }); // a photo chosen and not saved yet
    }
    get data() {
        return this.props.record.data;
    }
    get src() {
        if (this.state.preview) {
            return this.state.preview;
        }
        if (!this.data[this.props.name]) {
            return "";
        }
        const r = this.props.record;
        return r.resId ? "/web/image/" + r.resModel + "/" + r.resId + "/" + this.props.name + "?unique=" + (this.data.photo_unique || "") : "";
    }
    get crop() {
        return this.data.photo_crop || { x: 50, y: 50, zoom: 1 };
    }
    get initials() {
        const parts = String(this.data.name || this.data.display_name || "").split(/\s+/).filter((p) => /^\p{L}/u.test(p));
        return parts.length ? (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase() : "";
    }
    open() {
        if (this.props.readonly) {
            return;
        }
        this.dialog.add(IlriNomineePhotoDialog, {
            name: this.data.name || this.data.display_name || "",
            src: this.src,
            crop: this.crop,
            onUse: async (values, src) => {
                const changes = { photo_crop: values.crop };
                if (values.data) {
                    changes[this.props.name] = values.data;
                    this.state.preview = src;
                }
                await this.props.record.update(changes);
            },
            onRemove: async () => {
                this.state.preview = "";
                await this.props.record.update({ [this.props.name]: false, photo_crop: false });
            },
        });
    }
}

registry.category("fields").add("ilri_cropped_photo", {
    component: IlriCroppedPhotoField,
    supportedTypes: ["binary"],
    fieldDependencies: [
        { name: "photo_crop", type: "json" },
        { name: "photo_unique", type: "char" },
    ],
});
