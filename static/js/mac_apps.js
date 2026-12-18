// Apps Version Control: "Deployed by" is required for a version that is rolled
// out (status Deployed, or a Deployed on date in the add/edit form). The server
// checks the same rule; this only marks the field required as the form changes.
(function () {
    document.querySelectorAll("input[data-deployed-by]").forEach((input) => {
        const form = input.form;
        const status = form.querySelector('select[name="status"], select[name="first_status"]');
        const date = form.querySelector('input[name="deployed_date"]');
        const hint = input.closest("label").querySelector(".needs-by-hint");
        function update() {
            const st = status ? status.value : input.dataset.status;
            const need = st === "Deployed" || Boolean(date && date.value);
            input.required = need;
            if (hint) hint.textContent = need ? "(required)" : "(required once deployed)";
            input.placeholder = need ? "Required: who rolled it out" : "Who rolled it out";
        }
        if (status) status.addEventListener("change", update);
        if (date) date.addEventListener("input", update);
        update();
    });

    // Status drop-down in the versions table: changing it saves at once. Going to
    // Deployed without a name asks for it first.
    document.querySelectorAll("select[data-deployed-by-now]").forEach((select) => {
        let previous = select.value;
        select.addEventListener("change", () => {
            if (select.value === "Deployed" && !select.dataset.deployedByNow) {
                const who = (window.prompt(`Who deployed version ${select.dataset.version}?`) || "").trim();
                if (!who) { select.value = previous; return; }
                const field = document.createElement("input");
                field.type = "hidden"; field.name = "deployed_by"; field.value = who.slice(0, 200);
                select.form.appendChild(field);
            }
            previous = select.value;
            select.form.submit();
        });
    });

    // Category drop-down: "Other" shows a box for typing a new category.
    document.querySelectorAll("select[data-category]").forEach((select) => {
        const other = select.parentElement.querySelector(".category-other");
        function update() {
            const on = select.value === "__other__";
            other.hidden = !on;
            other.required = on;
            if (on && document.activeElement === select) other.focus();
        }
        select.addEventListener("change", update);
        update();
    });
})();
