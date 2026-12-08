/** @odoo-module ignore **/
// Big screen (/event/<slug>/screen): draws the scene the server says, polled every 2 s. The server sends
// only what the presenter revealed (a raffle winner is already stored when the name shuffle starts: the
// shuffle is decoration and plays once per draw). Scenes crossfade over 600 ms; inside a scene, photos,
// notes, greetings... move on by themselves. When the network drops, the last scene stays and polling
// retries silently. ?preview=1 is the presenter's mini preview (not counted as a display).
//
// Note: text that sits next to a ${} placeholder is built with string concatenation, because the asset
// minifier may drop a space right before or after a placeholder.
function ilriScreen() {
    "use strict";
    const POLL_MS = 2000;
    const FADE_MS = 600;
    const SHUFFLE_MS = 2600;
    const LOGO = "/ilri_event_voucher/static/src/img/ilri_cgiar_logo.png";
    const stage = document.getElementById("c_screen");
    if (!stage) {
        return;
    }
    const ribbon = document.getElementById("c_ribbon");
    const preview = Boolean(stage.dataset.preview);
    const imageUrl = stage.dataset.imageUrl || "";
    const key = stage.dataset.key || "";
    let client = "";
    try {
        client = sessionStorage.getItem("ilri_screen_client") || "";
        if (!client) {
            client = Math.random().toString(36).slice(2, 12);
            sessionStorage.setItem("ilri_screen_client", client);
        }
    } catch {
        client = Math.random().toString(36).slice(2, 12);
    }
    const url = preview ? stage.dataset.stateUrl : stage.dataset.stateUrl + "&client=" + client;
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
    const esc = (text) =>
        String(text == null ? "" : text).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
    const img = (path) => (!path ? "" : String(path).startsWith("data:") ? path : imageUrl + path + "?key=" + encodeURIComponent(key));
    // "Cultural <em>parade</em>": a roman part and an italic maroon accent
    const em = (roman, accent) => esc(roman) + (accent ? (roman ? " " : "") + "<em>" + esc(accent) + "</em>" : "");
    const lastWord = (text) => {
        const words = String(text || "").trim().split(/\s+/);
        return words.length > 1 ? em(words.slice(0, -1).join(" "), words[words.length - 1]) : em("", words[0] || "");
    };
    const pad = (n) => String(n).padStart(2, "0");
    const shuffle = (list) => {
        const a = list.slice();
        for (let i = a.length - 1; i > 0; i--) {
            const j = Math.floor(Math.random() * (i + 1));
            [a[i], a[j]] = [a[j], a[i]];
        }
        return a;
    };
    function initialsOf(name) {
        const parts = String(name || "").split(/\s+/).filter((p) => /^\p{L}/u.test(p));
        if (!parts.length) {
            return "?";
        }
        return (parts[0][0] + (parts.length > 1 ? parts[parts.length - 1][0] : "")).toUpperCase();
    }
    function picture(path, name, cls) {
        return path
            ? '<img class="' + (cls || "") + '" src="' + esc(img(path)) + '" alt=""/>'
            : '<span class="s-monogram' + (cls ? " " + cls : "") + '" aria-hidden="true">' + esc(initialsOf(name)) + "</span>";
    }

    // a nominee's photo in a shape (s-circle, s-portrait) with the committee's crop: the same focal point and
    // zoom in every shape. The inner span carries the motion (settle, drift), the img the crop.
    function nomineePhoto(p, shape) {
        if (p.photo) {
            const c = p.crop;
            const style = c
                ? "object-position:" + c.x + "% " + c.y + "%;transform:scale(" + c.zoom + ");transform-origin:" + c.x + "% " + c.y + "%"
                : "";
            return '<span class="s-ph ' + shape + '"><span class="s-ph-in"><img src="' + esc(img(p.photo)) + '" style="' + style + '" alt=""/></span></span>';
        }
        return '<span class="s-ph ' + shape + ' is-mono"><span class="s-ph-in s-monogram" aria-hidden="true">' + esc(initialsOf(p.name)) + "</span></span>";
    }
    const calm = () => stage.classList.contains("is-calm");

    // ------------------------------------------------------------ 16:9 stage and cursor
    function fit() {
        const scale = Math.min(window.innerWidth / 960, window.innerHeight / 540);
        const x = (window.innerWidth - 960 * scale) / 2;
        const y = (window.innerHeight - 540 * scale) / 2;
        stage.style.transform = "translate(" + x + "px, " + y + "px) scale(" + scale + ")";
    }
    window.addEventListener("resize", fit);
    fit();
    let cursorTimer;
    function wake() {
        document.body.classList.remove("c-cursor-hidden");
        clearTimeout(cursorTimer);
        cursorTimer = setTimeout(() => document.body.classList.add("c-cursor-hidden"), 3000);
    }
    if (!preview) {
        window.addEventListener("mousemove", wake);
        wake();
    }

    // ------------------------------------------------------------ building blocks
    function chrome(label, options = {}) {
        return (
            (options.frame === false ? "" : '<div class="s-frame"></div>') +
            '<div class="s-band"></div>' +
            (options.chip
                ? '<div class="s-chip"><img src="' + LOGO + '" alt="ILRI, a CGIAR Research Center"/></div>'
                : '<div class="s-logo"><img src="' + LOGO + '" alt="ILRI, a CGIAR Research Center"/></div>') +
            (label ? '<p class="s-label">' + esc(label) + "</p>" : "")
        );
    }

    // a view: its element, timers that stop with it, update(data) for new data on the same scene
    function view(cls, html) {
        const el = document.createElement("section");
        el.className = "s-scene" + (cls ? " " + cls : "");
        el.innerHTML = html;
        const timers = [];
        return {
            el,
            q: (sel) => el.querySelector(sel),
            every(ms, fn) {
                timers.push(setInterval(fn, ms));
            },
            later(ms, fn) {
                timers.push(setTimeout(fn, ms));
            },
            stop() {
                timers.forEach((t) => {
                    clearInterval(t);
                    clearTimeout(t);
                });
            },
            update: null,
        };
    }

    function empty(cls, label, title, line) {
        return view(
            cls,
            chrome(label) +
                '<div class="s-empty"><h1 class="s-head">' + title + "</h1>" +
                (line ? '<p class="s-small">' + esc(line) + "</p>" : "") + "</div>"
        );
    }

    function countUp(el, to, from) {
        const start = performance.now();
        const begin = from || 0;
        const step = (t) => {
            const p = Math.min(1, (t - start) / 1200);
            const eased = 1 - Math.pow(1 - p, 3);
            el.textContent = Math.round(begin + (to - begin) * eased).toLocaleString("en");
            if (p < 1) {
                requestAnimationFrame(step);
            }
        };
        requestAnimationFrame(step);
    }

    function shrinkToWidth(el, max) {
        let size = parseFloat(getComputedStyle(el).fontSize);
        while (el.scrollWidth > max && size > 24) {
            size -= 4;
            el.style.fontSize = size + "px";
        }
    }

    function confetti(scene, palette) {
        const layer = document.createElement("div");
        layer.className = "s-confetti";
        const colours = palette || ["#B38A45", "#D9C29A", "#79211C", "#E9D9B8", "#B38A45"];
        for (let i = 0; i < 70; i++) {
            const piece = document.createElement("i");
            piece.style.left = 20 + Math.random() * 75 + "%";
            piece.style.background = colours[i % colours.length];
            piece.style.setProperty("--dx", (Math.random() - 0.5) * 220 + "px");
            piece.style.setProperty("--rot", Math.random() * 90 - 45 + "deg");
            piece.style.animationDelay = Math.random() * 0.5 + "s";
            layer.appendChild(piece);
        }
        scene.appendChild(layer);
        setTimeout(() => layer.remove(), 2700);
    }

    // ------------------------------------------------------------ 1 idle (the approved home screen) and 17 blank
    function sceneIdle(d) {
        const idle = d.idle || {};
        const lines = idle.theme_lines || [];
        const details = [["Date", idle.date], ["Time", idle.time], ["Venue", idle.venue]].filter((x) => x[1]);
        return view(
            "is-idle",
            '<div class="s-legacy"><div class="c-screen">' +
                '<header class="c-screen-head"><img src="' + LOGO + '" alt="ILRI, a CGIAR Research Center" width="215" height="60"/>' +
                '<span class="c-screen-motto">' + esc(d.motto) + "</span></header>" +
                '<main class="c-screen-body"><section class="c-idle">' +
                '<p class="c-eyebrow">' + esc(idle.year + " ILRI Kenya End-of-Year Staff Celebration") + "</p>" +
                '<h1 class="c-idle-title"><span>' + esc(lines[0] || "") + "</span>" +
                (lines.length > 1 ? "<em>" + esc(lines.slice(1).join(" ")) + "</em>" : "") + "</h1>" +
                (details.length
                    ? '<div class="c-divider"></div><dl class="c-idle-details">' +
                      details.map((x) => '<div class="c-idle-detail"><dt>' + x[0] + "</dt><dd>" + esc(x[1]) + "</dd></div>").join("") +
                      "</dl>"
                    : "") +
                '</section></main><div class="c-screen-band"></div></div></div>'
        );
    }

    function sceneBlank() {
        return view("is-blank", chrome("", { frame: false }));
    }

    // ------------------------------------------------------------ 2 programme
    function sceneProgramme(d) {
        const now = d.now;
        const list = now ? d.next : d.next.slice(1);
        const first = !now && d.next[0];
        if (!now && !first) {
            return empty("", "Programme", em("Tonight's", "programme"), "The programme appears here.");
        }
        let left;
        if (now) {
            left =
                '<div class="s-prog-now"><p class="s-eyebrow">' + esc("Happening now" + (now.location ? " · " + now.location : "")) + "</p>" +
                '<h1 class="s-head s-prog-title">' + em(now.title, now.accent) + "</h1>" +
                '<p class="s-prog-when"><b>' + esc(now.start + (now.end ? " – " + now.end : "")) + "</b>" + esc(now.note ? " · " + now.note : "") + "</p>" +
                '<div class="s-prog-progress"><div class="s-prog-track"><div class="s-prog-fill" style="width:' + now.pct + '%"></div></div>' +
                '<div class="s-prog-times"><span>' + esc(now.start) + "</span><span>" + esc(now.end) + "</span></div></div></div>";
        } else {
            const words = String(first.title).split(/\s+/);
            left =
                '<div class="s-prog-now is-next"><p class="s-eyebrow">' + esc("Next up" + (first.location ? " · " + first.location : "")) + "</p>" +
                '<h1 class="s-head s-prog-title">' + em(words[0], words.slice(1).join(" ")) + "</h1>" +
                '<p class="s-prog-when"><b>' + esc(first.time) + "</b>" + esc(first.note ? " · " + first.note : "") + "</p></div>";
        }
        const right = list
            .map(
                (item, i) =>
                    '<li class="s-prog-item"><span class="s-prog-time">' + esc(item.time) + "</span>" +
                    '<span class="s-prog-name">' + esc(item.title) + (now && i === 0 ? '<span class="s-tag">UP NEXT</span>' : "") + "</span>" +
                    '<span class="s-prog-note">' + esc(item.note || item.location) + "</span></li>"
            )
            .join("");
        return view("", chrome("Programme") + left + (right ? '<div class="s-prog-rule"></div><ol class="s-prog-list">' + right + "</ol>" : ""));
    }

    // ------------------------------------------------------------ 3 photo slideshow
    function scenePhotos(d) {
        if (!d.photos.length) {
            return empty("", "Today in pictures", em("Today in", "pictures"), "Share yours from your ticket page.");
        }
        const v = view(
            "is-photo",
            chrome(d.venue ? "Live from " + d.venue : "Live", { chip: true }) +
                '<div class="s-photo-shade"></div><div class="s-photo-text"><p class="s-eyebrow">Today in pictures</p>' +
                '<h1 class="s-photo-caption"></h1><p class="s-photo-by"></p></div><p class="s-photo-count"></p>'
        );
        let photos = d.photos;
        let current = null;
        let seen = new Set();
        function pick() {
            // the newest first, then at random (each photo once before any repeats)
            if (!current) {
                return photos[0];
            }
            let pool = photos.filter((p) => !seen.has(p.id) && p.id !== current.id);
            if (!pool.length) {
                seen = new Set();
                pool = photos.filter((p) => p.id !== current.id);
            }
            return pool.length ? pool[Math.floor(Math.random() * pool.length)] : photos[0];
        }
        function show(photo) {
            current = photo;
            seen.add(photo.id);
            const old = v.el.querySelectorAll(".s-photo-img");
            const image = document.createElement("img");
            image.className = "s-photo-img";
            image.alt = "";
            image.onload = () => image.classList.add("is-in");
            image.src = img(photo.img);
            v.el.insertBefore(image, v.el.firstChild);
            old.forEach((o) => {
                o.classList.remove("is-in");
                setTimeout(() => o.remove(), 1300);
            });
            v.q(".s-photo-caption").innerHTML = photo.caption ? lastWord(photo.caption) : em("One ILRI,", "many cultures");
            v.q(".s-photo-by").textContent = photo.by ? "Photo by " + photo.by + (photo.time ? " · " + photo.time : "") : "";
            const index = photos.findIndex((p) => p.id === photo.id) + 1;
            v.q(".s-photo-count").textContent = pad(index) + " / " + pad(photos.length);
        }
        show(pick());
        v.every(8000, () => show(pick()));
        v.update = (data) => {
            photos = data.photos;
            if (!photos.length) {
                return false; // nothing left: rebuild (empty state)
            }
            if (!photos.some((p) => p.id === current.id)) {
                show(pick()); // hidden by a manager: gone at once
            }
            return true;
        };
        return v;
    }

    // ------------------------------------------------------------ 4 photo collage
    const SLOTS = [
        [58, 76, -5], [104, 222, 4], [54, 372, -3],
        [756, 78, 5], [712, 226, -4], [760, 374, 2], [408, 378, -6],
    ];
    function sceneCollage(d) {
        const motto = d.motto || ["One ILRI,", "Many Cultures!"];
        const v = view(
            "",
            chrome(d.total === 1 ? "1 moment shared" : d.total + " moments shared") +
                '<div class="s-collage-title"><p class="s-eyebrow">Today in pictures</p><h1 class="s-head"><span>' +
                esc(motto[0] || "") + "</span><em>" + esc(motto.slice(1).join(" ")) + "</em></h1></div>"
        );
        let photos = d.photos;
        const slots = SLOTS.map(() => null); // the photo id in each slot
        function place(index, photo) {
            const old = v.el.querySelector('.s-print[data-slot="' + index + '"]');
            if (old) {
                old.classList.remove("is-in");
                setTimeout(() => old.remove(), 900);
            }
            slots[index] = photo ? photo.id : null;
            if (!photo) {
                return;
            }
            const [left, top, rot] = SLOTS[index];
            const print = document.createElement("figure");
            print.className = "s-print";
            print.dataset.slot = index;
            print.style.left = left + "px";
            print.style.top = top + "px";
            print.style.transform = "rotate(" + rot + "deg)";
            print.innerHTML = '<img src="' + esc(img(photo.img)) + '" alt=""/><figcaption>' + esc(photo.caption || photo.by) + "</figcaption>";
            v.el.appendChild(print);
            const reveal = () => requestAnimationFrame(() => print.classList.add("is-in"));
            const image = print.querySelector("img");
            image.complete ? reveal() : (image.onload = image.onerror = reveal);
        }
        const unused = () => photos.filter((p) => !slots.includes(p.id));
        photos.slice(0, SLOTS.length).forEach((p, i) => place(i, p));
        v.every(10000, () => {
            const spare = unused();
            const filled = slots.map((id, i) => (id ? i : -1)).filter((i) => i >= 0);
            if (spare.length && filled.length) {
                place(filled[Math.floor(Math.random() * filled.length)], spare[0]);
            }
        });
        v.update = (data) => {
            photos = data.photos;
            v.q(".s-label").textContent = data.total === 1 ? "1 moment shared" : data.total + " moments shared";
            slots.forEach((id, i) => {
                if (id && !photos.some((p) => p.id === id)) {
                    place(i, unused()[0] || null); // hidden: replaced at once
                }
            });
            slots.forEach((id, i) => {
                if (!id && unused().length) {
                    place(i, unused()[0]); // a newly approved photo fills an empty slot
                }
            });
            return true;
        };
        return v;
    }

    // ------------------------------------------------------------ 5 the day in numbers
    function sceneNumbers(d) {
        const v = view(
            "",
            chrome("The day in numbers") +
                '<div class="s-body"><h1 class="s-head s-numbers-head">' + em("Together", "today") + "</h1></div>" +
                '<div class="s-numbers">' +
                d.stats
                    .map(
                        (s) =>
                            '<div class="s-number' + (s.accent ? " is-accent" : "") + '" data-key="' + esc(s.key) + '">' +
                            '<p class="s-number-value">0</p><p class="s-number-word">' + esc(s.word) + "</p>" +
                            '<p class="s-number-line">' + esc(s.line) + "</p></div>"
                    )
                    .join("") +
                "</div>"
        );
        let values = d.stats.map((s) => s.value);
        v.el.querySelectorAll(".s-number-value").forEach((el, i) => countUp(el, values[i], 0));
        v.update = (data) => {
            if (data.stats.map((s) => s.key).join() !== d.stats.map((s) => s.key).join()) {
                return false;
            }
            const cells = v.el.querySelectorAll(".s-number-value");
            data.stats.forEach((s, i) => {
                if (s.value !== values[i]) {
                    countUp(cells[i], s.value, values[i]);
                }
            });
            values = data.stats.map((s) => s.value);
            return true;
        };
        return v;
    }

    // ------------------------------------------------------------ 6 thank-you wall
    function sceneThanks(d) {
        if (!d.messages.length) {
            return empty("", "Thank-you wall", em("Thank", "you"), "Send yours from your ticket page.");
        }
        const v = view(
            "",
            chrome("Thank-you wall") +
                '<div class="s-thanks-main"><div class="s-quote-mark" aria-hidden="true">“</div>' +
                '<p class="s-thanks-text"></p><p class="s-thanks-by"></p></div><div class="s-notes"></div>' +
                '<p class="s-corner">Send yours from your ticket page</p>'
        );
        let messages = d.messages;
        let index = 0;
        function draw() {
            const featured = messages[index % messages.length];
            const text = v.q(".s-thanks-text");
            text.textContent = featured.text;
            text.style.fontSize = featured.text.length > 100 ? "36px" : "44px";
            v.q(".s-thanks-by").textContent = featured.by ? "— " + featured.by : "";
            const others = [];
            for (let i = 1; i <= Math.min(3, messages.length - 1); i++) {
                others.push(messages[(index + i) % messages.length]);
            }
            v.q(".s-notes").innerHTML = others
                .map((m, i) => '<div class="s-note' + (i === 1 ? " is-dark" : "") + '"><p>' + esc(m.text) + "</p><span>" + esc(m.by ? "— " + m.by : "") + "</span></div>")
                .join("");
            v.el.dataset.shown = [featured].concat(others).map((m) => m.id).join(",");
        }
        draw();
        v.every(8000, () => {
            index = (index + 1) % messages.length;
            draw();
        });
        v.update = (data) => {
            if (!data.messages.length) {
                return false;
            }
            const ids = new Set(data.messages.map((m) => m.id));
            const gone = (v.el.dataset.shown || "").split(",").some((id) => id && !ids.has(Number(id)));
            messages = data.messages;
            index = index % messages.length;
            if (gone) {
                draw();
            }
            return true;
        };
        return v;
    }

    // ------------------------------------------------------------ 7 greetings in our languages
    function syllables(word) {
        // "Kari<em>bu</em>": the last syllable in italic maroon
        const match = String(word).match(/^(.*?[^\s]*?)([^aeiouy\s]?[aeiouy]+[^aeiouy\s]*)$/iu);
        if (!match || !match[1].trim()) {
            return esc(word);
        }
        return esc(match[1]) + "<em>" + esc(match[2]) + "</em>";
    }
    function sceneGreetings(d) {
        if (!d.greetings.length) {
            return empty("", "Greetings", em("", "Welcome"), "");
        }
        const v = view(
            "",
            chrome("Greetings") +
                '<div class="s-greet"><p class="s-eyebrow">Welcome, in one of our languages</p>' +
                '<h1 class="s-greet-word"></h1><p class="s-greet-meaning"></p>' +
                '<div class="s-greet-row">' +
                d.greetings.map((g, i) => '<span class="s-greet-pill" data-i="' + i + '">' + esc(g.word) + "</span>").join("") +
                "</div></div>"
        );
        let index = 0;
        function draw() {
            const g = d.greetings[index];
            const word = v.q(".s-greet-word");
            word.style.fontSize = "";
            word.innerHTML = syllables(g.word);
            shrinkToWidth(word, 856);
            v.q(".s-greet-meaning").innerHTML = "<b>" + esc(g.language) + "</b>" + esc(g.meaning ? " · “" + g.meaning + "”" : "");
            v.el.querySelectorAll(".s-greet-pill").forEach((p) => p.classList.toggle("is-on", Number(p.dataset.i) === index));
        }
        draw();
        v.every(5000, () => {
            index = (index + 1) % d.greetings.length;
            draw();
        });
        return v;
    }

    // ------------------------------------------------------------ 8 cultures in the room
    function sceneCultures(d) {
        const label = d.people === 1 ? "Shared by 1 colleague" : "Shared by " + d.people + " colleagues";
        const foot = '<p class="s-foot">Add yours from your ticket page · bigger names = more colleagues</p>';
        if (!d.cultures.length) {
            return view("", chrome("Cultures in the room") + '<div class="s-empty"><p class="s-eyebrow">Cultures in the room today</p><h1 class="s-head">' + em("Who's in the", "room?") + "</h1></div>" + foot);
        }
        const v = view(
            "",
            chrome(label) + '<p class="s-eyebrow s-cloud-head">Cultures in the room today</p>' +
                '<div class="s-cloud"><div class="s-cloud-inner"></div></div>' + foot
        );
        let shown = [];
        let latest = d;
        let drawnAt = 0;
        function draw(data) {
            const inner = v.q(".s-cloud-inner");
            inner.style.transform = "";
            inner.innerHTML = data.cultures
                .map((c, i) => '<span class="s-word is-' + c.size + " is-c" + (i % 4) + '">' + esc(c.name) + "</span>")
                .join("");
            shown = data.cultures.map((c) => c.name);
            v.q(".s-label").textContent = data.people === 1 ? "Shared by 1 colleague" : "Shared by " + data.people + " colleagues";
            const box = v.q(".s-cloud");
            const scale = Math.min(1, box.clientWidth / inner.scrollWidth, box.clientHeight / inner.scrollHeight);
            inner.style.transform = "scale(" + scale + ")";
            drawnAt = Date.now();
        }
        requestAnimationFrame(() => draw(d));
        v.every(15000, () => draw(latest)); // refresh every 15 s
        v.update = (data) => {
            if (!data.cultures.length) {
                return false;
            }
            latest = data;
            const names = new Set(data.cultures.map((c) => c.name));
            if (shown.some((n) => !names.has(n)) && Date.now() - drawnAt > 500) {
                draw(data); // a hidden culture disappears at once
            }
            return true;
        };
        return v;
    }

    // ------------------------------------------------------------ 9 live poll
    function sceneLivePoll(d) {
        const poll = d.poll;
        if (!poll) {
            return empty("", "Live poll", em("Quick", "question"), "The next question appears here.");
        }
        const rows = () =>
            poll.live
                ? '<div class="s-poll-rows">' +
                  poll.options
                      .map(
                          (o) =>
                              '<div class="s-poll-row" data-id="' + o.id + '"><span class="s-poll-letter">' + esc(o.letter) + "</span>" +
                              '<span class="s-poll-label">' + esc(o.label) + '</span><span class="s-poll-pct">0%</span>' +
                              '<span class="s-poll-bar"><span></span></span></div>'
                      )
                      .join("") +
                  "</div>"
                : '<p class="s-poll-soon">Results soon</p>';
        const v = view(
            "",
            chrome(poll.state === "closed" ? "Poll results" : "Live poll") +
                '<div class="s-poll-q"><p class="s-eyebrow">Quick question</p><h1 class="s-head">' + em(poll.title, poll.accent) + "</h1>" +
                '<p class="s-poll-count"></p></div>' + rows()
        );
        function fill(data) {
            const p = data.poll;
            v.q(".s-poll-count").innerHTML =
                "<b>" + p.total + "</b>" + esc((p.total === 1 ? " answer" : " answers") + (p.state === "open" ? " so far · Answer from your ticket page" : ""));
            if (!p.live) {
                return;
            }
            const top = Math.max(...p.options.map((o) => o.votes));
            p.options.forEach((o) => {
                const row = v.q('.s-poll-row[data-id="' + o.id + '"]');
                if (row) {
                    row.classList.toggle("is-leader", top > 0 && o.votes === top);
                    row.querySelector(".s-poll-pct").textContent = o.pct + "%";
                    row.querySelector(".s-poll-bar span").style.width = o.pct + "%";
                }
            });
        }
        requestAnimationFrame(() => requestAnimationFrame(() => fill(d)));
        v.update = (data) => {
            if (!data.poll || data.poll.id !== poll.id || data.poll.live !== poll.live || data.poll.state !== poll.state ||
                data.poll.options.length !== poll.options.length) {
                return false;
            }
            fill(data);
            return true;
        };
        return v;
    }

    // ------------------------------------------------------------ 10 our year together
    function sceneMilestones(d) {
        const items = d.milestones;
        const v = view(
            "",
            chrome("Our year together") +
                '<div class="s-body"><h1 class="s-head s-years-head">' + em("Our year", "together") + "</h1></div>" +
                (items.length
                    ? '<div class="s-timeline"></div><ol class="s-miles" style="grid-template-columns:repeat(' + items.length + ',1fr)">' +
                      items
                          .map(
                              (m) =>
                                  '<li class="s-mile"><span class="s-mile-month">' + esc(m.month) + '</span><span class="s-mile-dot"></span>' +
                                  '<span class="s-mile-title">' + esc(m.title) + '</span><span class="s-mile-line">' + esc(m.line) + "</span></li>"
                          )
                          .join("") +
                      "</ol>"
                    : "")
        );
        let index = 0;
        const miles = v.el.querySelectorAll(".s-mile");
        const on = () => miles.forEach((m, i) => m.classList.toggle("is-on", i === index));
        if (miles.length) {
            on();
            v.every(6000, () => {
                index = (index + 1) % miles.length;
                on();
            });
        }
        return v;
    }

    // ------------------------------------------------------------ 11 raffle prizes, up for grabs
    function scenePrizes(d) {
        const v = view(
            "",
            chrome("Raffle prizes") +
                '<div class="s-body"><h1 class="s-head s-prizes-head">' + em("Up for", "grabs") + "</h1></div>" +
                '<div class="s-countdown" hidden=""><p class="s-countdown-value"></p><p class="s-countdown-label">until the draw</p></div>' +
                '<div class="s-prize-cards"></div>'
        );
        let data = d;
        let page = 0;
        let target = 0;
        function cards() {
            const pages = Math.max(1, Math.ceil(data.prizes.length / 3));
            page = page % pages;
            v.q(".s-prize-cards").innerHTML = data.prizes
                .slice(page * 3, page * 3 + 3)
                .map(
                    (p) =>
                        '<article class="s-prize">' +
                        (p.img ? '<img class="s-prize-img" src="' + esc(img(p.img)) + '" alt=""/>' : '<div class="s-prize-ph">' + esc(String(p.name).slice(0, 1)) + "</div>") +
                        '<div class="s-prize-text"><p class="s-eyebrow">' + esc(p.label) + '</p><p class="s-prize-name">' + esc(p.name) + "</p>" +
                        (p.description ? '<p class="s-prize-desc">' + esc(p.description) + "</p>" : "") + "</div></article>"
                )
                .join("");
        }
        function clock() {
            const box = v.q(".s-countdown");
            if (!target) {
                box.hidden = true;
                return;
            }
            const left = Math.max(0, Math.round((target - Date.now()) / 1000));
            box.hidden = false;
            const h = Math.floor(left / 3600);
            v.q(".s-countdown-value").textContent =
                h >= 24 ? Math.floor(h / 24) + "d " + (h % 24) + "h"
                : (h ? h + ":" : "") + pad(Math.floor((left % 3600) / 60)) + ":" + pad(left % 60);
        }
        function sync(next) {
            data = next;
            target = data.countdown !== false && data.countdown != null ? Date.now() + data.countdown * 1000 : 0;
        }
        sync(d);
        cards();
        clock();
        v.every(1000, clock);
        v.every(6000, () => {
            if (data.prizes.length > 3) {
                page++;
                cards();
            }
        });
        v.update = (next) => {
            const changed = JSON.stringify(next.prizes) !== JSON.stringify(data.prizes);
            sync(next);
            if (changed) {
                cards();
            }
            return true;
        };
        return v;
    }

    // ------------------------------------------------------------ 12 colleague spotlight
    function sceneSpotlight(d) {
        if (!d.spotlights.length) {
            return empty("", "Colleague spotlight", em("Colleague", "spotlight"), "");
        }
        const v = view("", chrome("Colleague spotlight") + '<div class="s-spot"></div>');
        let index = 0;
        function draw() {
            const s = d.spotlights[index];
            v.q(".s-spot").innerHTML =
                '<div class="s-spot-text s-fade-in"><p class="s-eyebrow">' + esc("Long service" + (s.department ? " · " + s.department : "")) + "</p>" +
                '<h1 class="s-head s-spot-name">' + em(s.first, s.last) + "</h1>" +
                (s.quote ? '<p class="s-spot-quote">“' + esc(s.quote) + "”</p>" : "") +
                (s.years ? '<p class="s-spot-years"><b>' + s.years + "</b>" + esc(s.years === 1 ? "year at ILRI" : "years at ILRI") + "</p>" : "") +
                "</div>" +
                '<figure class="s-polaroid">' + picture(s.img, s.first + " " + s.last) + "</figure>";
        }
        draw();
        v.every(10000, () => {
            index = (index + 1) % d.spotlights.length;
            draw();
        });
        return v;
    }

    // ------------------------------------------------------------ 16 announcement
    function sceneAnnounce(a) {
        return view(
            "",
            chrome("Announcement") +
                '<div class="s-center"><h1 class="s-head s-announce-title">' + em(a.title, a.accent) + "</h1>" +
                (a.line ? '<p class="s-announce-line">' + esc(a.line) + "</p>" : "") + "</div>"
        );
    }

    // ------------------------------------------------------------ 13 winner reveal (votes, raffles)
    function sceneWinner(p, eyebrow, stats, celebrate) {
        const v = view(
            "is-win",
            '<div class="s-win-photo">' + picture(p.photo, p.name) + "</div>" + chrome("", {}) +
                '<div class="s-win"><p class="s-eyebrow">' + esc(eyebrow) + "</p>" +
                '<h1 class="s-head s-win-name">' + em(p.first || p.name, p.last) + "</h1>" +
                '<div class="s-win-rule"></div><p class="s-win-meta">' + esc("Ticket No. " + p.ticket + (p.department ? " · " + p.department : "")) + "</p>" +
                (stats.length
                    ? '<div class="s-win-stats">' +
                      stats.map((s) => '<div class="s-win-stat' + (s.prize ? " is-prize" : "") + '"><b>' + esc(s.value) + "</b><span>" + esc(s.label) + "</span></div>").join("") +
                      "</div>"
                    : "") +
                "</div>"
        );
        if (celebrate) {
            v.later(250, () => confetti(v.el));
        }
        return v;
    }

    // ------------------------------------------------------------ votes: title, finalists, places, results
    function sceneVote(v) {
        const step = v.step;
        if (step === "live" || step === "results") {
            return sceneResults(v);
        }
        if (step === "finalists") {
            return sceneMeet(v);
        }
        if (step === "spotlight") {
            return sceneNomineeSpotlight(v);
        }
        if (step === "third" || step === "second" || step === "winner") {
            if (!v.podium || !v.podium.length) {
                return empty("", "Voting", em(v.title, v.accent), "");
            }
            return scenePodium(v);
        }
        return view("", chrome("Voting") + '<div class="s-center"><p class="s-eyebrow">Voting</p><h1 class="s-head s-title-name">' + em(v.title, v.accent) + "</h1></div>");
    }

    // ------------------------------------------------------------ B meet the nominees (entrance, then a slow drift)
    // Timeline (keep in line with meet_duration() in presenter.py): headline 0-0.4 s, "nominees" drawn
    // 0.4-0.9 s, a card every 350 ms from 0.9 s, the underline once the last card is in. --lag moves the whole
    // timeline: the seconds the server says already passed, or -60 s for the finished state.
    function sceneMeet(v) {
        const list = v.finalists || [];
        if (!list.length) {
            return empty("", "Voting", em("Meet the", "nominees"), v.name);
        }
        const n = list.length;
        const rows = n <= 7 ? 1 : 2;
        const perRow = Math.ceil(n / rows);
        const gap = rows === 1 ? 22 : 14;
        const width = Math.floor(Math.min(rows === 1 ? 150 : 76, (856 - gap * (perRow - 1)) / perRow));
        const cards = list
            .map((f, i) => {
                const d = 0.9 + 0.35 * i;
                return (
                    '<div class="s-meet-card' + (width < 110 ? " is-small" : "") + '" style="--d:' + d.toFixed(2) + "s;width:" + width + 'px">' +
                    '<div class="s-meet-print' + (i % 2 ? " is-even" : "") + '">' + nomineePhoto(f, "s-portrait") + "</div>" +
                    '<p class="s-meet-name">' + em(f.first || f.name, f.last) + "</p>" +
                    '<p class="s-meet-no">No. ' + f.number + "</p></div>"
                );
            })
            .join("");
        const underline = 0.9 + 0.35 * (n - 1) + 0.5;
        const view_ = view(
            "is-meet",
            chrome("Voting") +
                '<div class="s-meet"><p class="s-eyebrow s-meet-eyebrow">' + esc(v.name) + "</p>" +
                '<h1 class="s-head s-meet-head"><span class="s-meet-roman">Meet the</span> <em class="s-meet-accent">nominees</em></h1>' +
                '<div class="s-meet-row' + (rows === 2 ? " is-two" : "") + '" style="gap:' + (rows === 2 ? "12px " : "") + gap + 'px">' + cards +
                '<span class="s-meet-line" style="--d:' + underline.toFixed(2) + 's"></span></div></div>'
        );
        let settled = false;
        function settle(data) {
            const t = data.timing || {};
            if (t.settled) {
                settled = true;
                view_.el.style.setProperty("--lag", "-60s"); // every entrance animation at its end
            } else if (!settled) {
                view_.el.style.setProperty("--lag", -(t.elapsed || 0) + "s");
            }
        }
        settle(v);
        view_.update = (data) => {
            if ((data.finalists || []).map((f) => f.id + ":" + f.photo + ":" + JSON.stringify(f.crop)).join() !==
                list.map((f) => f.id + ":" + f.photo + ":" + JSON.stringify(f.crop)).join()) {
                return false; // other nominees or photos: drawn again
            }
            if (data.timing && data.timing.settled && !settled) {
                settle(data);
            }
            return true;
        };
        return view_;
    }

    // ------------------------------------------------------------ C nominee spotlight (8 s each, or Next)
    const DWELL = 8;
    function sceneNomineeSpotlight(v) {
        const list = v.finalists || [];
        if (!list.length) {
            return empty("", "Nominee spotlight", em("Nominee", "spotlight"), v.name);
        }
        const view_ = view(
            "is-nspot",
            chrome("Nominee spotlight") +
                '<div class="s-ns-stage"></div>' +
                '<ol class="s-ns-progress">' + list.map(() => "<li><i></i></li>").join("") + "</ol>"
        );
        const stageEl = view_.q(".s-ns-stage");
        const segments = [...view_.el.querySelectorAll(".s-ns-progress li")];
        let index = -1;
        let shownNumber = 0;
        let start = 0; // performance.now() when the current nominee came up
        let lastAuto = 0;

        function progress(within) {
            segments.forEach((li, i) => {
                li.className = i < index ? "is-done" : i === index ? "is-current" : "";
                const bar = li.firstChild;
                bar.style.animation = "none";
                if (i === index) {
                    void bar.offsetWidth; // restart the fill from the right point
                    bar.style.animation = "";
                    bar.style.animationDelay = -Math.min(within, DWELL) + "s";
                }
            });
        }

        function show(i, within) {
            const p = list[i];
            const old = stageEl.querySelector(".s-ns-item:not(.is-out)");
            if (old) {
                old.classList.add("is-out");
                setTimeout(() => old.remove(), 450);
            }
            const words = String(p.blurb || "").split(/\s+/).filter(Boolean);
            const item = document.createElement("div");
            item.className = "s-ns-item";
            item.innerHTML =
                '<p class="s-ns-num" aria-hidden="true">' + pad(shownNumber || 1) + "</p>" +
                '<figure class="s-ns-print">' + nomineePhoto(p, "s-portrait") + "</figure>" +
                '<div class="s-ns-text"><p class="s-eyebrow s-ns-eyebrow">' + esc(v.name + " · Nominee " + p.number + " of " + list.length) + "</p>" +
                '<h1 class="s-head s-ns-name"><span class="s-ns-first">' + esc(p.first || p.name) + "</span>" +
                (p.last ? ' <em class="s-ns-last">' + esc(p.last) + "</em>" : "") + "</h1>" +
                (words.length
                    ? '<p class="s-ns-blurb">' + words.map((w, k) => '<span style="--w:' + (k * 0.04).toFixed(2) + 's">' + esc(w) + "</span>").join(" ") + "</p>"
                    : "") +
                (p.department ? '<p class="s-ns-dept" style="--w:' + (words.length * 0.04 + 0.2).toFixed(2) + 's">' + esc(p.department) + "</p>" : "") +
                "</div>";
            stageEl.appendChild(item);
            const num = item.querySelector(".s-ns-num");
            const from = shownNumber || 1;
            shownNumber = p.number;
            if (calm() || from === p.number) {
                num.textContent = pad(p.number);
            } else {
                const t0 = performance.now();
                const tick = (t) => {
                    const k = Math.min(1, (t - t0) / 500);
                    num.textContent = pad(Math.round(from + (p.number - from) * k));
                    if (k < 1) {
                        requestAnimationFrame(tick);
                    }
                };
                requestAnimationFrame(tick);
            }
            index = i;
            start = performance.now() - within * 1000;
            progress(within);
        }

        const t = v.timing || {};
        shownNumber = list[Math.min(t.index || 0, list.length - 1)].number;
        show(Math.min(t.index || 0, list.length - 1), t.within || 0);
        // moves on by itself every 8 s (the server's clock agrees: the presenter sees the same nominee)
        view_.every(200, () => {
            const within = (performance.now() - start) / 1000;
            if (within >= DWELL && index < list.length - 1) {
                lastAuto = performance.now();
                show(index + 1, within - DWELL);
            }
        });
        view_.update = (data) => {
            if ((data.finalists || []).map((f) => f.id + ":" + f.photo + ":" + f.blurb + ":" + JSON.stringify(f.crop)).join() !==
                list.map((f) => f.id + ":" + f.photo + ":" + f.blurb + ":" + JSON.stringify(f.crop)).join()) {
                return false;
            }
            const st = data.timing || {};
            const target = Math.min(st.index || 0, list.length - 1);
            if (target === index) {
                return true;
            }
            // just moved on by itself: an answer from before that is not a step back
            if (target === index - 1 && performance.now() - lastAuto < 3000) {
                return true;
            }
            show(target, st.within || 0);
            return true;
        };
        return view_;
    }

    // ------------------------------------------------------------ D-F podium: 3rd, then 2nd, then the winner
    function scenePodium(v) {
        const places = Math.max(v.places || 0, ...v.podium.map((p) => p.place));
        const order = [2, 1, 3].filter((n) => n <= places);
        const byPlace = Object.fromEntries(v.podium.map((p) => [p.place, p]));
        const label = v.step === "winner" ? "Winner" : v.step === "third" ? "3rd place" : "2nd place";
        const columns = order
            .map((n) => {
                const p = byPlace[n];
                if (!p) {
                    return '<div class="s-pod-col is-place-' + n + ' is-empty"></div>';
                }
                const winner = n === 1;
                return (
                    '<div class="s-pod-col is-place-' + n + (p.new ? " is-new" : "") + '">' +
                    '<div class="s-pod-photo">' + nomineePhoto(p, "s-circle") + (winner && p.new ? '<span class="s-pod-ring"></span>' : "") + "</div>" +
                    '<p class="s-pod-name">' + em(p.first || p.name, p.last) + "</p>" +
                    '<p class="s-pod-meta">' + esc("No. " + p.ticket + (p.department ? " · " + p.department : "")) + "</p>" +
                    '<div class="s-pod-base"><span class="s-pod-num">' + n + "</span>" +
                    (winner && p.pct !== false && p.votes != null ? '<span class="s-pod-stats">' + esc(p.pct + "% of " + p.votes + (p.votes === 1 ? " vote" : " votes")) + "</span>" : "") +
                    "</div></div>"
                );
            })
            .join("");
        const view_ = view(
            "is-podium",
            chrome("Voting") +
                '<div class="s-pod"><p class="s-eyebrow s-pod-eyebrow">' + esc(v.name + " · " + label) + "</p>" +
                '<div class="s-pod-row">' + columns + "</div></div>"
        );
        const key = "v" + v.id + ":" + (byPlace[1] ? byPlace[1].id : "");
        if (v.step === "winner" && byPlace[1] && byPlace[1].new && !played.has(key)) {
            played.add(key); // once per winner: a reload does not replay the confetti
            view_.later(1300, () => {
                if (!calm()) {
                    confetti(view_.el);
                }
            });
        }
        return view_;
    }

    function sceneResults(v) {
        const top = '<div class="s-body"><div class="s-results-top"><h1 class="s-head">' + em(v.title, v.accent) + '</h1><p class="s-results-count"></p></div></div>';
        const foot = '<div class="s-results-foot"><span class="s-results-left"></span><span class="s-results-updated"></span></div>';
        const label = v.presented ? "Final results" : "Voting results";
        let body;
        if (v.hidden) {
            body = '<div class="s-hidden-count"><b>0</b><span>votes so far</span><p></p></div>';
        } else if (v.rows.length) {
            body =
                '<ol class="s-results">' +
                v.rows
                    .map(
                        (r) =>
                            '<li class="s-result" data-id="' + r.id + '"><span class="s-result-rank">' + r.rank + "</span>" +
                            '<span class="s-result-photo">' + nomineePhoto(r, "s-circle") + "</span>" +
                            '<span class="s-result-name"><b>' + esc(r.name) + "</b><span>" + esc("No. " + r.ticket) + "</span></span>" +
                            '<span class="s-result-track"><span class="s-result-fill" style="width:0"></span><span class="s-result-pct"></span></span></li>'
                    )
                    .join("") +
                "</ol>";
        } else {
            body =
                '<div class="s-empty"><p class="s-head" style="font-size:44px">' +
                (v.phase === "open" ? em("Voting is", "open") : em("Voting", "closed")) + '</p><p class="s-small">' +
                esc(v.phase === "open" ? "Vote with the QR code on your ticket" : "The winner is announced soon") + "</p></div>";
        }
        const view_ = view("", chrome(label) + top + body + foot);
        let total = 0;
        function fill(data) {
            view_.q(".s-results-count").innerHTML =
                "<b>" + (data.total || 0) + "</b>" + esc((data.total === 1 ? " vote" : " votes") + (data.phase === "open" ? " so far" : ""));
            view_.q(".s-results-left").textContent =
                data.phase === "open" ? "Vote with your ticket QR" + (data.closes ? " · closes " + data.closes : "") : data.presented ? "Final results" : "Voting closed";
            view_.q(".s-results-updated").textContent = "Updated " + data.updated;
            if (data.hidden) {
                const big = view_.q(".s-hidden-count b");
                if (big && data.total !== total) {
                    countUp(big, data.total || 0, total);
                }
                const turnout = view_.q(".s-hidden-count p");
                if (turnout) {
                    turnout.textContent = data.turnout + "% of colleagues have voted · results when the winner is presented";
                }
            }
            total = data.total || 0;
            const max = Math.max(1, ...data.rows.map((r) => r.votes));
            data.rows.forEach((r) => {
                const li = view_.q('.s-result[data-id="' + r.id + '"]');
                if (li) {
                    li.classList.toggle("is-leader", r.rank === 1 && r.votes > 0);
                    li.querySelector(".s-result-rank").textContent = r.rank;
                    li.querySelector(".s-result-fill").style.width = (100 * r.votes) / max + "%";
                    li.querySelector(".s-result-pct").textContent = r.pct + "%";
                }
            });
        }
        requestAnimationFrame(() => requestAnimationFrame(() => fill(v)));
        view_.update = (data) => {
            const same = data.hidden === v.hidden && data.rows.map((r) => r.id).join() === v.rows.map((r) => r.id).join() && data.phase === v.phase;
            if (!same) {
                return false;
            }
            fill(data);
            return true;
        };
        return view_;
    }

    // ------------------------------------------------------------ long service awards
    // Every entrance runs on CSS delays shifted by --lag (the seconds already passed on the server, or -60 s
    // once settled: Next during an entrance, or a reload). Counters jump to their value when settled.
    function lagged(view_, d) {
        const apply = (data) => view_.el.style.setProperty("--lag", data.settled ? "-60s" : -(data.elapsed || 0) + "s");
        apply(d);
        return apply;
    }
    function counter(el, from, to, ms, delayMs, settled) {
        if (settled || calm()) {
            el.textContent = String(to);
            return;
        }
        el.textContent = String(from);
        setTimeout(() => {
            const t0 = performance.now();
            const tick = (t) => {
                const k = Math.min(1, (t - t0) / ms);
                el.textContent = String(Math.round(from + (to - from) * (1 - Math.pow(1 - k, 3))));
                if (k < 1) {
                    requestAnimationFrame(tick);
                }
            };
            requestAnimationFrame(tick);
        }, Math.max(0, delayMs));
    }
    const SEAL =
        '<svg class="s-ls-seal" viewBox="0 0 100 100" aria-hidden="true">' +
        '<circle class="s-ls-ring" cx="50" cy="50" r="46" pathLength="100"/>' +
        '<circle class="s-ls-ring is-inner" cx="50" cy="50" r="39" pathLength="100"/>' +
        '<text x="50" y="50" class="s-ls-star" text-anchor="middle" dominant-baseline="central">✦</text></svg>';

    function serviceTitle(d) {
        const tiers = d.tiers || [];
        return view(
            "is-ls",
            chrome("Long service") +
                '<div class="s-ls-title">' + SEAL +
                '<h1 class="s-head s-ls-title-head">Long service <em>awards</em></h1>' +
                '<p class="s-ls-title-line">Celebrating the colleagues whose years of dedication have shaped ILRI.</p>' +
                '<ol class="s-ls-strip">' +
                tiers.map((t, i) => '<li style="--d:' + (1.6 + 0.25 * i).toFixed(2) + 's"><b>' + t.years + "</b><span>years</span></li>").join("") +
                "</ol></div>"
        );
    }

    function serviceTier(d) {
        const t = d.tier;
        const v = view(
            "is-ls",
            chrome("Long service · Tier " + t.index + " of " + t.count) +
                '<p class="s-ls-big" aria-hidden="true">0</p>' +
                '<div class="s-ls-tier"><p class="s-eyebrow s-ls-in" style="--d:.1s">Long service</p>' +
                '<h1 class="s-head s-ls-tier-head s-ls-in" style="--d:.2s">' + em(t.roman, t.accent) + "</h1>" +
                (t.line ? '<p class="s-ls-tier-line s-ls-in" style="--d:.35s">' + esc(t.line) + "</p>" : "") +
                '<p class="s-ls-honoured s-ls-in" style="--d:.5s">' + esc(t.honoured + (t.honoured === 1 ? " colleague honoured" : " colleagues honoured")) + "</p></div>"
        );
        counter(v.q(".s-ls-big"), 0, t.years, 800, -1000 * (d.elapsed || 0), d.settled);
        return v;
    }

    function servicePerson(d, dark) {
        const p = d.person;
        const words = String(p.tribute || "").split(/\s+/).filter(Boolean);
        const tributeAt = 1.9;
        const label = dark ? "Long service" : (p.tier || "") + " · " + d.index + " of " + d.count;
        const behalf = p.absent ? (p.on_behalf ? "Receiving on their behalf: " + p.on_behalf : "Received on their behalf") : "";
        const v = view(
            "is-ls is-ls-person" + (dark ? " is-dark" : ""),
            (dark ? '<div class="s-ls-night"></div>' : "") +
                chrome(label) +
                '<figure class="s-ls-print">' + nomineePhoto(p, "s-portrait") +
                '<span class="s-ls-stamp"><b>' + p.years + "</b><span>years</span></span></figure>" +
                '<div class="s-ls-text"><p class="s-eyebrow s-ls-eyebrow">' + esc(dark ? "Our longest-serving colleague" : "Long service award") + "</p>" +
                '<h1 class="s-head s-ls-name"><span class="s-ls-first">' + esc(p.first || p.name) + "</span>" +
                (p.last ? ' <em class="s-ls-last">' + esc(p.last) + "</em>" : "") + (dark ? '<span class="s-ls-shimmer" aria-hidden="true"></span>' : "") + "</h1>" +
                ((p.position || p.department) ? '<p class="s-ls-role">' + esc([p.position, p.department].filter(Boolean).join(" · ")) + "</p>" : "") +
                (p.start_year
                    ? '<p class="s-ls-timeline"><span>' + p.start_year + '</span><i class="s-ls-rule"></i><span class="s-ls-end">' + p.end_year + "</span></p>"
                    : "") +
                (words.length
                    ? '<p class="s-ls-tribute">' + words.map((w, k) => '<span style="--w:' + (tributeAt + k * 0.06).toFixed(2) + 's">' + esc(w) + "</span>").join(" ") + "</p>"
                    : "") +
                (behalf ? '<p class="s-ls-behalf" style="--w:' + (tributeAt + words.length * 0.06 + 0.2).toFixed(2) + 's">' + esc(behalf) + "</p>" : "") +
                "</div>" +
                (dark || !d.count
                    ? ""
                    : '<ol class="s-ls-progress">' +
                      Array.from({ length: d.count }, (_, i) =>
                          "<li" + (i < d.index - 1 ? ' class="is-done"' : i === d.index - 1 ? ' class="is-current' + (d.dwell ? " is-timed" : "") + '" style="--dwell:' + d.dwell + "s;--at:" + -(d.elapsed || 0) + 's"' : "") + "><i></i></li>"
                      ).join("") +
                      "</ol>")
        );
        shrinkToWidth(v.q(".s-ls-name"), dark ? 470 : 480);
        const end = v.q(".s-ls-end");
        if (end) {
            counter(end, p.start_year, p.end_year, 900, 1300 - 1000 * (d.elapsed || 0), d.settled);
        }
        return v;
    }

    function serviceTogether(d) {
        const t = d.tier;
        const people = d.people || [];
        const pages = [];
        if (people.length <= 12) {
            pages.push(people);
        } else {
            for (let i = 0; i < people.length; i += 8) {
                pages.push(people.slice(i, i + 8));
            }
        }
        const v = view(
            "is-ls",
            chrome("Long service · " + t.name) +
                '<div class="s-ls-together-head"><h1 class="s-head">' + em(t.name + ",", "together") + '</h1><p class="s-eyebrow">Please join us on stage</p></div>' +
                '<div class="s-ls-grid"></div>'
        );
        const grid = v.q(".s-ls-grid");
        let page = 0;
        function draw(first) {
            grid.innerHTML = pages[page]
                .map(
                    (p, i) =>
                        '<div class="s-ls-mate" style="--d:' + ((first ? 0.4 : 0.1) + 0.15 * i).toFixed(2) + 's">' + nomineePhoto(p, "s-circle") +
                        '<p class="s-ls-mate-name">' + em(p.first || p.name, p.last) + "</p>" +
                        (p.department ? '<p class="s-ls-mate-dept">' + esc(p.department) + "</p>" : "") + "</div>"
                )
                .join("");
            grid.classList.toggle("is-paged", pages.length > 1);
            if (!first) {
                v.el.style.setProperty("--lag", "0s");
            }
        }
        draw(true);
        if (pages.length > 1) {
            v.every(8000, () => {
                page = (page + 1) % pages.length;
                draw(false);
            });
        }
        const popped = (0.4 + 0.15 * Math.min(pages[0].length, 12)) * 1000 + 300;
        if (!d.settled && popped > 1000 * (d.elapsed || 0)) {
            v.later(popped - 1000 * (d.elapsed || 0), () => {
                if (!calm()) {
                    confetti(v.el, ["#B38A45", "#D9C29A", "#E9D9B8", "#C9A35E"]); // gold and sand, no maroon
                }
            });
        }
        return v;
    }

    function serviceClosing(d) {
        const names = d.names || [];
        const size = names.length > 40 ? 13 : names.length > 20 ? 15 : 18;
        const v = view(
            "is-ls",
            chrome("Long service") +
                '<div class="s-ls-closing"><p class="s-eyebrow">Together, our honourees have given</p>' +
                '<p class="s-ls-total">0</p><p class="s-ls-total-label">years of service</p>' +
                '<p class="s-ls-names" style="font-size:' + size + 'px">' +
                names.map((n, i) => '<span style="--d:' + (2.2 + 0.08 * i).toFixed(2) + 's"' + (n.bold ? ' class="is-bold"' : "") + ">" + esc(n.name) + "</span>").join('<i aria-hidden="true"> · </i>') +
                "</p>" +
                '<p class="s-ls-thanks" style="--d:' + (2.4 + 0.08 * names.length).toFixed(2) + 's">Thank you.</p></div>'
        );
        counter(v.q(".s-ls-total"), 0, d.total || 0, 1600, 300 - 1000 * (d.elapsed || 0), d.settled);
        return v;
    }

    function sceneService(d) {
        let v;
        if (d.step === "title") {
            v = serviceTitle(d);
        } else if (d.step === "tier") {
            v = serviceTier(d);
        } else if (d.step === "honoree" || d.step === "top") {
            v = servicePerson(d, d.step === "top");
        } else if (d.step === "together") {
            v = serviceTogether(d);
        } else if (d.step === "closing") {
            v = serviceClosing(d);
        } else {
            return empty("", "Long service", em("Long service", "awards"), "");
        }
        const apply = lagged(v, d);
        const shape = (x) => JSON.stringify(Object.assign({}, x, { elapsed: 0, settled: false }));
        let shown = d;
        v.update = (data) => {
            if (shape(data) !== shape(shown)) {
                return false; // other content (absent, a photo...): drawn again
            }
            if (data.settled && !shown.settled) {
                apply(data); // Next during the entrance: straight to the final state
                v.el.querySelectorAll(".s-ls-big, .s-ls-total, .s-ls-end").forEach((el) => {
                    const to = el.classList.contains("s-ls-big") ? data.tier.years : el.classList.contains("s-ls-total") ? data.total : data.person.end_year;
                    el.textContent = String(to);
                });
            }
            shown = data;
            return true;
        };
        return v;
    }

    // ------------------------------------------------------------ 15 raffle draw
    const played = new Set(); // draw ids whose shuffle already played (once per draw)
    let busy = false; // a shuffle is playing: the next scene waits for the winner's name

    function sceneRaffle(r, animate) {
        if (r.step === "winner" && r.draw) {
            return sceneWinner(r.draw, r.name + " · Prize " + r.prize_index + " of " + r.prize_count,
                [{ value: r.draw.prize || r.prize, label: "Prize", prize: true }], !played.has("w" + r.draw.id) && (played.add("w" + r.draw.id), true));
        }
        if (r.step === "title" || !r.draw) {
            const words = String(r.prize || "").split(/\s+/);
            return view(
                "",
                chrome("Raffle draw") +
                    '<div class="s-center"><p class="s-eyebrow">' + esc(r.name + " · Prize " + r.prize_index + " of " + r.prize_count) + "</p>" +
                    '<h1 class="s-head s-title-name">' + (r.prize ? em(words.slice(0, -1).join(" "), words[words.length - 1]) : em("All prizes", "drawn")) + "</h1>" +
                    '<p class="s-title-sub">The draw is about to start</p></div>'
            );
        }
        const v = view(
            "",
            chrome("Raffle draw") +
                '<div class="s-center"><p class="s-eyebrow">' + esc(r.name + " · Prize " + r.prize_index + " of " + r.prize_count) + "</p>" +
                '<p class="s-draw-intro">And the winner is…</p><p class="s-draw-name" aria-live="assertive"></p>' +
                '<div class="s-draw-after"><p class="s-draw-ticket"></p><div class="s-divider"></div>' +
                '<p class="s-draw-hint">Please come to the stage to collect your prize</p></div></div>'
        );
        const name = v.q(".s-draw-name");
        function reveal(celebrate) {
            name.className = "s-draw-name is-winner";
            name.innerHTML = em(r.draw.first || r.draw.name, r.draw.last);
            name.style.fontSize = "";
            shrinkToWidth(name, 800);
            v.q(".s-draw-ticket").textContent = "TICKET NO. " + r.draw.ticket;
            v.q(".s-draw-after").classList.add("is-in");
            if (celebrate) {
                confetti(v.el);
            }
        }
        if (animate && !played.has(r.draw.id)) {
            played.add(r.draw.id);
            busy = true;
            (async () => {
                try {
                    if (r.draw.redraw) {
                        v.q(".s-draw-intro").textContent = "Redrawing…";
                        await sleep(1600);
                        v.q(".s-draw-intro").textContent = "And the winner is…";
                    }
                    const names = r.names.length ? r.names : [r.draw.name];
                    name.className = "s-draw-name is-shuffling";
                    const start = Date.now();
                    let i = Math.floor(Math.random() * names.length);
                    while (Date.now() - start < SHUFFLE_MS) {
                        name.textContent = names[i++ % names.length];
                        const t = (Date.now() - start) / SHUFFLE_MS;
                        await sleep(60 + 220 * t * t); // slows down towards the end
                    }
                    reveal(true);
                } finally {
                    busy = false;
                    if (waiting) {
                        const next = waiting;
                        waiting = null;
                        render(next, true);
                    }
                }
            })();
        } else {
            played.add(r.draw.id);
            reveal(false);
        }
        return v;
    }

    // ------------------------------------------------------------ the scene on screen
    const ROTATION = {
        programme: sceneProgramme,
        photos: scenePhotos,
        collage: sceneCollage,
        numbers: sceneNumbers,
        thanks: sceneThanks,
        greetings: sceneGreetings,
        cultures: sceneCultures,
        poll: sceneLivePoll,
        milestones: sceneMilestones,
        prizes: scenePrizes,
        spotlight: sceneSpotlight,
    };
    let current = null; // { id, view, json }
    let waiting = null; // data that arrived during a shuffle

    function identity(data) {
        if (data.kind === "scene") {
            return "scene:" + data.scene;
        }
        if (data.kind === "raffle") {
            const r = data.raffle;
            return "raffle:" + r.id + ":" + r.step + ":" + (r.draw ? r.draw.id : 0);
        }
        if (data.kind === "vote") {
            const v = data.vote;
            return "vote:" + v.id + ":" + v.step + ":" + (v.place ? v.place.id : "") + ":" + v.finalists.map((f) => f.id).join(",");
        }
        if (data.kind === "announce") {
            return "announce:" + JSON.stringify(data.announce);
        }
        if (data.kind === "service") {
            return "service:" + data.service.step + ":" + data.service.ref;
        }
        return data.kind === "idle" && data.waiting ? "waiting" : data.kind;
    }

    // before any presenter has started: a quiet holding screen
    function sceneWaiting(data) {
        const idle = data.idle || {};
        const line = [idle.date, idle.time, idle.venue].filter(Boolean).join(" · ");
        return empty("s-waiting", "Big screen", em("Waiting for the", "presenter…"), line);
    }

    function contentOf(data) {
        return data.kind === "scene" ? data[data.scene] : data.kind === "vote" ? data.vote : data.kind === "raffle" ? data.raffle : data.kind === "service" ? data.service : data.idle;
    }

    function build(data, animate) {
        try {
            if (data.kind === "scene" && ROTATION[data.scene]) {
                return ROTATION[data.scene](data[data.scene] || {});
            }
            if (data.kind === "vote") {
                return sceneVote(data.vote);
            }
            if (data.kind === "raffle") {
                return sceneRaffle(data.raffle, animate);
            }
            if (data.kind === "service") {
                return sceneService(data.service);
            }
            if (data.kind === "announce") {
                return sceneAnnounce(data.announce);
            }
            if (data.kind === "blank") {
                return sceneBlank();
            }
        } catch (error) {
            console.error(error); // a broken scene never leaves the screen blank
            return empty("", data.label || "", esc(data.label || ""), "");
        }
        return data.waiting ? sceneWaiting(data) : sceneIdle(data);
    }

    function swap(next, id, json, fade) {
        const old = current;
        current = { id, view: next, json };
        stage.insertBefore(next.el, ribbon);
        if (!fade) {
            next.el.classList.add("is-in");
        } else {
            requestAnimationFrame(() => requestAnimationFrame(() => next.el.classList.add("is-in")));
        }
        if (old) {
            setTimeout(() => {
                old.view.stop();
                old.view.el.remove();
            }, fade ? FADE_MS + 50 : 0);
        }
    }

    function render(data, animate) {
        stage.classList.toggle("is-calm", Boolean(data.calm)); // Calm mode: simple 300 ms fades, no movement
        drawRibbon(data);
        if (busy) {
            waiting = data; // the shuffle finishes first, then the newest state shows
            return;
        }
        const id = identity(data);
        const json = JSON.stringify(contentOf(data) || {});
        if (current && current.id === id) {
            if (json === current.json) {
                return;
            }
            current.json = json;
            if (current.view.update && current.view.update(contentOf(data)) !== false) {
                return;
            }
            swap(build(data, animate), id, json, false); // same scene, new content: redrawn in place
            return;
        }
        swap(build(data, animate), id, json, Boolean(current));
    }

    // "Voting opens in 12 min" over the rotation scenes
    let ribbonTarget = 0;
    let ribbonName = "";
    function drawRibbon(data) {
        const rotating = data.kind === "scene" || data.kind === "idle";
        if (!data.countdown || !rotating) {
            ribbonTarget = 0;
            ribbon.hidden = true;
            return;
        }
        ribbonTarget = Date.now() + data.countdown.seconds * 1000;
        ribbonName = data.countdown.name;
        tickRibbon();
    }
    function tickRibbon() {
        if (!ribbonTarget) {
            return;
        }
        const left = Math.max(0, ribbonTarget - Date.now());
        const minutes = Math.ceil(left / 60000);
        const text = left >= 60000 ? minutes + " min" : Math.ceil(left / 1000) + " s";
        ribbon.innerHTML = esc("Voting opens in ") + "<b>" + esc(text) + "</b>" + esc(" · " + ribbonName);
        ribbon.hidden = false;
    }
    setInterval(tickRibbon, 1000);

    // ------------------------------------------------------------ polling
    async function poll() {
        try {
            const response = await fetch(url, { cache: "no-store", credentials: "omit" });
            if (response.status === 403) {
                swap(empty("", "", em("This screen link was", "replaced"), "Open the big screen again from Events › Show › Big screen."), "refused", "", true);
                return; // stop polling
            }
            if (response.ok) {
                render(await response.json(), true);
            }
        } catch {
            // network hiccup at the venue: keep showing the last scene, try again
        }
        setTimeout(poll, POLL_MS);
    }

    const first = JSON.parse(stage.dataset.first);
    if (first.kind === "raffle" && first.raffle.draw) {
        played.add(first.raffle.draw.id); // reloading the page does not replay a draw or its confetti
        played.add("w" + first.raffle.draw.id);
    }
    if (first.kind === "vote" && first.vote.step === "winner" && first.vote.place) {
        played.add("v" + first.vote.id + ":" + first.vote.place.id);
    }
    render(first, false);
    setTimeout(poll, POLL_MS);
    // "Open on this computer" (the launcher): ask for full screen. Browsers allow it only after a click or
    // a key press on the page, so the first one does it; the hint stays until then.
    if (stage.dataset.fullscreen && document.documentElement.requestFullscreen) {
        const hint = document.createElement("p");
        hint.className = "c-fullscreen-hint";
        hint.textContent = "Click anywhere for full screen · Press F11 if it doesn't go full screen";
        document.body.appendChild(hint);
        const done = () => {
            hint.remove();
            window.removeEventListener("click", go);
            window.removeEventListener("keydown", go);
        };
        const go = () => {
            document.documentElement.requestFullscreen().then(done, () => {});
        };
        document.documentElement.requestFullscreen().then(done, () => {});
        window.addEventListener("click", go);
        window.addEventListener("keydown", go);
        document.addEventListener("fullscreenchange", () => document.fullscreenElement && done());
        setTimeout(() => hint.classList.add("is-quiet"), 15000);
    }

    // tests and the presenter's tooling: draw any payload
    window.ilriScreenRender = (data) => render(data, false);
}
// the bundle is loaded in <head>: start once the stage exists
if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ilriScreen);
} else {
    ilriScreen();
}
