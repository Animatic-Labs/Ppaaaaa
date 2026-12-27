// Installed before navigation, only in a local test context.
performance.setResourceTimingBufferSize(12000);
const marks = window.afxMetrics = {peak:0, live:0};
const decode = window.createImageBitmap;
window.createImageBitmap = async (...args) => {
    const bitmap = await decode(...args);
    const close = bitmap.close.bind(bitmap);
    const bytes = bitmap.width * bitmap.height * 4;
    marks.live += bytes;
    marks.peak = Math.max(marks.live, marks.peak);
    bitmap.close = () => {
        if (bitmap.width) marks.live -= bytes;
        close();
    };
    return bitmap;
};

window.measureAfx = new Promise((resolve,reject) => {
    const timer = setTimeout(() => reject(Error(JSON.stringify(marks))),window.longRun ? 180000 : 8000);
    const tick = () => {
        const el = document.querySelector("animate-fx");
        const root = el?.shadowRoot;
        if (!el?.ready || el.inert || !el.frameCount || el.editable === false ||
            !root || root.querySelector(".editor-left")?.inert) {
            requestAnimationFrame(tick);
            return;
        }
        const canvas = root.getElementById("draw-canvas");
        const bounds = canvas.getBoundingClientRect();
        if (!bounds.width) return requestAnimationFrame(tick);
        const mouse = (type, x) => canvas.dispatchEvent(new MouseEvent(type,{
            bubbles:true, clientX:bounds.left+bounds.width*x, clientY:bounds.top+bounds.height*0.55
        }));
        const ctx = canvas.getContext("2d");
        const stroke = ctx.stroke.bind(ctx);
        ctx.stroke = () => {
            stroke();
            marks.first ??= performance.now();
        };
        const before = performance.now();
        marks.loaded = el.loadedFrameCount ?? el.frameCount;
        mouse("mousedown",0.15);
        mouse("mousemove",0.45);
        if (!marks.first) return reject(Error("stroke rejected"));
        marks.input = marks.first - before;
        requestAnimationFrame(() => { marks.next = performance.now() - before; });
        // The progressive queue pauses during a stroke. Keep the historical
        // mouseup order only when the whole original project is already loaded.
        const release = () => {
            mouse("mouseup",0.45);
            if (!el.dirty) reject(Error("missing edit"));
        };
        if (window.longRun) release();
        const check = () => {
            const imgs = [...root.querySelectorAll(".frame-thumb")];
            if (imgs.length && imgs.every(img => img.complete && img.naturalWidth))
                marks.thumbs ??= performance.now();
            if (el.projectComplete !== false) marks.full ??= performance.now();
            if (!window.longRun && !marks.ended && (marks.thumbs || !marks.full)) {
                release();
                marks.ended = true;
            }
            if (!marks.full || !marks.next || !marks.thumbs) return requestAnimationFrame(check);
            clearTimeout(timer);
            const nav = performance.getEntriesByType("navigation")[0];
            const all = performance.getEntriesByType("resource");
            const png = all.filter(r => r.name.includes("purpose=edit"));
            const bytes = rows => rows.reduce((a,r) => a+r.encodedBodySize,0);
            resolve({...marks, nodes:imgs.length, html:nav.responseEnd, htmlBytes:nav.encodedBodySize,
                requests:all.length+1, bytes:bytes(all)+nav.encodedBodySize,
                pngCount:png.length, pngBytes:bytes(png),
                pngEnd:Math.max(0,...png.map(r=>r.responseEnd)),
                firstPng:png[0]?.duration ?? 0});
        };
        check();
    };
    requestAnimationFrame(tick);
});

window.publishAfx = async () => {
    const el = document.querySelector("animate-fx");
    el.addEventListener("afx-publish-complete",e => e.stopImmediatePropagation(),{capture:true,once:true});
    const title = el.shadowRoot.getElementById("modal-title");
    if (!title.value) title.value = "Profile";
    const start = performance.now();
    const result = await el.publish();
    if (result.verifiedFrames !== el.frameCount) throw Error("unverified");
    return performance.now() - start;
};
window.releaseAfx = async () => {
    document.querySelector("animate-fx").remove();
    await new Promise(resolve => setTimeout(resolve,80));
    return marks.live;
};
