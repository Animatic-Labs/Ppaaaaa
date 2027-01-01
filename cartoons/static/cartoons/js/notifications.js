(() => {
    const box = document.getElementById("inbox");
    if (!box) return;
    const bell = box.querySelector("#bell");
    const list = box.querySelector("#notices");
    const all = box.querySelector("#read-all");
    const error = box.querySelector("#notice-error");
    const open = () => bell.getAttribute("aria-expanded") === "true";
    let revision = 0;
    let saving = 0;

    function indicate(unread) {
        document.getElementById("bell-count").textContent = unread || "";
        bell.classList.toggle("unread", unread);
        bell.setAttribute("aria-label", unread ? "Есть новые уведомления" : "Уведомления");
        all.disabled = !unread;
    }

    async function read(id, nodes) {
        if (!nodes.length) return;
        revision++;
        saving++;
        nodes.forEach(node => node.classList.remove("unread"));
        indicate(list.querySelectorAll(".unread").length);
        try {
            const response = await fetch(box.dataset.url, {
                method: "POST", keepalive: true, mode: "same-origin",
                headers: {"X-CSRFToken": box.dataset.token},
                body: new URLSearchParams({id})
            });
            if (response.status !== 204) throw Error();
            error.textContent = "";
        } catch {
            nodes.forEach(node => node.classList.add("unread"));
            indicate(list.querySelectorAll(".unread").length);
            error.textContent = "Не удалось отметить прочитанным";
        } finally {
            saving--;
        }
    }

    function age(value) {
        const date = new Date(value);
        const minutes = Math.floor((Date.now() - date) / 60000);
        const relative = new Intl.RelativeTimeFormat("ru");
        if (minutes < 1) return "только что";
        if (minutes < 60) return relative.format(-minutes, "minute");
        if (minutes < 1440) return relative.format(-Math.floor(minutes / 60), "hour");
        const yesterday = new Date();
        yesterday.setDate(yesterday.getDate() - 1);
        if (date.toDateString() === yesterday.toDateString()) return "вчера";
        return date.toLocaleDateString("ru", {day: "numeric", month: "long", year: "numeric"});
    }

    function contentKey(item) {
        return JSON.stringify([item.id, item.text, item.name, item.avatar]);
    }

    function render(item) {
        const node = document.createElement(item.url ? "a" : "div");
        node.className = "notice";
        node.tabIndex = 0;
        const body = document.createElement("div");
        const preview = document.createElement("div");
        if (item.url) {
            node.href = item.url;
            const img = document.createElement("img");
            img.alt = "";
            img.src = item.avatar;
            node.append(img);
            const name = document.createElement("b");
            name.textContent = item.name;
            const label = {
                follow: "Новый подписчик - ", studio: "Студии · ",
                publish: "Новый мульт от ",
                gift: "Подарок от ", medal: "Медаль от ", comment: "Комментарий от "};
            preview.className = "preview";
            preview.append(label[item.kind], name, document.createElement("br"), item.text);
        } else {
            node.append(box.querySelector("template").content.cloneNode(true));
            const end = item.until ? "до " + new Date(item.until).toLocaleString("ru") : "бессрочно";
            preview.textContent = "Вам выдан мут " + end + ". Причина - " + item.text;
        }
        const time = document.createElement("small");
        time.textContent = age(item.created);
        time.title = new Date(item.created).toLocaleString("ru");
        body.append(preview, time);
        node.append(body);
        for (const event of ["pointerenter", "pointerdown", "focus", "click"]) {
            node.addEventListener(event, () => {
                if (node.classList.contains("unread")) read(item.id, [node]);
            });
        }
        node.dataset.content = contentKey(item);
        return node;
    }

    async function refresh() {
        if (document.hidden || saving) return;
        const version = ++revision;
        const full = open();
        try {
            const response = await fetch(box.dataset.url + (full ? "" : "?status"), {mode: "same-origin"});
            if (!response.ok) throw Error();
            const data = await response.json();
            if (version !== revision) return;
            error.textContent = "";
            const envelope = document.getElementById("envelope");
            envelope.classList.toggle("unread", data.letters > 0);
            document.getElementById("letter-count").textContent = data.letters || "";
            if (!full) return indicate(data.count);
            indicate(data.count);
            if (data.denied) {
                list.textContent = "Нет права на просмотр уведомлений студии.";
                return;
            }
            if (!data.items.length) {
                list.textContent = "Пока нет уведомлений";
                return;
            }
            const same = list.children.length === data.items.length &&
                data.items.every((item, i) => list.children[i].dataset.content === contentKey(item));
            if (!same) list.replaceChildren(...data.items.map(render));
            data.items.forEach((item, i) => {
                const node = list.children[i];
                node.classList.toggle("unread", !item.read);
                node.querySelector("small").textContent = age(item.created);
            });
        } catch {
            if (version !== revision) return;
            error.textContent = "Не удалось загрузить уведомления";
            if (!list.children.length) list.textContent = "";
        }
    }

    all.addEventListener("click", () => read("all", list.querySelectorAll(".unread")));
    bell.addEventListener("shown.bs.dropdown", refresh);
    document.addEventListener("visibilitychange", refresh);
    document.addEventListener("mail-read", refresh);
    setInterval(refresh, 30000);
    refresh();
})();
