/** @odoo-module **/
/* Full-screen QR reader for the scanner screens: IlriQrVideo (HD camera, BarcodeDetector API, ZXing
 * fallback) with a large square viewfinder, a torch toggle and a camera switch.
 * The parent redeems each code and shows the result in the "result" slot; reading pauses while
 * `paused` is true and resumes on its own. USB/Bluetooth scanners (keyboard wedges) and a typed short
 * code work on the same screen. */

import { Component, onMounted, onWillUnmount, useRef, useState } from "@odoo/owl";
import { IlriQrVideo } from "./qr_video";
import { _t } from "@web/core/l10n/translation";

const SAME_CODE_MS = 4000; // the same QR still in front of the camera after the pause is not a new scan
const BURST_MS = 35; // keyboard wedges type faster than this between keys

/** The token of a /v/<token> link (no navigation), else the value as read. */
export function normaliseCode(raw) {
    const value = (raw || "").trim();
    const match = value.match(/(?:^|\/v\/)([A-Za-z0-9]{10})\/?(?:[?#].*)?$/);
    return match && (value.includes("/v/") || /^[A-Za-z0-9]{10}$/.test(value)) ? match[1] : value;
}

export class IlriCameraScanner extends Component {
    static template = "ilri_event_voucher.CameraScanner";
    static components = { IlriQrVideo };
    static props = {
        onCode: Function, // (code, source) => Promise
        onClose: Function,
        paused: { type: Boolean, optional: true },
        title: { type: String, optional: true },
        slots: { type: Object, optional: true },
    };

    setup() {
        this.root = useRef("root");
        this.manual = useRef("manual");
        this.state = useState({
            phase: "starting", // starting | ready | denied | insecure | nocamera | error
            facing: "environment",
            cameraKey: 1,
            torch: false,
            torchAvailable: false,
            message: "",
            manual: "",
            showManual: false,
        });
        this.last = { code: "", at: 0 };
        this.keys = { buffer: "", at: 0 };
        onMounted(() => {
            this.onKey = (ev) => this.onKeydown(ev);
            document.addEventListener("keydown", this.onKey, true);
            this.start();
        });
        onWillUnmount(() => document.removeEventListener("keydown", this.onKey, true));
    }

    /** Ask for the camera once ourselves, so a refusal can be explained instead of a generic error. */
    async start() {
        if (!window.isSecureContext || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            this.state.phase = "insecure";
            return;
        }
        try {
            const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: this.state.facing } });
            stream.getTracks().forEach((track) => track.stop());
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

    get video() {
        return this.root.el && this.root.el.querySelector("video");
    }

    get track() {
        const video = this.video;
        const stream = video && video.srcObject;
        return stream && stream.getVideoTracks ? stream.getVideoTracks()[0] : null;
    }

    onReady() {
        const track = this.track;
        const capabilities = track && track.getCapabilities ? track.getCapabilities() : {};
        this.state.torchAvailable = Boolean(capabilities.torch);
        this.state.torch = false;
    }

    onResult(raw) {
        if (this.props.paused) {
            return;
        }
        const code = normaliseCode(raw);
        const now = Date.now();
        if (!code || (code === this.last.code && now - this.last.at < SAME_CODE_MS)) {
            this.last.at = now;
            return;
        }
        this.last = { code, at: now };
        this.props.onCode(code, "camera");
    }

    onError(error) {
        // detection errors on single frames are normal; only a failed start matters
        if (error && /Could not start|could not be mounted/.test(error.message || "")) {
            this.state.phase = "error";
            this.state.message = error.message;
        }
    }

    async toggleTorch() {
        const track = this.track;
        if (!track) {
            return;
        }
        try {
            await track.applyConstraints({ advanced: [{ torch: !this.state.torch }] });
            this.state.torch = !this.state.torch;
        } catch {
            this.state.torchAvailable = false;
        }
    }

    switchCamera() {
        this.state.facing = this.state.facing === "environment" ? "user" : "environment";
        this.state.cameraKey++;
        this.state.torchAvailable = false;
        this.state.torch = false;
    }

    /** Keyboard wedges type the code in a burst and press Enter; people typing use the field. */
    onKeydown(ev) {
        if (ev.target && ["INPUT", "TEXTAREA"].includes(ev.target.tagName)) {
            return;
        }
        if (ev.key === "Escape" && !this.props.paused) {
            this.props.onClose();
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
            // a link or token from the QR, or the 5-digit short code from the ticket's barcode
            if ((code.length >= 6 || /^\d{5}$/.test(code)) && !this.props.paused) {
                ev.preventDefault();
                this.last = { code, at: now };
                this.props.onCode(code, "keyboard");
            }
        } else if (ev.key.length === 1) {
            this.keys.buffer += ev.key;
        }
    }

    onManualSubmit(ev) {
        ev.preventDefault();
        const code = normaliseCode(this.state.manual);
        if (code && !this.props.paused) {
            this.state.manual = "";
            this.props.onCode(code, "manual");
        }
    }

    toggleManual() {
        this.state.showManual = !this.state.showManual;
        if (this.state.showManual) {
            setTimeout(() => this.manual.el && this.manual.el.focus(), 0);
        }
    }

    get problem() {
        return {
            denied: {
                title: _t("CAMERA BLOCKED"),
                steps: [
                    _t("Tap the lock or camera icon next to the address bar."),
                    _t("Allow the camera for this site, then reload the page."),
                    _t("Meanwhile, type the short code printed under the QR below."),
                ],
            },
            insecure: {
                title: _t("CAMERA NEEDS HTTPS"),
                steps: [
                    _t("The camera only works on a secure (https://) address."),
                    _t("Ask an event manager for the https link of this page."),
                    _t("Meanwhile, type the short code printed under the QR below."),
                ],
            },
            nocamera: {
                title: _t("NO CAMERA FOUND"),
                steps: [_t("This device has no usable camera."), _t("Type the short code printed under the QR below.")],
            },
            error: {
                title: _t("CAMERA NOT AVAILABLE"),
                steps: [this.state.message || _t("The camera could not start."), _t("Type the short code below.")],
            },
        }[this.state.phase];
    }
}
