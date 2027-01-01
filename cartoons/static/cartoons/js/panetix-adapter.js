(() => {
    "use strict";
    for (const player of document.querySelectorAll("panetix-player")) {
        const fallback = player.nextElementSibling;
        function unavailable() {
            if (!fallback?.hasAttribute("data-px-fallback")) return;
            fallback.hidden = false;
            const preview = fallback.querySelector("[data-preview]");
            if (preview && !preview.src) preview.src = preview.dataset.preview;
        }
        if (!player.ready || !/^1\.(0|[1-9]\d*)$/.test(player.apiVersion)) {
            unavailable();
            continue;
        }
        player.loop = true;
        player.autoplay = !matchMedia("(prefers-reduced-motion: reduce)").matches;
        if (!player.hasAttribute("data-url")) continue;
        player.addEventListener("px-error", event => {
            if (event.detail.code === "SOURCE_CHANGED" || !player.frameCount) unavailable();
        });
        player.addEventListener("px-frame", () => {
            if (fallback?.hasAttribute("data-px-fallback")) fallback.hidden = true;
        });
        try {
            const data={...player.dataset};
            if (data.audio) data.sound=JSON.parse(document.getElementById(data.audio).textContent);
            const source = PpaaaaaAnimationSource(data);
            const feed = globalThis.createFeedCache?.(data, source);
            player.loadSource(feed?.source ?? source).then(() => feed?.start()).catch(error => {
                if (error.name !== "AbortError") unavailable();
            });
        } catch {
            unavailable();
        }
    }
})();
