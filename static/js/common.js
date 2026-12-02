async function saveTestResult(testType, sessionId, payload) {
    const res = await fetch(`/api/save-test/${testType}/${sessionId}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
    });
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
