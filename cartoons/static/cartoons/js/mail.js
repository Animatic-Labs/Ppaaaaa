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
        const cartoon = id === "cartoon";
        let timer;
        let version = 0;
        input.addEventListener("input", () => {
            const current = ++version;
            results.replaceChildren();
            if (cartoon) byId("compose").querySelector("[name=cartoon]").value = "";
            clearTimeout(timer);
            if (!input.value.trim()) return;
            timer = setTimeout(async () => {
                const params = new URLSearchParams({q: input.value});
                if (cartoon) params.set("cartoon", "1");
                try {
                    const response = await fetch(mail.dataset.find + "?" + params, {mode: "same-origin"});
                    const data = await response.json();
                    if (current !== version) return;
                    if (!data.items.length) results.textContent = "Ничего не найдено";
                    for (const [pk, title] of data.items) {
                        const option = document.createElement(cartoon ? "button" : "a");
                        option.className = "list-group-item list-group-item-action text-break";
                        option.textContent = cartoon ? title + " (#" + pk + ")" : "@" + title;
                        if (cartoon) {
                            option.type = "button";
                            option.onclick = () => {
                                input.value = option.textContent;
                                byId("compose").querySelector("[name=cartoon]").value = pk;
                                results.replaceChildren();
                            };
                        } else option.href = "?peer=" + pk;
                        results.append(option);
                    }
                } catch {
                    if (current === version) results.textContent = "Ошибка поиска";
                }
            }, 250);
        });
    }
    search("peer");
    search("cartoon");
    mail.addEventListener("submit", event => {
        if (event.submitter?.value === "report" &&
            !confirm("Отправить всем администраторам последние 10 сообщений диалога с вложениями?")) {
            event.preventDefault();
        }
        if (event.target.id === "compose" && byId("cartoon").value &&
            !event.target.querySelector("[name=cartoon]").value) {
            event.preventDefault();
            byId("cartoon-results").textContent = "Выберите мульт из списка или очистите поле.";
        }
    });

    let busy = false;
    let seen = "0";
    function bottom() {
        const box = byId("letters");
        box.scrollTop = box.scrollHeight;
    }
    if (!past) bottom();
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
                    if (!past) bottom();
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
