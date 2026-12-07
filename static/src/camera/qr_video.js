/** @odoo-module **/
/* The camera reader behind IlriCameraScanner. Odoo's BarcodeVideoScanner reads only inside a thin,
 * wide crop strip made for 1D barcodes and opens the camera at its default (often 640×480) size, so a
 * printed QR is small and blurry there. This reader asks for an HD stream with continuous focus, reads
 * the whole picture (BarcodeDetector) or a large centred square (ZXing fallback), and shows a big
 * square guide instead of the crop strip. */

import { Component, onMounted, onWillStart, onWillUnmount, status, useRef, useState } from "@odoo/owl";
import { loadJS } from "@web/core/assets";
import { buildZXingBarcodeDetector, isVideoElementReady } from "@web/core/barcode/ZXingBarcodeDetector";
import { _t } from "@web/core/l10n/translation";

const FORMATS = ["qr_code", "code_128"]; // ticket QR codes and the admission barcode
const FRAME_MS = 120; // time between two reads
const ZXING_MAX = 900; // the ZXing fallback reads a square scaled down to at most this many pixels

/** A detector reading our two formats: the browser's own when it has QR support, else ZXing. */
async function buildDetector() {
    if ("BarcodeDetector" in window) {
        try {
            const supported = await window.BarcodeDetector.getSupportedFormats();
            if (supported.includes("qr_code")) {
                return { native: true, detector: new window.BarcodeDetector({ formats: FORMATS.filter((f) => supported.includes(f)) }) };
            }
        } catch {
            // fall through to ZXing
        }
    }
    await loadJS("/web/static/lib/zxing-library/zxing-library.js");
    const ZXingDetector = buildZXingBarcodeDetector(window.ZXing);
    return { native: false, detector: new ZXingDetector({ formats: FORMATS }) };
}

export class IlriQrVideo extends Component {
    static template = "ilri_event_voucher.QrVideo";
    static props = {
        facingMode: String,
        onResult: Function,
        onError: Function,
        onReady: { type: Function, optional: true },
        delayBetweenScan: { type: Number, optional: true },
        cssClass: { type: String, optional: true },
    };

    setup() {
        this.videoRef = useRef("video");
        this.stream = null;
        this.timer = null;
        this.canvas = document.createElement("canvas");
        // the camera's own zoom and torch, where the phone offers them (MediaStreamTrack capabilities)
        this.zoom = useState({ value: 1, min: 1, two: 2, hardware: false, ready: false, torchAvailable: false, torch: false });
        onWillStart(async () => {
            const { native, detector } = await buildDetector();
            this.native = native;
            this.detector = detector;
        });
        onMounted(() => this.start());
        onWillUnmount(() => this.stop());
    }

    async start() {
        try {
            this.stream = await navigator.mediaDevices.getUserMedia({
                audio: false,
                video: {
                    facingMode: { ideal: this.props.facingMode },
                    width: { ideal: 1920 },
                    height: { ideal: 1080 },
                },
            });
        } catch (error) {
            this.props.onError(new Error(_t("Could not start scanning. %s", error.message || error.name)));
            return;
        }
        const video = this.videoRef.el;
        if (!video || status(this) === "destroyed") {
            this.stop();
            return;
        }
        const [track] = this.stream.getVideoTracks();
        await this.focus(track);
        this.setupZoom(track);
        video.srcObject = this.stream;
        while (!isVideoElementReady(video)) {
            await new Promise((resolve) => setTimeout(resolve, 20));
            if (status(this) === "destroyed") {
                return;
            }
        }
        this.props.onReady?.();
        this.schedule(0);
    }

    /** Continuous autofocus where the phone supports choosing it (most Android phones). */
    async focus(track) {
        const capabilities = track && track.getCapabilities ? track.getCapabilities() : {};
        if ((capabilities.focusMode || []).includes("continuous")) {
            try {
                await track.applyConstraints({ advanced: [{ focusMode: "continuous" }] });
            } catch {
                // keep the camera's own focus
            }
        }
    }

    /** The rail on the right edge: 1× / 2× when the camera has a zoom of its own, TORCH when it has a light. */
    setupZoom(track) {
        this.track = track;
        const caps = track && track.getCapabilities ? track.getCapabilities() : {};
        const zoom = caps.zoom;
        if (zoom && zoom.max > zoom.min) {
            const settings = track.getSettings ? track.getSettings() : {};
            const base = Math.max(zoom.min, 1);
            Object.assign(this.zoom, {
                hardware: true,
                min: base,
                two: Math.min(zoom.max, base * 2),
                value: settings.zoom || base,
            });
        }
        this.zoom.torchAvailable = Boolean(caps.torch);
        this.zoom.torch = false;
        this.zoom.ready = true;
    }

    get zoomIsTwo() {
        return this.zoom.hardware && this.zoom.value > this.zoom.min + 0.01;
    }

    async setZoom(value) {
        if (!this.zoom.hardware || !this.track) {
            return;
        }
        try {
            await this.track.applyConstraints({ advanced: [{ zoom: value }] });
            this.zoom.value = value;
        } catch {
            // keep the current zoom
        }
    }

    async toggleTorch() {
        if (!this.track) {
            return;
        }
        try {
            await this.track.applyConstraints({ advanced: [{ torch: !this.zoom.torch }] });
            this.zoom.torch = !this.zoom.torch;
        } catch {
            this.zoom.torchAvailable = false;
        }
    }

    stop() {
        clearTimeout(this.timer);
        this.track = null;
        this.timer = null;
        if (this.stream) {
            this.stream.getTracks().forEach((track) => track.stop());
            this.stream = null;
        }
    }

    schedule(ms) {
        clearTimeout(this.timer);
        if (this.stream) {
            this.timer = setTimeout(() => this.read(), ms);
        }
    }

    async read() {
        const video = this.videoRef.el;
        if (!video || !this.stream) {
            return;
        }
        let value = "";
        try {
            value = this.native ? await this.readNative(video) : await this.readZXing(video);
        } catch (error) {
            this.props.onError(error);
        }
        if (value) {
            this.props.onResult(value);
            this.schedule(this.props.delayBetweenScan || FRAME_MS);
        } else {
            this.schedule(FRAME_MS);
        }
    }

    /** The browser's detector reads the whole frame, at full resolution. */
    async readNative(video) {
        const codes = await this.detector.detect(video);
        return codes.length ? codes[0].rawValue : "";
    }

    /** ZXing on a centred square (the guide on screen), scaled down so a read stays fast. */
    async readZXing(video) {
        const w = video.videoWidth;
        const h = video.videoHeight;
        const side = Math.round(Math.min(w, h) * 0.9);
        const scale = Math.min(1, ZXING_MAX / side);
        const out = Math.round(side * scale);
        this.canvas.width = out;
        this.canvas.height = out;
        const ctx = this.canvas.getContext("2d", { willReadFrequently: true });
        ctx.drawImage(video, (w - side) / 2, (h - side) / 2, side, side, 0, 0, out, out);
        const ZXing = window.ZXing;
        const source = new ZXing.HTMLCanvasElementLuminanceSource(this.canvas);
        try {
            return this.detector.reader.decodeWithState(new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(source))).getText();
        } catch (error) {
            if (["NotFoundException", "ChecksumException", "FormatException"].includes(error.name)) {
                return "";
            }
            throw error;
        }
    }
}
