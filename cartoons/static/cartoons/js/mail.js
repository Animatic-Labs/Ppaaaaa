(() => {
    const byId = id => document.getElementById(id);
    const mail = byId("mail");
    const page = new URL(location.href);
    const peer = page.searchParams.get("peer");
    const past = page.searchParams.has("before");
    const token = byId("inbox").dataset.token;

    function search(id) {
        const input = byId(id);
        if (!input) return;
        const results = byId(id + "-results");
        let timer;
        let version = 0;
        input.addEventListener("input", () => {
            const current = ++version;
            results.replaceChildren();
            clearTimeout(timer);
            if (!input.value.trim()) return;
            timer = setTimeout(async () => {
                const params = new URLSearchParams({q: input.value});
                try {
                    const response = await fetch(mail.dataset.find + "?" + params, {mode: "same-origin"});
                    const data = await response.json();
                    if (current !== version) return;
                    if (!data.items.length) results.textContent = "Ничего не найдено";
                    for (const [pk, title] of data.items) {
                        const option = document.createElement("a");
                        option.className = "list-group-item list-group-item-action text-break";
                        option.textContent = "@" + title;
                        option.href = "?peer=" + pk;
                        results.append(option);
                    }
                } catch {
                    if (current === version) results.textContent = "Ошибка поиска";
                }
            }, 250);
        });
    }
    search("peer");
    const stickers = window.cartoonStickers;
    const input = byId("compose")?.querySelector("textarea");
    if (input) {
        const draft = document.createElement("div");
        draft.id = "draft";
        draft.className = "form-control";
        draft.setAttribute("contenteditable", "plaintext-only");
        draft.setAttribute("role", "textbox");
        draft.setAttribute("aria-multiline", "true");
        draft.setAttribute("aria-label", "Сообщение");
        input.before(draft);
        input.hidden = true;
        stickers.editor(input, input);

        // Keep plain links in the form and translate selection offsets through images.
        function plain(root) {
            const copy = root.cloneNode(true);
            copy.querySelectorAll("img").forEach(img => img.replaceWith(img.dataset.link));
            copy.querySelectorAll("br").forEach(br => br.replaceWith("\n"));
            return copy.textContent;
        }
        function remember() {
            const selection = getSelection();
            if (!selection.rangeCount) return;
            const range = selection.getRangeAt(0);
            if (!draft.contains(range.commonAncestorContainer)) return;
            const before = document.createRange();
            before.selectNodeContents(draft);
            before.setEnd(range.startContainer, range.startOffset);
            const start = plain(before.cloneContents()).length;
            input.setSelectionRange(start, start + plain(range.cloneContents()).length);
        }
        document.addEventListener("selectionchange", remember);
        function position(offset) {
            for (const node of draft.childNodes) {
                const length = node.dataset?.link?.length ?? node.length;
                if (offset <= length) {
                    if (node.nodeType === Node.TEXT_NODE) return [node, offset];
                    return [draft, Array.from(draft.childNodes).indexOf(node) + Number(offset > 0)];
                }
                offset -= length;
            }
            return [draft, draft.childNodes.length];
        }
        let revision = 0;
        async function paint() {
            const current = ++revision;
            const temp = document.createElement("div");
            await stickers.render(temp, input.value);
            if (current !== revision) return;
            for (const link of temp.querySelectorAll("a")) {
                const img = link.firstChild;
                img.draggable = false;
                img.onerror = () => img.replaceWith(img.dataset.link);
                link.replaceWith(img);
            }
            draft.replaceChildren(...temp.childNodes);
            if (document.activeElement === draft) {
                getSelection().setBaseAndExtent(...position(input.selectionStart),
                    ...position(input.selectionEnd));
            }
        }
        let timer;
        draft.addEventListener("input", event => {
            revision++;
            clearTimeout(timer);
            const value = plain(draft);
            if (value.length > input.maxLength && !event.isComposing) {
                paint();
                return;
            }
            input.value = value;
            remember();
            if (!event.isComposing && /\/cartoon\//i.test(input.value)) {
                timer = setTimeout(paint, 220);
            }
        });
        input.addEventListener("input", () => {
            clearTimeout(timer);
            const start = input.selectionStart;
            draft.textContent = input.value;
            draft.focus();
            getSelection().collapse(...position(start));
            paint();
        });
        draft.textContent = input.value;
        input.setSelectionRange(input.value.length, input.value.length);
        if (input.value) paint();
    }
    mail.addEventListener("submit", event => {
        if (event.submitter?.value === "report" &&
            !confirm("Отправить всем администраторам последние 10 сообщений диалога с вложениями?")) {
            event.preventDefault();
        }
    });

    let busy = false;
    let seen = "0";
    function bottom() {
        const box = byId("letters");
        box.scrollTop = box.scrollHeight;
    }
    async function displayLetters() {
        const box = byId("letters");
        if (!past) bottom();
        const top = box.scrollTop;
        await Promise.all(Array.from(box.querySelectorAll(".letter-text"),
            target => stickers.render(target, target.textContent)));
        if (!past && box.scrollTop === top) bottom();
    }
    displayLetters();
    async function refresh(initial = false) {
        if (document.hidden || busy) return;
        busy = true;
        try {
            if (!initial) {
                const url = new URL(page);
                url.searchParams.set("partial", "1");
                const response = await fetch(url, {mode: "same-origin", redirect: "error"});
                if (!response.ok) throw Error();
                const template = document.createElement("template");
                template.innerHTML = await response.text();
                const next = template.content.querySelector("#conversation");
                const current = byId("conversation");
                if (next.dataset.owner !== mail.dataset.owner) return location.reload();
                const sidebar = template.content.querySelector("#dialogs");
                const old = byId("dialogs");
                const scroll = old.scrollTop;
                if (sidebar.querySelector("details")) {
                    sidebar.querySelector("details").open = !!old.querySelector("details[open]");
                }
                old.replaceWith(sidebar);
                sidebar.scrollTop = scroll;
                if (next.dataset.latest !== current.dataset.latest) {
                    current.replaceWith(next);
                    displayLetters();
                }
            }
            const latest = byId("conversation").dataset.latest;
            if (peer && !past && latest !== seen && !document.hidden) {
                const response = await fetch(page, {
                    method: "POST", mode: "same-origin", headers: {"X-CSRFToken": token},
                    body: new URLSearchParams({action: "read", auto: "1", through: latest})
                });
                if (response.status !== 204) throw Error();
                seen = latest;
                document.dispatchEvent(new Event("mail-read"));
                const link = byId("dialogs").querySelector('a[href="?peer=' + peer + '"]');
                if (link) link.parentElement.querySelectorAll("strong,form").forEach(el => el.remove());
            }
            byId("mail-status").textContent = "";
        } catch {
            byId("mail-status").textContent = "Не удалось обновить переписку. Повторяем попытку…";
        } finally {
            busy = false;
        }
    }
    refresh(true);
    setInterval(refresh, 5000);
    document.addEventListener("visibilitychange", () => refresh());
})();
