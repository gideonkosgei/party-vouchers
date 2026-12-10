/* Voucher scanner: scans over JSON-RPC (ilri.voucher.redemption.redeem) so the page never
 * reloads between scans; the plain form post is the fallback without JavaScript.
 * USB/Bluetooth scanners type the code and press Enter; phones can use the camera. */
(function () {
    "use strict";
    var form = document.getElementById("redeem_form");
    var input = document.getElementById("code");
    var station = document.getElementById("station_id");
    var resultBox = document.getElementById("result");
    var choices = document.getElementById("choices");
    var recent = document.getElementById("recent");
    var pendingCode = null;
    var busy = false;

    function rpc(method, args) {
        return fetch("/web/dataset/call_kw/ilri.voucher.redemption/" + method, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            credentials: "same-origin",
            body: JSON.stringify({
                jsonrpc: "2.0", method: "call",
                params: { model: "ilri.voucher.redemption", method: method, args: args, kwargs: {} },
            }),
        }).then(function (response) { return response.json(); }).then(function (data) {
            if (data.error) {
                throw new Error((data.error.data && data.error.data.message) || data.error.message);
            }
            return data.result;
        });
    }

    function el(tag, className, text) {
        var node = document.createElement(tag);
        if (className) { node.className = className; }
        if (text !== undefined) { node.textContent = text; }
        return node;
    }

    function showResult(result) {
        resultBox.className = "result " + result.state;
        resultBox.textContent = "";
        resultBox.appendChild(el("div", "result_msg", result.message));
        if (result.attendee) {
            var sub = result.attendee;
            if (result.meals) {
                sub += " · Meals " + result.meals;
                if (result.desserts) { sub += " · Desserts " + result.desserts; }
                sub += " · Drinks " + result.drinks;
            }
            resultBox.appendChild(el("div", "result_sub", sub));
        }
        choices.style.display = result.state === "choose" ? "" : "none";
        if (navigator.vibrate) { navigator.vibrate(result.state === "valid" ? 80 : [80, 60, 80]); }
    }

    function showError(message) {
        showResult({ state: "rejected", message: message, attendee: "" });
    }

    function refreshRecent() {
        return rpc("get_scanner_state", []).then(function (state) {
            recent.textContent = "";
            state.recent.forEach(function (scan) {
                var row = el("tr", scan.state);
                row.appendChild(el("td", "time", scan.time));
                row.appendChild(el("td", "", scan.attendee));
                row.appendChild(el("td", "", scan.voucher));
                row.appendChild(el("td", "reason", scan.reason));
                recent.appendChild(row);
            });
        });
    }

    function scan(code, voucherType) {
        if (busy || !code) { return; }
        busy = true;
        var stationId = station.value ? parseInt(station.value, 10) : false;
        rpc("redeem", [code, voucherType || false, stationId]).then(function (result) {
            pendingCode = result.state === "choose" ? code : null;
            showResult(result);
            return refreshRecent();
        }).catch(function (error) { showError(error.message); }).then(function () {
            busy = false;
            input.value = "";
            input.focus();
        });
    }

    form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var choice = ev.submitter ? ev.submitter.value : "";
        if (ev.submitter && ev.submitter.name === "choice") {
            scan(pendingCode || form.querySelector("input[name=pending_code]").value, choice);
        } else {
            scan(input.value.trim());
        }
    });

    // The station is remembered on the user, so it follows them to another device.
    station.addEventListener("change", function () {
        rpc("set_scanner_station", [station.value ? parseInt(station.value, 10) : false])
            .catch(function (error) { showError(error.message); });
        input.focus();
    });

    // Camera scanning where the browser has the BarcodeDetector API (e.g. Chrome on Android); needs HTTPS.
    if (!("BarcodeDetector" in window) || !navigator.mediaDevices) { return; }
    var btn = document.getElementById("camera_btn");
    var video = document.getElementById("camera");
    btn.style.display = "inline-block";
    btn.addEventListener("click", function () {
        var detector = new window.BarcodeDetector({ formats: ["qr_code"] });
        navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } }).then(function (stream) {
            video.srcObject = stream;
            video.style.display = "block";
            video.play();
            btn.style.display = "none";
            var last = "";
            setInterval(function () {
                if (busy) { return; }
                detector.detect(video).then(function (codes) {
                    if (!codes.length || codes[0].rawValue === last) { return; }
                    last = codes[0].rawValue;   // the same QR stays in view: scan it once
                    setTimeout(function () { last = ""; }, 4000);
                    scan(last);
                }).catch(function () {});
            }, 300);
        }).catch(function (err) { showError("Camera unavailable: " + err.message); });
    });
})();
