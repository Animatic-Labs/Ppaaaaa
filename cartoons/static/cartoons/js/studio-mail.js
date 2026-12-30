(() => {
    const list = document.getElementById("letters");
    const form = document.getElementById("compose");
    if (!list || !form) return;
    const field = form.querySelector("textarea");
    field.addEventListener("keydown", event => {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
            event.preventDefault();
            form.requestSubmit(form.querySelector("button"));
        }
    });
    if (new URLSearchParams(location.search).has("page")) return;
    list.scrollTop = list.scrollHeight;
    async function refresh() {
        try {
            if (document.hidden || list.querySelector("details[open]") || list.contains(document.activeElement)) return;
            const response = await fetch(location.href, {cache: "no-store"});
            if (response.status === 403 || response.status === 404 || response.redirected) {
                location.replace("/mail/");
                return;
            }
            if (!response.ok) return;
            const doc = new DOMParser().parseFromString(await response.text(), "text/html");
            const fresh = doc.getElementById("letters");
            if (!fresh || fresh.dataset.thread !== list.dataset.thread) return;
            const ids = node => Array.from(node.querySelectorAll("article"), item => item.dataset.id).join(",");
            if (ids(list) === ids(fresh)) return;
            const atEnd = list.scrollHeight - list.scrollTop - list.clientHeight < 48;
            list.replaceChildren(...fresh.childNodes);
            if (atEnd) list.scrollTop = list.scrollHeight;
        } catch {
            // Retry after a temporary network failure.
        } finally {
            setTimeout(refresh, 5000);
        }
    }
    setTimeout(refresh, 5000);
})();