/* Each consumer owns its signal. Only Django decides who can read a frame. */
const PpaaaaaAnimationSource = (() => {
    "use strict";
    const limit = 32 * 1024 * 1024;
    const failure = code => Object.assign(new Error(code), {code});

    async function readPNG(response, signal, width, height, webp) {
        const length = Number(response.headers.get("Content-Length"));
        if (length > limit) {
            await response.body?.cancel();
            throw failure("LIMIT_EXCEEDED");
        }
        const reader = response.body.getReader();
        const chunks = [];
        let size = 0;
        try {
            while (true) {
                signal.throwIfAborted();
                const {done, value} = await reader.read();
                if (done) break;
                size += value.byteLength;
                if (size > limit) {
                    await reader.cancel();
                    throw failure("LIMIT_EXCEEDED");
                }
                chunks.push(value);
            }
        } finally {
            reader.releaseLock();
        }
        if (webp) {
            const bytes=new Uint8Array(await new Blob(chunks).arrayBuffer());
            const canvas=await globalThis.PpaaaaaFormat.decodeLossless(bytes,width,height);
            signal.throwIfAborted();
            return new Promise(resolve=>canvas.toBlob(resolve));
        }
        const image = new Blob(chunks, {type:"image/png"});
        const header = new DataView(await image.slice(0,24).arrayBuffer());
        signal.throwIfAborted();
        if (size < 45 || header.getUint32(0) !== 0x89504e47 || header.getUint32(4) !== 0x0d0a1a0a ||
            header.getUint32(8) !== 13 || header.getUint32(12) !== 0x49484452 ||
            header.getUint32(16) !== width || header.getUint32(20) !== height)
            throw failure("FRAME_LOAD_FAILED");
        return image;
    }

    function integer(value, max) {
        const n = Number(value);
        if (!Number.isInteger(n) || n < 1 || n > max || String(n) !== String(value))
            throw failure("INVALID_SOURCE");
        return n;
    }

    return function serverSource(data, purpose = "view") {
        const revision = data?.version;
        if (!["view","edit","continue"].includes(purpose) || typeof data?.url !== "string" ||
            !data.url.startsWith("/") || typeof revision !== "string" || !revision.trim())
            throw failure("INVALID_SOURCE");
        const base = new URL(data.url, location.href);
        if (base.origin !== location.origin || base.username || base.password || base.search || base.hash)
            throw failure("INVALID_SOURCE");
        base.searchParams.set("version", revision);
        base.searchParams.set("purpose", purpose);
        const frameCount = integer(data.count, 5000);
        const width = integer(data.width, 3000);
        const height = integer(data.height, 2000);
        return Object.freeze({
            width, height, fps:integer(data.fps, 30), frameCount, revision,
            async getSound(signal) {
                if (!data.sound) return undefined;
                const sound = structuredClone(data.sound);
                const count = integer(sound.files,128);
                sound.files = [];
                let total = 0;
                for (let i=0; i<count; i++) {
                    const url=new URL(base);
                    url.searchParams.set("audio","1");
                    url.searchParams.set("index",String(i));
                    const response=await fetch(url,{signal,cache:"no-store",mode:"same-origin",redirect:"error"});
                    if (response.status===409) throw failure("SOURCE_CHANGED");
                    if (!response.ok || response.headers.get("Content-Type")!=="application/octet-stream")
                        throw failure("FRAME_LOAD_FAILED");
                    const file=await response.blob();
                    if ((total+=file.size)>64*1024*1024) throw failure("LIMIT_EXCEEDED");
                    sound.files.push(file);
                }
                return sound;
            },
            async getFrame(index, signal) {
                if (!Number.isInteger(index) || index < 0 || index >= frameCount) throw new RangeError();
                const url = new URL(base);
                url.searchParams.set("index", String(index));
                const allowWebp=!!globalThis.PpaaaaaFormat?.decodeLossless;
                if (allowWebp) url.searchParams.set("lossless","1");
                signal.throwIfAborted();
                try {
                    const response = await fetch(url, {
                        signal, cache:"no-store", mode:"same-origin", credentials:"same-origin", redirect:"error"
                    });
                    if ([401,403,404].includes(response.status)) {
                        await response.body?.cancel();
                        throw failure("ACCESS_DENIED");
                    }
                    if (response.status === 409) {
                        await response.body?.cancel();
                        throw failure("SOURCE_CHANGED");
                    }
                    const background = response.headers.get("X-Frame-Background");
                    const type=response.headers.get("Content-Type")?.split(";")[0].trim().toLowerCase();
                    const webp=allowWebp && type==="image/webp";
                    if (response.status !== 200 || (!webp && type !== "image/png") ||
                        background?.length !== 7 || !/^#[0-9a-f]{6}$/.test(background) || !response.body) {
                        await response.body?.cancel();
                        throw failure("FRAME_LOAD_FAILED");
                    }
                    if (response.headers.get("X-Frame-Version") !== revision) {
                        await response.body.cancel();
                        throw failure("SOURCE_CHANGED");
                    }
                    return {image:await readPNG(response, signal, width, height, webp), background};
                } catch (error) {
                    signal.throwIfAborted();
                    if (["SOURCE_CHANGED","LIMIT_EXCEEDED","ACCESS_DENIED"].includes(error?.code)) throw error;
                    throw failure("FRAME_LOAD_FAILED");
                }
            }
        });
    };
})();
