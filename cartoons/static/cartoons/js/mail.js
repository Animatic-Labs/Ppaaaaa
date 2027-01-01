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
        stickers.editor(input, input);
        const draft = input.draft;
        draft.addEventListener("keydown", event => {
            if (event.key !== "Enter" || event.shiftKey || event.isComposing ||
                matchMedia("(pointer: coarse)").matches) return;
            event.preventDefault();
            if (!event.repeat && (input.value.trim() || input.form.picture.files.length)) {
                input.form.requestSubmit(input.form.querySelector("[value=send]"));
            }
        });
        if (peer !== "support") {
            let last = 0, pending, stop;
            function signal(active) {
                const now = Date.now();
                clearTimeout(pending);
                if (active && now - last < 1100) {
                    pending = setTimeout(() => signal(true), 1100 - (now - last));
                    return;
                }
                if (!active && !last) return;
                last = active ? now : 0;
                fetch(page, {
                    method: "POST", mode: "same-origin", headers: {"X-CSRFToken": token},
                    body: new URLSearchParams({action: "typing", active: active ? "1" : "0"})
                }).catch(() => {});
            }
            draft.addEventListener("input", () => {
                clearTimeout(stop);
                const active = !!input.value.trim();
                if (active) activity(true);
                signal(active);
                if (active) stop = setTimeout(() => signal(false), 3000);
            });
            draft.addEventListener("blur", () => signal(false));
            input.form.addEventListener("submit", () => clearTimeout(pending));
        }
    }
    mail.addEventListener("submit", event => {
        if (event.submitter?.value === "report" &&
            !confirm("Отправить всем администраторам последние 10 сообщений диалога с вложениями?")) {
            event.preventDefault();
        }
    });

    let busy = false;
    let seen = "0";
    const box = byId("letters");
    const current = byId("conversation");
    const typing = byId("typing");
    let expiry, lastSidebar = Date.now(), loading = false;
    let lastActivity = Date.now() - Number(mail.dataset.age) * 1000;
    let timer, due = Infinity;
    const live = !!typing && !past;
    const scope = ["mail", mail.dataset.channel, mail.dataset.owner, peer].join(":");
    const channel = live && mail.dataset.channel && navigator.locks && window.BroadcastChannel
        ? new BroadcastChannel(scope) : null;

    function delay() {
        if (!live) return 5000;
        if (typing.textContent) return 1500;
        const idle = Date.now() - lastActivity;
        return idle < 60000 ? 2000 : idle < 300000 ? 5000 : 15000;
    }
    function schedule(wait = delay()) {
        clearTimeout(timer);
        due = Infinity;
        if (document.hidden) return;
        due = Date.now() + wait;
        timer = setTimeout(poll, wait);
    }
    function activity(local = false) {
        lastActivity = Date.now();
        if (local && due > lastActivity + delay()) {
            schedule();
            channel?.postMessage({active: true});
        }
    }
    function cursor() {
        return current.dataset.latest + ":" + (current.dataset.more === "1" && !nearEnd());
    }
    async function poll() {
        if (busy || document.hidden) return;
        if (!channel) return refresh();
        const key = cursor();
        await navigator.locks.request(scope + ":" + key, {ifAvailable: true}, lock => {
            if (!lock) return schedule();
            if (key === cursor()) return refresh();
            schedule();
        });
    }
    function markRead(latest) {
        seen = latest;
        const link = byId("dialogs").querySelector('a[href="?peer=' + peer + '"]');
        if (link && current.dataset.more !== "1" && current.dataset.latest === latest) {
            link.parentElement.querySelectorAll("strong,form").forEach(el => el.remove());
        }
    }
    if (channel) channel.onmessage = ({data}) => {
        if (document.hidden) return;
        if (data.read) {
            if (data.read === current.dataset.latest) markRead(data.read);
        } else if (data.active) {
            activity();
            if (due > Date.now() + delay()) schedule();
        } else if (data.key === cursor() && !busy) {
            refresh(false, data);
        }
    };
    function nearEnd() {
        return box.scrollHeight - box.clientHeight - box.scrollTop < 80;
    }
    function renderLetters(root) {
        return Promise.all(Array.from(root.querySelectorAll(".letter-text"),
            target => stickers.render(target, target.textContent)));
    }
    async function fetchFragment(params) {
        const url = new URL(page);
        for (const [key, value] of Object.entries({partial: 1, ...params})) {
            url.searchParams.set(key, value);
        }
        const response = await fetch(url, {mode: "same-origin", redirect: "error"});
        if (!response.ok) throw Error();
        const json = response.headers.get("Content-Type")?.includes("application/json");
        return {json, body: await response.text()};
    }
    function parseFragment({json, body}) {
        if (json) {
            const state = JSON.parse(body);
            if (state.owner !== mail.dataset.owner || state.compose !== !!typing) {
                location.reload();
                throw Error();
            }
            showTyping(state.typing);
            return null;
        }
        const template = document.createElement("template");
        template.innerHTML = body;
        const next = template.content.querySelector("#conversation");
        if (next.dataset.owner !== mail.dataset.owner ||
            !!next.querySelector("#typing") !== !!typing) {
            location.reload();
            throw Error();
        }
        return next;
    }
    function showTyping(ms) {
        if (!typing) return;
        clearTimeout(expiry);
        typing.textContent = ms ? "печатает" : "";
        if (ms) expiry = setTimeout(() => typing.textContent = "", ms);
    }
    async function previous() {
        const link = byId("older");
        if (!link || loading) return;
        loading = true;
        try {
            const anchor = box.querySelector("article");
            const next = parseFragment(await fetchFragment({before: anchor.dataset.id}));
            await renderLetters(next);
            const top = anchor.getBoundingClientRect().top;
            link.replaceWith(...next.querySelectorAll("#older, article"));
            box.scrollTop += anchor.getBoundingClientRect().top - top;
        } catch {
            link.textContent = "Повторить загрузку";
        } finally {
            loading = false;
        }
    }
    box.addEventListener("click", event => {
        if (event.target.id === "older") {
            event.preventDefault();
            previous();
        }
    });
    let previousTop = 0;
    box.addEventListener("scroll", () => {
        if (box.scrollTop < 60 && box.scrollTop < previousTop) previous();
        previousTop = box.scrollTop;
        if (current.dataset.more === "1" && nearEnd()) poll();
    });
    async function refresh(initial = false, shared = null) {
        if (document.hidden || busy) return;
        busy = true;
        clearTimeout(timer);
        try {
            if (!initial) {
                const params = {poll: 1};
                if (current.dataset.more === "1" && !nearEnd()) params.paused = 1;
                if (seen !== current.dataset.latest) params.sidebar = 1;
                if (peer && !past) params.after = current.dataset.latest;
                if (Date.now() - lastSidebar >= 30000) params.sidebar = 1;
                const key = cursor();
                const result = shared || await fetchFragment(params);
                const next = parseFragment(result);
                if (!shared) channel?.postMessage({...result, key});
                if (!next) {
                    byId("mail-status").textContent = "";
                    return;
                }
                showTyping(Number(next.dataset.typing));
                const sidebar = next.parentNode.querySelector("#dialogs");
                if (sidebar) {
                    lastSidebar = Date.now();
                    const old = byId("dialogs");
                    const scroll = old.scrollTop;
                    if (sidebar.querySelector("details")) {
                        sidebar.querySelector("details").open = !!old.querySelector("details[open]");
                    }
                    old.replaceWith(sidebar);
                    sidebar.scrollTop = scroll;
                }
                if (!past && peer && next.querySelector("article") &&
                    (current.dataset.more !== "1" || nearEnd())) {
                    await renderLetters(next);
                    const follow = nearEnd() && current.dataset.more !== "1" && next.dataset.more !== "1";
                    if (!box.querySelector("article")) {
                        box.replaceChildren();
                        current.querySelector("header").replaceWith(next.querySelector("header"));
                    }
                    if (current.dataset.more !== "1") activity();
                    box.append(...next.querySelectorAll("article"));
                    current.dataset.latest = next.dataset.latest;
                    current.dataset.more = next.dataset.more;
                    if (follow) box.scrollTop = box.scrollHeight;
                }
            }
            const latest = byId("conversation").dataset.latest;
            if (initial && !current.dataset.first) seen = latest;
            if (shared) {
                byId("mail-status").textContent = "";
                return;
            }
            if (peer && !past && latest !== seen && !document.hidden) {
                const response = await fetch(page, {
                    method: "POST", mode: "same-origin", headers: {"X-CSRFToken": token},
                    body: new URLSearchParams({action: "read", auto: "1", through: latest})
                });
                if (response.status !== 204) throw Error();
                markRead(latest);
                channel?.postMessage({read: latest});
                document.dispatchEvent(new Event("mail-read"));
            }
            byId("mail-status").textContent = "";
        } catch {
            byId("mail-status").textContent = "Не удалось обновить переписку. Повторяем попытку…";
        } finally {
            busy = false;
            schedule();
        }
    }
    function position() {
        const first = current.dataset.first;
        const unread = first && box.querySelector('article[data-id="' + first + '"]');
        if (unread) box.scrollTop += unread.getBoundingClientRect().top - box.getBoundingClientRect().top;
        else if (!past) box.scrollTop = box.scrollHeight;
    }
    position();
    const start = box.scrollTop;
    renderLetters(box).then(() => {
        if (box.scrollTop === start) position();
    });
    refresh(true);
    document.addEventListener("visibilitychange", () => {
        if (document.hidden) clearTimeout(timer);
        else poll();
    });
    window.addEventListener("pageshow", event => {
        if (event.persisted) poll();
    });
})();
