// Every same-site POST/PUT/PATCH/DELETE made with fetch() carries the CSRF
// token from <meta name="csrf-token"> (see csrf.py). Requests to other
// sites are left alone.
(function () {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (!meta || !window.fetch) return;
    const send = window.fetch.bind(window);
    window.fetch = function (input, init) {
        init = init || {};
        const isRequest = typeof Request !== "undefined" && input instanceof Request;
        const method = (init.method || (isRequest ? input.method : "GET")).toUpperCase();
        const url = new URL(isRequest ? input.url : String(input), window.location.href);
        if (url.origin === window.location.origin && !["GET", "HEAD", "OPTIONS"].includes(method)) {
            const headers = new Headers(init.headers || (isRequest ? input.headers : undefined));
            headers.set("X-CSRF-Token", meta.content);
            init = Object.assign({}, init, { headers: headers });
        }
        return send(input, init);
    };
})();

async function saveTestResult(testType, sessionId, payload) {
    const res = await fetch(`/api/save-test/${testType}/${sessionId}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
    });
    if (res.status === 409) {
        // Already finished (e.g. reached again with Back): show the result.
        window.location.href = `/result/${sessionId}`;
        return new Promise(() => {});
    }
    if (!res.ok) {
        throw new Error(`Failed to save ${testType} result (HTTP ${res.status})`);
    }
    return res.json();
}

// Top menus (Home, IT Workspace): the title is a link to its page; the menu
// opens on hover (CSS) or with the arrow button (touch, keyboard). Clicking
// outside or pressing Escape closes it.
function closeMenus(except) {
    document.querySelectorAll(".nav-menu.open").forEach((menu) => {
        if (menu === except) return;
        menu.classList.remove("open");
        menu.querySelector(".nav-menu-toggle").setAttribute("aria-expanded", "false");
    });
}
document.querySelectorAll(".nav-menu-toggle").forEach((btn) => {
    btn.addEventListener("click", () => {
        const menu = btn.closest(".nav-menu");
        closeMenus(menu);
        const open = menu.classList.toggle("open");
        btn.setAttribute("aria-expanded", String(open));
    });
});
document.addEventListener("click", (e) => {
    if (!e.target.closest(".nav-menu")) closeMenus();
});
document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const open = document.querySelector(".nav-menu.open");
    closeMenus();
    if (open) open.querySelector(".nav-menu-toggle").focus();
});
