(function () {
    // The Macally MKEYE (104 keys, the keyboard sent to advisors), drawn as
    // its three blocks: main keys, navigation keys and numeric keypad.
    //
    // Each key: [code, label, report name, width, options]
    //   code     KeyboardEvent.code ("" for a gap)
    //   width    in key units (1 = a letter key); default 1
    //   options  {tall: true} spans two rows; {shown: true} is drawn for
    //            reference but not tested (see below); {alias: [...]} other
    //            codes the same physical key may send.
    //
    // Not tested, drawn greyed out: F1-F15 and Fn. In the MKEYE's default
    // (shortcut) mode the top row sends brightness, media, volume, eject and
    // app shortcuts, which macOS handles itself and a web page can't reliably
    // see; Fn is never reported to a browser on its own.
    const MAIN = [
        [["Escape", "esc", "Esc"], ["", "", "", 1],
         ["F1", "F1", "", 1, {shown: true}], ["F2", "F2", "", 1, {shown: true}], ["F3", "F3", "", 1, {shown: true}], ["F4", "F4", "", 1, {shown: true}],
         ["", "", "", 0.5],
         ["F5", "F5", "", 1, {shown: true}], ["F6", "F6", "", 1, {shown: true}], ["F7", "F7", "", 1, {shown: true}], ["F8", "F8", "", 1, {shown: true}],
         ["", "", "", 0.5],
         ["F9", "F9", "", 1, {shown: true}], ["F10", "F10", "", 1, {shown: true}], ["F11", "F11", "", 1, {shown: true}], ["F12", "F12", "", 1, {shown: true}]],
        [["Backquote", "`", "` (backtick)"], ["Digit1", "1", "1"], ["Digit2", "2", "2"], ["Digit3", "3", "3"], ["Digit4", "4", "4"],
         ["Digit5", "5", "5"], ["Digit6", "6", "6"], ["Digit7", "7", "7"], ["Digit8", "8", "8"], ["Digit9", "9", "9"],
         ["Digit0", "0", "0"], ["Minus", "-", "- (minus)"], ["Equal", "=", "= (equals)"], ["Backspace", "delete", "Delete (backspace)", 2]],
        [["Tab", "tab", "Tab", 1.5], ["KeyQ", "Q", "Q"], ["KeyW", "W", "W"], ["KeyE", "E", "E"], ["KeyR", "R", "R"], ["KeyT", "T", "T"],
         ["KeyY", "Y", "Y"], ["KeyU", "U", "U"], ["KeyI", "I", "I"], ["KeyO", "O", "O"], ["KeyP", "P", "P"],
         ["BracketLeft", "[", "["], ["BracketRight", "]", "]"], ["Backslash", "\\", "\\ (backslash)", 1.5]],
        [["CapsLock", "caps lock", "Caps Lock", 1.75], ["KeyA", "A", "A"], ["KeyS", "S", "S"], ["KeyD", "D", "D"], ["KeyF", "F", "F"],
         ["KeyG", "G", "G"], ["KeyH", "H", "H"], ["KeyJ", "J", "J"], ["KeyK", "K", "K"], ["KeyL", "L", "L"],
         ["Semicolon", ";", "; (semicolon)"], ["Quote", "'", "' (quote)"], ["Enter", "return", "Return", 2.25]],
        [["ShiftLeft", "shift", "Left Shift", 2.25], ["KeyZ", "Z", "Z"], ["KeyX", "X", "X"], ["KeyC", "C", "C"], ["KeyV", "V", "V"],
         ["KeyB", "B", "B"], ["KeyN", "N", "N"], ["KeyM", "M", "M"], ["Comma", ",", ", (comma)"], ["Period", ".", ". (period)"],
         ["Slash", "/", "/ (slash)"], ["ShiftRight", "shift", "Right Shift", 2.75]],
        [["ControlLeft", "control", "Left Control", 1.25], ["AltLeft", "option", "Left Option", 1.25], ["MetaLeft", "command", "Left Command", 1.25],
         ["Space", "", "Space bar", 6.25],
         ["MetaRight", "command", "Right Command", 1.25], ["AltRight", "option", "Right Option", 1.25], ["ControlRight", "control", "Right Control", 1.25],
         ["Fn", "Fn", "", 1.25, {shown: true}]],
    ];
    const NAV = [
        [["F13", "F13", "", 1, {shown: true}], ["F14", "F14", "", 1, {shown: true}], ["F15", "F15", "", 1, {shown: true}]],
        // PrtScn reaches macOS as F13 (Apple keyboards have no Print Screen
        // key); Windows and some browsers report PrintScreen.
        [["PrintScreen", "PrtScn", "PrtScn", 1, {alias: ["F13"]}], ["Home", "home", "Home"], ["PageUp", "page up", "Page Up"]],
        [["Delete", "del \u2326", "Forward Delete"], ["End", "end", "End"], ["PageDown", "page down", "Page Down"]],
        [["", "", "", 3]],
        [["", "", "", 1], ["ArrowUp", "\u2191", "Up Arrow"], ["", "", "", 1]],
        [["ArrowLeft", "\u2190", "Left Arrow"], ["ArrowDown", "\u2193", "Down Arrow"], ["ArrowRight", "\u2192", "Right Arrow"]],
    ];
    const KEYPAD = [
        [["", "", "", 4]],
        // The top-left key says "num lock / clear"; Mac browsers report it
        // as NumLock (NumpadClear in some).
        [["NumLock", "clear", "Keypad Clear (Num Lock)", 1, {alias: ["NumpadClear"]}], ["NumpadDivide", "/", "Keypad /"],
         ["NumpadMultiply", "*", "Keypad *"], ["NumpadSubtract", "-", "Keypad -"]],
        [["Numpad7", "7", "Keypad 7"], ["Numpad8", "8", "Keypad 8"], ["Numpad9", "9", "Keypad 9"], ["NumpadAdd", "+", "Keypad +", 1, {tall: true}]],
        [["Numpad4", "4", "Keypad 4"], ["Numpad5", "5", "Keypad 5"], ["Numpad6", "6", "Keypad 6"]],
        [["Numpad1", "1", "Keypad 1"], ["Numpad2", "2", "Keypad 2"], ["Numpad3", "3", "Keypad 3"], ["NumpadEnter", "enter", "Keypad Enter", 1, {tall: true}]],
        [["Numpad0", "0", "Keypad 0", 2], ["NumpadDecimal", ".", "Keypad ."]],
    ];
    const LAYOUT_NAME = "Macally MKEYE";

    const layoutEl = document.getElementById("keyboardLayout");
    const keyElements = {};   // code -> element
    const aliasOf = {};       // extra code -> code
    const tested = [];        // [code, report name] of every tested key

    function drawBlock(rows, cls) {
        const block = document.createElement("div");
        block.className = "kb-block " + cls;
        rows.forEach((row) => {
            row.forEach(([code, label, name, width = 1, opts = {}]) => {
                const el = document.createElement("div");
                el.style.gridColumn = `span ${Math.round(width * 4)}`;
                if (opts.tall) el.style.gridRow = "span 2";
                if (!code) {
                    el.className = "kb-gap";
                } else {
                    el.className = "kb-key" + (opts.shown ? " kb-shown" : "");
                    el.textContent = label;
                    if (opts.shown) {
                        el.title = "Not tested: sends a shortcut or is invisible to the browser";
                    } else {
                        el.dataset.code = code;
                        keyElements[code] = el;
                        tested.push([code, name]);
                        (opts.alias || []).forEach((a) => { aliasOf[a] = code; });
                    }
                }
                block.appendChild(el);
            });
        });
        layoutEl.appendChild(block);
    }
    drawBlock(MAIN, "kb-main");
    drawBlock(NAV, "kb-nav");
    drawBlock(KEYPAD, "kb-pad");

    const totalKeys = tested.length;
    const pressed = new Set();
    const progressText = document.getElementById("progressText");
    const continueBtn = document.getElementById("continueBtn");

    function updateProgress() {
        const percent = Math.round((pressed.size / totalKeys) * 100);
        progressText.textContent = `${percent}% of layout tested (${pressed.size} of ${totalKeys} keys)`;
    }
    updateProgress();

    window.addEventListener("keydown", (e) => {
        // Typing in the explanation box is not a keyboard-test keypress.
        const tag = e.target.tagName;
        if (tag === "TEXTAREA" || tag === "INPUT") return;

        const code = keyElements[e.code] ? e.code : aliasOf[e.code];
        // A real F13 key is drawn but not tested; only alias it to PrtScn.
        const el = code && keyElements[code];
        if (el) {
            // Stop the browser's own action for tracked keys: Enter would
            // "click" a focused button, Space/Tab/arrows/Page keys would
            // scroll the page or move focus.
            e.preventDefault();
            el.classList.add("pressed");
            pressed.add(code);
            updateProgress();
        }
    });

    continueBtn.addEventListener("click", async () => {
        const percentTested = Math.round((pressed.size / totalKeys) * 100);
        const incompleteReason = document.getElementById("incompleteReasonInput").value.trim();
        const incompleteError = document.getElementById("keyboardIncompleteError");
        if (percentTested < 100 && !incompleteReason) {
            incompleteError.style.display = "block";
            return;
        }
        incompleteError.style.display = "none";

        continueBtn.disabled = true;
        continueBtn.textContent = "Saving...";
        try {
            const payload = {
                layout: LAYOUT_NAME,
                keys_pressed: Array.from(pressed),
                keys_total: totalKeys,
                percent_tested: percentTested,
                missing_keys: tested.filter(([code]) => !pressed.has(code)).map(([, name]) => name),
                incomplete_reason: percentTested < 100 ? incompleteReason : null,
            };
            const result = await saveTestResult("keyboard", window.SESSION_ID, payload);
            window.location.href = result.next_url;
        } catch (err) {
            alert("Could not save keyboard test result: " + err.message);
            continueBtn.disabled = false;
            continueBtn.textContent = "Continue to Headset Test";
        }
    });
})();
