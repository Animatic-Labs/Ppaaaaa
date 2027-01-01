(() => {
    const list = document.getElementById("letters");
    const form = document.getElementById("compose");
    if (!list) return;
    const token = document.getElementById("inbox").dataset.token;
    const stickers = window.cartoonStickers;
    const draw = root => Promise.all(Array.from(root.querySelectorAll(".letter-text"),
        target => stickers.render(target, target.textContent)));
    const post = (op, fields) => fetch(location.href, {
        method: "POST", mode: "same-origin", headers: {"X-CSRFToken": token},
        body: new URLSearchParams({op, ...fields})
    });
    const search = document.getElementById("studio-search");
    function filterDialogs() {
        const query = search.value.trim().toLowerCase().replace(/^@/, "");
        for (const link of document.querySelectorAll("#dialogs a")) {
            link.hidden = !(link.textContent + " " + (link.dataset.nick || "")).toLowerCase().includes(query);
        }
    }
    search.addEventListener("input", filterDialogs);
    let last = 0, stop, reading = false;
    const signal = active => {
        if (active && Date.now() - last < 1400 || !active && !last) return;
        last = active ? Date.now() : 0;
        post("typing", {active: active ? "1" : "0"}).catch(() => {});
    };
    if (form) {
        const input = form.querySelector("textarea");
        stickers.editor(input, input);
        const draft = input.draft;
        draft.addEventListener("input", () => {
            signal(!!input.value.trim());
            clearTimeout(stop);
            stop = setTimeout(() => signal(false), 3000);
        });
        draft.addEventListener("blur", () => signal(false));
        draft.addEventListener("keydown", event => {
            if (!event.repeat && (input.value.trim() || form.picture.files.length) && event.key === "Enter" && !event.shiftKey && !event.isComposing &&
                !matchMedia("(pointer: coarse)").matches) {
                event.preventDefault();
                form.requestSubmit(form.querySelector("button[name=op]"));
            }
        });
    }
    const nearEnd = () => list.scrollHeight - list.scrollTop - list.clientHeight < 60;
    async function read() {
        if (reading || document.hidden || !nearEnd()) return;
        const nodes = list.querySelectorAll("[data-unread]");
        if (!nodes.length) return;
        reading = true;
        try {
            const response = await post("read", {through: nodes[nodes.length - 1].dataset.id});
            if (response.status === 204) {
                nodes.forEach(node => node.removeAttribute("data-unread"));
                document.dispatchEvent(new Event("mail-read"));
            }
        } catch { /* Retry on refresh. */ }
        finally { reading = false; }
    }
    draw(list).then(() => {
        const first = list.querySelector("[data-unread]");
        if (first) list.scrollTop = first.offsetTop - list.offsetTop;
        else list.scrollTop = list.scrollHeight;
        read();
    });
    list.addEventListener("scroll", read);
    if (new URLSearchParams(location.search).has("page")) return;
    async function refresh() {
        try {
            if (document.hidden) return;
            const response = await fetch(location.href, {cache: "no-store"});
            if (response.status === 403 || response.status === 404 || response.redirected) {
                location.replace("/mail/");
                return;
            }
            if (!response.ok) return;
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            const fresh = doc.getElementById("letters");
            if (!fresh || fresh.dataset.thread !== list.dataset.thread) {
                location.replace("/mail/");
                return;
            }
            document.getElementById("typing").textContent = doc.getElementById("typing").textContent;
            const sidebar = document.getElementById("dialogs");
            const next = doc.getElementById("dialogs");
            if (sidebar.innerHTML !== next.innerHTML) sidebar.replaceChildren(...next.childNodes);
            filterDialogs();
            if (list.querySelector("details[open]") || list.contains(document.activeElement)) return;
            const ids = node => Array.from(node.querySelectorAll("article"), item => item.dataset.id).join(",");
            if (ids(list) !== ids(fresh)) {
                const end = nearEnd();
                list.replaceChildren(...fresh.childNodes);
                await draw(list);
                if (end) list.scrollTop = list.scrollHeight;
            }
            read();
        } catch { /* Keep the draft during temporary network failures. */ }
        finally { setTimeout(refresh, document.hidden ? 15000 : 2000); }
    }
    setTimeout(refresh, 2000);
})();