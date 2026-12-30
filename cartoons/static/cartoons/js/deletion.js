window.postDeletion = async function (url, csrf) {
    const dialog = document.getElementById("factor-dialog");
    const body = new URLSearchParams();
    if (dialog) {
        if (dialog.open) return null;
        const field = dialog.querySelector("input");
        dialog.returnValue = "";
        const closed = new Promise(resolve => {
            dialog.addEventListener("close", resolve, {once: true});
        });
        dialog.showModal();
        field.focus();
        await closed;
        const code = field.value.trim();
        field.value = "";
        if (dialog.returnValue !== "confirm" || !code) return null;
        body.set("code", code);
    }
    return fetch(url, {
        method: "POST",
        mode: "same-origin",
        redirect: "error",
        headers: {"X-CSRFToken": csrf},
        body,
    });
};
