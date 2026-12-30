(() => {
    "use strict";
    const share = document.getElementById("share");
    const confirmation = document.getElementById("confirm-share");
    function confirmVisit() {
        if (document.visibilityState !== "visible") return;
        document.removeEventListener("visibilitychange", confirmVisit);
        fetch(confirmation.action, {
            method: "POST",
            mode: "same-origin",
            body: new FormData(confirmation),
        }).catch(() => {});
    }
    if (confirmation) {
        document.addEventListener("visibilitychange", confirmVisit);
        confirmVisit();
    }
    const {url, stickers} = (share || document.getElementById("mail")).dataset;
    const origin = new URL(url).origin;
    if (share) {
        const status = share.querySelector("[role=status]");
        document.getElementById("copy-link").onclick = async () => {
            try {
                await navigator.clipboard.writeText(url);
                status.textContent = "Ссылка скопирована";
                setTimeout(() => status.textContent = "", 2400);
            } catch {
                window.prompt("Скопируйте ссылку", url);
            }
        };
        if (navigator.share) {
            const native = document.getElementById("native-share");
            native.hidden = false;
            native.onclick = async () => {
                try {
                    await navigator.share({url, title: document.title});
                } catch (error) {
                    if (error.name !== "AbortError") window.prompt("Скопируйте ссылку", url);
                }
            };
        }
    }

    async function load(params) {
        const response = await fetch(stickers + "?" + new URLSearchParams(params));
        if (!response.ok) throw new Error("Не удалось загрузить мульты");
        return (await response.json()).items;
    }

    const pending = new Map();
    function lookup(id) {
        if (!pending.size) queueMicrotask(() => {
            const entries = Array.from(pending);
            pending.clear();
            while (entries.length) {
                const batch = entries.splice(0, 24);
                load({ids: batch.map(([key]) => key).join(",")})
                    .catch(() => [])
                    .then(rows => batch.forEach(([key, task]) =>
                        task.resolve(rows.find(row => String(row.id) === key))));
            }
        });
        if (!pending.has(id)) {
            const task = {};
            task.promise = new Promise(resolve => task.resolve = resolve);
            pending.set(id, task);
        }
        return pending.get(id).promise;
    }

    function image(row, height) {
        const img = document.createElement("img");
        img.alt = img.title = row.title || "Мульт " + row.id;
        img.loading = "lazy";
        img.height = height;
        img.style.cssText = "max-width:100%;object-fit:contain;border-radius:6px;vertical-align:middle";
        img.src = row.src;
        return img;
    }

    async function render(target, text) {
        target.dataset.raw = text;
        target.textContent = text;
        const links = [];
        const pattern = /(?:^|(?<=[\s(]))(?:https?:\/\/[^/\s]+)?\/cartoon\/([1-9]\d{0,17})\/?(?=$|[\s.,!?)…])/gi;
        for (const match of text.matchAll(pattern)) {
            let parsed;
            try { parsed = new URL(match[0], location.href); } catch { continue; }
            if (![origin, location.origin].includes(parsed.origin) || parsed.username || parsed.password) continue;
            links.push({match, result: lookup(match[1])});
            if (links.length === 5) break;
        }
        if (!links.length) return;
        const rows = await Promise.all(links.map(link => link.result));
        if (target.dataset.raw !== text || target.textContent !== text) return;
        const fragment = document.createDocumentFragment();
        let start = 0;
        links.forEach(({match}, i) => {
            const row = rows[i];
            if (!row) return;
            fragment.append(text.slice(start, match.index));
            const a = document.createElement("a");
            a.href = row.url;
            const img = image(row, text.trim() === match[0] ? 160 : 48);
            img.dataset.link = match[0];
            img.onerror = () => a.textContent = match[0];
            a.append(img);
            fragment.append(a);
            start = match.index + match[0].length;
        });
        fragment.append(text.slice(start));
        target.replaceChildren(fragment);
        const toggle = target.nextElementSibling?.querySelector(".comment-expand-btn");
        if (toggle && !target.classList.contains("expanded")) {
            toggle.classList.toggle("d-none", target.scrollHeight <= target.clientHeight + 2);
        }
    }

    function button(label, action) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-sm btn-outline-secondary me-1 my-1";
        btn.textContent = label;
        btn.onclick = action;
        return btn;
    }

    function editor(input, anchor = input.parentElement) {
        const preview = document.createElement("div");
        preview.style.cssText = "white-space:pre-wrap;overflow-wrap:anywhere";
        const panel = document.createElement("div");
        const grid = document.createElement("div");
        grid.style.cssText = "max-height:210px;overflow:auto";
        panel.hidden = true;
        let timer, revision = 0;
        if (anchor !== input) input.addEventListener("input", () => {
            clearTimeout(timer);
            preview.replaceChildren();
            if (input.value.includes("/cartoon/")) {
                timer = setTimeout(() => render(preview, input.value), 220);
            }
        });
        async function show(group, before = "") {
            const current = ++revision;
            grid.textContent = "Загрузка...";
            try {
                const rows = await load({group, before});
                if (revision !== current) return;
                grid.textContent = rows.length ? "" : "Мультов пока нет";
                for (const row of rows) {
                    const pick = button("", () => {
                        const left = input.value.slice(0, input.selectionStart);
                        const insert = (/\S$/.test(left) ? " " : "") + origin + row.url + " ";
                        if (left.length + insert.length + input.value.length - input.selectionEnd > input.maxLength) {
                            grid.textContent = "Ссылка не помещается в поле";
                            return;
                        }
                        input.setRangeText(insert, input.selectionStart, input.selectionEnd, "end");
                        input.dispatchEvent(new Event("input"));
                        input.focus();
                        panel.hidden = true;
                    });
                    pick.append(image(row, 48));
                    grid.append(pick);
                }
                if (rows.length === 24) grid.append(button("Дальше", () => show(group, rows.at(-1).id)));
            } catch {
                if (revision === current) grid.textContent = "Не удалось загрузить мульты";
            }
        }
        panel.append(button("Мои", () => show("mine")), button("Понравившиеся", () => show("liked")), grid);
        const open = button("Вставить мульт", () => {
            panel.hidden = !panel.hidden;
            if (!panel.hidden) show("mine");
        });
        anchor.after(open, panel);
        if (anchor !== input) panel.after(preview);
    }

    window.cartoonStickers = {render, editor, init(root) {
        const target = root.querySelector(".comment-text-clamp");
        if (!target.querySelector("em")) render(target, target.textContent);
        root.querySelectorAll("textarea").forEach(input => editor(input));
    }};
    const main = document.getElementById("comment-text");
    if (main) editor(main);
})();
