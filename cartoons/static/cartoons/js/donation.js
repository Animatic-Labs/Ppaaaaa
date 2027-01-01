(() => {
    const banner = document.getElementById("donation");
    const form = banner.querySelector("form");
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = form.querySelector("button");
        button.disabled = true;
        try {
            const response = await fetch(form.action, {
                method: "POST",
                body: new FormData(form),
                mode: "same-origin",
                redirect: "error"
            });
            if (response.ok && (await response.json()).dismissed) {
                banner.remove();
                return;
            }
        } catch {
            // Keep the banner available for another attempt.
        }
        button.disabled = false;
        form.querySelector("small").textContent = "Не удалось скрыть. Обновите страницу.";
    });
})();
