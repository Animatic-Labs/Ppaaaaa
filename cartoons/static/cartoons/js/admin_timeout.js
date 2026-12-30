(() => {
    "use strict";
    const dialog = document.getElementById("admin-timeout");
    if (!dialog) return;
    const form = dialog.querySelector("form");
    const message = dialog.querySelector("p");
    let timer;
    function schedule(seconds) {
        clearTimeout(timer);
        timer = setTimeout(() => refresh(false), Math.max(0, seconds - 120) * 1000);
    }
    async function refresh(extend) {
        form.querySelector("button").disabled = true;
        try {
            const response = await fetch(extend ? form.action : dialog.dataset.status, {
                method: extend ? "POST" : "GET",
                body: extend ? new FormData(form) : undefined,
                mode: "same-origin", redirect: "error", cache: "no-store"
            });
            if (!response.ok) throw new Error();
            const { seconds, extendable } = await response.json();
            if (seconds > 120) {
                dialog.close();
                schedule(seconds);
                return;
            }
            form.hidden = !extendable;
            message.textContent = seconds <= 0
                ? "Доступ завершён. Откройте админку заново и подтвердите вход."
                : extendable
                    ? "Осталось не больше двух минут. Можно продлить доступ."
                    : "Через две минуты или раньше истекут 8 часов доступа. Сохраните изменения.";
            if (seconds > 0) timer = setTimeout(() => refresh(false), seconds * 1000);
        } catch {
            form.hidden = true;
            message.textContent = "Не удалось проверить доступ. Проверьте соединение и откройте админку заново.";
        } finally {
            form.querySelector("button").disabled = false;
        }
        if (!dialog.open) dialog.showModal();
    }
    form.addEventListener("submit", event => {
        event.preventDefault();
        clearTimeout(timer);
        refresh(true);
    });
    dialog.querySelector("[data-dismiss]").onclick = () => dialog.close();
    schedule(Number(dialog.dataset.seconds));
})();
