// Tutorials assistant chat panel (see chatbot.py).
// The answer is streamed from the server as NDJSON events:
//   {"type":"sources","sources":[{title, section, url}], "ready_made":true?}
//       (sent again, empty, after a refusal: the last one received counts)
//   {"type":"delta","text":"..."}      (many)
//   {"type":"done"} | {"type":"error","error":"..."}
// When others are being answered first, the server replies 202 instead:
//   {"waiting":true, ticket, position, wait_seconds, check_seconds}
// and the page asks again with the ticket until it is its turn.
// Answers are never inserted as HTML (OWASP LLM05): the small Markdown
// subset the model uses (**bold**, `code`, bullets) is turned into DOM
// nodes whose text is always set as plain text.
(function () {
    const form = document.getElementById("assistantForm");
    if (!form) return;
    const log = document.getElementById("assistantLog");
    const input = document.getElementById("assistantQuestion");
    const send = document.getElementById("assistantSend");
    const clear = document.getElementById("assistantClear");
    const HISTORY_MESSAGES = 4; // last 2 turns, matches chatbot.py
    let history = [];

    function bubble(who) {
        const el = document.createElement("div");
        el.className = "assistant-msg " + who;
        log.appendChild(el);
        log.hidden = false;
        if (clear) clear.hidden = false;
        return el;
    }

    function scrollToEnd() {
        log.scrollTop = log.scrollHeight;
    }

    // Render **bold**, `code` and "* " / "- " bullets safely.
    function render(el, text) {
        el.replaceChildren();
        text.split("\n").forEach((rawLine, i) => {
            if (i) el.append("\n");
            const line = rawLine.replace(/^(\s*)[*-]\s+/, "$1• ");
            const pattern = /\*\*(.+?)\*\*|`([^`]+)`/g;
            let last = 0;
            let m;
            while ((m = pattern.exec(line))) {
                if (m.index > last) el.append(line.slice(last, m.index));
                const node = document.createElement(m[1] !== undefined ? "strong" : "code");
                node.textContent = m[1] !== undefined ? m[1] : m[2];
                el.append(node);
                last = pattern.lastIndex;
            }
            if (last < line.length) el.append(line.slice(last));
        });
    }

    function addSources(el, sources) {
        if (!sources || !sources.length) return;
        const wrap = document.createElement("div");
        wrap.className = "assistant-sources";
        const label = document.createElement("span");
        label.className = "muted";
        label.textContent = "Sources:";
        wrap.appendChild(label);
        sources.forEach((s) => {
            const chip = document.createElement(s.url ? "a" : "span");
            chip.className = "assistant-chip";
            chip.textContent = s.section ? s.title + " → " + s.section : s.title;
            if (s.url) {
                chip.href = s.url;
                chip.title = "Download the source document";
            }
            wrap.appendChild(chip);
        });
        el.appendChild(wrap);
    }

    function waiting(el, text) {
        const status = document.createElement("span");
        status.className = "waiting-indicator";
        const spinner = document.createElement("span");
        spinner.className = "spinner";
        const statusText = document.createElement("span");
        statusText.textContent = text;
        status.append(spinner, statusText);
        el.replaceChildren(status);
        return statusText;
    }

    // Yields parsed NDJSON events from a fetch Response as they arrive.
    async function* events(res) {
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = "";
        for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let nl;
            while ((nl = buffer.indexOf("\n")) >= 0) {
                const line = buffer.slice(0, nl).trim();
                buffer = buffer.slice(nl + 1);
                if (line) yield JSON.parse(line);
            }
        }
        if (buffer.trim()) yield JSON.parse(buffer);
    }

    function placeText(place) {
        const minutes = Math.max(1, Math.round(place.wait_seconds / 60));
        const about = `about ${minutes} minute${minutes === 1 ? "" : "s"}`;
        return place.position === 1
            ? `You're next in line (${about}).`
            : `You're number ${place.position} in line (${about}).`;
    }

    // Sends the question, waiting in line if needed. Returns the final
    // response, or null if the person left the line.
    async function sendQuestion(question, answer, statusText) {
        const setStatus = (text) => {
            if (statusText.textContent !== text) statusText.textContent = text;
        };
        const past = history.slice(-HISTORY_MESSAGES);
        let ticket = null;
        let leave = null;
        let left = false;
        let wake = null;
        let failures = 0;
        for (;;) {
            let res = null;
            const slow = setTimeout(() => {
                setStatus("Writing the answer (the local model can take up to half a minute)...");
            }, 6000);
            try {
                res = await fetch(form.dataset.endpoint || "/tutorials/assistant", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ question, history: past, ticket }),
                });
            } catch (err) {
                // A brief connection drop shouldn't cost someone their place.
                if (!ticket || ++failures > 3) throw err;
            } finally {
                clearTimeout(slow);
            }
            if (left) {
                if (res && res.body) res.body.cancel();
                return null;
            }
            let pause = 3;
            if (res) {
                if (res.status !== 202) {
                    if (leave) leave.remove();
                    return res;
                }
                failures = 0;
                const place = await res.json();
                ticket = place.ticket;
                pause = place.check_seconds;
                setStatus(placeText(place));
                if (!leave) {
                    leave = document.createElement("button");
                    leave.type = "button";
                    leave.className = "btn secondary small-btn assistant-leave";
                    leave.textContent = "Leave the line";
                    leave.addEventListener("click", () => {
                        left = true;
                        leave.disabled = true;
                        if (wake) wake();
                    });
                    answer.appendChild(leave);
                    scrollToEnd();
                }
            }
            await new Promise((resolve) => {
                wake = resolve;
                setTimeout(resolve, pause * 1000);
            });
            wake = null;
            if (left) return null;
        }
    }

    async function ask(question) {
        bubble("user").textContent = question;
        const answer = bubble("bot");
        const statusText = waiting(answer, "Searching the guides...");
        scrollToEnd();
        let text = "";
        let sources = [];
        let readyMade = false;
        let failed = null;
        try {
            const res = await sendQuestion(question, answer, statusText);
            if (!res) {
                answer.textContent = "You left the line. Ask again whenever you're ready.";
                return;
            }
            const type = res.headers.get("Content-Type") || "";
            if (!res.ok || !type.includes("ndjson")) {
                const data = await res.json().catch(() => ({}));
                failed = data.error || "The assistant is not available right now.";
            } else {
                const body = document.createElement("div");
                for await (const ev of events(res)) {
                    if (ev.type === "sources") {
                        sources = ev.sources || [];
                        readyMade = Boolean(ev.ready_made);
                        statusText.textContent = "Writing the answer...";
                    } else if (ev.type === "delta") {
                        if (!text) answer.replaceChildren(body);
                        text += ev.text;
                        render(body, text);
                        scrollToEnd();
                    } else if (ev.type === "error") {
                        failed = ev.error;
                    }
                }
            }
        } catch (err) {
            failed = "Connection error. Please try again.";
        }
        if (failed && !text) {
            answer.classList.add("error-msg");
            answer.textContent = failed;
        } else {
            if (failed) {
                const note = document.createElement("div");
                note.className = "error-msg";
                note.textContent = failed;
                answer.appendChild(note);
            }
            if (readyMade) {
                const note = document.createElement("span");
                note.className = "assistant-ready-note";
                note.textContent = "Ready-made answer from IT";
                answer.prepend(note);
            }
            addSources(answer, sources);
            history.push({ role: "user", content: question }, { role: "assistant", content: text });
            history = history.slice(-HISTORY_MESSAGES);
        }
        scrollToEnd();
    }

    log.hidden = true;

    async function submit(question) {
        if (!question || input.disabled) return;
        input.value = "";
        filterCommon();
        input.disabled = send.disabled = true;
        commonButtons.forEach((b) => { b.disabled = true; });
        try {
            await ask(question);
        } finally {
            input.disabled = send.disabled = false;
            commonButtons.forEach((b) => { b.disabled = false; });
            input.focus();
        }
    }

    form.addEventListener("submit", (e) => {
        e.preventDefault();
        return submit(input.value.trim());
    });

    // Common questions: a click asks it. While typing, only the ones that
    // share a word with the text stay; the person decides, never the page.
    const common = document.getElementById("assistantCommon");
    const commonButtons = common ? Array.from(common.querySelectorAll("button")) : [];
    const FILLER = new Set(["what", "when", "where", "which", "that", "this", "with", "from", "have", "does", "should", "could", "would", "your", "need", "want", "about", "into", "please", "computer"]);
    function wordsOf(text) {
        return text.toLowerCase().replace(/wi-fi/g, "wifi").split(/[^a-z0-9]+/)
            .filter((w) => w.length > 2 && !FILLER.has(w) && !["how", "the", "can", "and", "for", "mac"].includes(w));
    }
    function filterCommon() {
        const typed = wordsOf(input.value);
        const matches = commonButtons.map((b) => {
            const words = wordsOf(b.textContent);
            return typed.some((t) => words.some((w) => w.startsWith(t) || (w.length > 3 && t.startsWith(w))));
        });
        const any = matches.some(Boolean);
        commonButtons.forEach((b, i) => { b.hidden = any && !matches[i]; });
    }
    commonButtons.forEach((b) => b.addEventListener("click", () => submit(b.textContent.trim())));
    input.addEventListener("input", filterCommon);

    if (clear) {
        clear.addEventListener("click", () => {
            history = [];
            log.replaceChildren();
            log.hidden = true;
            clear.hidden = true;
            input.focus();
        });
    }
})();
