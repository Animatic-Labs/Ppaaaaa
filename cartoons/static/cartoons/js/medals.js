"use strict";

for (const form of document.querySelectorAll(".medal-action[data-confirm]")) {
    form.querySelector("button").disabled = false;
    form.addEventListener("submit", event => {
        if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
}

for (const row of document.querySelectorAll(".medal-row")) {
    const toggle = row.nextElementSibling;
    const label = toggle.textContent;
    const layout = () => {
        const count = Math.max(1, Math.floor((row.clientWidth + 4) / 40));
        toggle.hidden = row.children.length <= count;
        const expanded = toggle.getAttribute("aria-expanded") === "true";
        Array.from(row.children).forEach((item, index) => {
            item.hidden = !expanded && index >= count;
        });
    };
    toggle.addEventListener("click", () => {
        const expand = toggle.getAttribute("aria-expanded") !== "true";
        toggle.setAttribute("aria-expanded", String(expand));
        toggle.textContent = expand ? "Свернуть" : label;
        layout();
    });
    layout();
    new ResizeObserver(layout).observe(row);
    for (const button of row.querySelectorAll(".medal-icon")) {
        new bootstrap.Popover(button, {
            container: "body",
            trigger: "hover focus",
            placement: "top",
            html: true,
            content: () => button.nextElementSibling.content.firstElementChild.cloneNode(true)
        });
    }
}
