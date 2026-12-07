/** @odoo-module **/
/* The camera inside the public scanner page's body (no overlay of its own). The page mounts it only in
 * camera mode and unmounts it as soon as a code is read, which stops the stream and hides the video and
 * its 1× / 2× / TORCH rail before the question or result is shown; returning to camera mode starts it
 * again. Keyboard wedges (USB/Bluetooth scanners) are read here too while the camera is shown. */

import { Component, onMounted, onWillUnmount, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { normaliseCode } from "./camera_scanner";
import { IlriQrVideo } from "./qr_video";

const SAME_CODE_MS = 4000; // the same QR still in front of the camera after a restart is not a new scan
// across mounts: the camera restarts after every scan, the guest may still hold the same QR up
const lastRead = { code: "", at: 0 };
let granted = false; // asked once per page: later starts skip the permission check

export class IlriCameraView extends Component {
    static template = "ilri_event_voucher.CameraView";
    static components = { IlriQrVideo };
    static props = {
        facing: String, // environment | user
        onCode: Function, // (code, source)
    };

    setup() {
        this.state = useState({ phase: granted ? "ready" : "starting", message: "" });
        this.keys = { buffer: "", at: 0 };
        this.done = false;
        onMounted(() => {
            this.onKey = (ev) => this.onKeydown(ev);
            document.addEventListener("keydown", this.onKey, true);
            if (!granted) {
                this.check();
            }
        });
        onWillUnmount(() => document.removeEventListener("keydown", this.onKey, true));
    }

    /** Ask for the camera once ourselves, so a refusal can be explained instead of a generic error. */
    async check() {
        if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            this.state.phase = "insecure";
            return;
        }
        try {
            const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: this.props.facing } });
            stream.getTracks().forEach((track) => track.stop());
            granted = true;
            this.state.phase = "ready";
        } catch (error) {
            this.state.phase =
                error.name === "NotAllowedError" || error.name === "SecurityError"
                    ? "denied"
                    : error.name === "NotFoundError" || error.name === "OverconstrainedError"
                    ? "nocamera"
                    : "error";
            this.state.message = error.message || "";
        }
    }

    emit(code, source) {
        if (this.done) {
            return;
        }
        this.done = true; // one code per start: the page unmounts this view right away
        Object.assign(lastRead, { code, at: Date.now() });
        this.props.onCode(code, source);
    }

    onResult(raw) {
        const code = normaliseCode(raw);
        const now = Date.now();
        if (!code || (code === lastRead.code && now - lastRead.at < SAME_CODE_MS)) {
            if (code) {
                lastRead.at = now;
            }
            return;
        }
        this.emit(code, "camera");
    }

    onError(error) {
        // detection errors on single frames are normal; only a failed start matters
        if (error && /Could not start/.test(error.message || "")) {
            this.state.phase = "error";
            this.state.message = error.message;
        }
    }

    onKeydown(ev) {
        if (ev.target && ["INPUT", "TEXTAREA"].includes(ev.target.tagName)) {
            return;
        }
        const now = Date.now();
        if (now - this.keys.at > 300) {
            this.keys.buffer = "";
        }
        this.keys.at = now;
        if (ev.key === "Enter") {
            const code = normaliseCode(this.keys.buffer);
            this.keys.buffer = "";
            if (code.length >= 5) {
                ev.preventDefault();
                this.emit(code, "keyboard");
            }
        } else if (ev.key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
            this.keys.buffer += ev.key;
        }
    }

    get problem() {
        return {
            denied: { title: _t("CAMERA BLOCKED"), text: _t("Allow the camera for this site (lock icon by the address), then reload. Or type the code.") },
            insecure: { title: _t("CAMERA NEEDS HTTPS"), text: _t("Open the https:// link of this page, or type the code.") },
            nocamera: { title: _t("NO CAMERA FOUND"), text: _t("Type the code printed under the QR.") },
            error: { title: _t("CAMERA NOT AVAILABLE"), text: this.state.message || _t("Type the code printed under the QR.") },
        }[this.state.phase];
    }
}
