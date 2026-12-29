/* Only public view sources. Django still selects and versions every page. */
globalThis.createFeedCache = (data, original) => {
    "use strict";
    const queue = JSON.parse(document.getElementById("feed-queue").textContent);
    const versions = new Map([data, ...queue.next].map(item => [item.url, item.version]));
    const limit = 32 * 1024 * 1024;
    let controller = new AbortController();
    let database;
    let ready = false;

    function range(url, version) {
        return IDBKeyRange.bound([url, version, -1], [url, version, 5000]);
    }

    function open() {
        return new Promise((resolve, reject) => {
            const request = indexedDB.open("feed-media", 1);
            request.onupgradeneeded = () => {
                request.result.createObjectStore("parts");
                request.result.createObjectStore("sizes");
            };
            request.onerror = () => reject(request.error);
            request.onsuccess = () => {
                const db = request.result;
                db.onversionchange = () => db.close();
                const tx = db.transaction(["parts", "sizes"], "readwrite");
                const sizes = tx.objectStore("sizes");
                const keys = sizes.getAllKeys();
                keys.onsuccess = () => {
                    for (const [url, version] of keys.result) {
                        if (versions.get(url) === version || queue.previous.includes(url)) continue;
                        sizes.delete([url, version]);
                        tx.objectStore("parts").delete(range(url, version));
                    }
                };
                tx.oncomplete = () => resolve(db);
                tx.onabort = () => { db.close(); reject(tx.error); };
            };
        }).catch(() => null);
    }

    function read(db, key, keysOnly = false) {
        return new Promise((resolve, reject) => {
            const store = db.transaction("parts").objectStore("parts");
            const request = keysOnly ? store.getAllKeys(key) : store.get(key);
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
        });
    }

    function save(db, key, value) {
        const size = value.image?.size ?? value.files.reduce((n, file) => n + file.size, 0);
        const id = key.slice(0, 2);
        return new Promise((resolve, reject) => {
            const tx = db.transaction(["parts", "sizes"], "readwrite");
            const sizes = tx.objectStore("sizes");
            const parts = tx.objectStore("parts");
            const total = sizes.get(id);
            const exists = parts.count(key);
            exists.onsuccess = () => {
                if (exists.result) return;
                const bytes = (total.result || 0) + size;
                if (bytes > limit) return tx.abort();
                sizes.put(bytes, id);
                parts.put(value, key);
            };
            tx.oncomplete = resolve;
            tx.onabort = () => reject(tx.error);
        });
    }

    function wrap(item, source) {
        const pending = new Map();
        const loaded = new Set();
        let writable = true;

        async function part(index, signal, background) {
            signal.throwIfAborted();
            if (background && loaded.has(index)) return;
            if (pending.has(index)) {
                try {
                    const value = await pending.get(index);
                    signal.throwIfAborted();
                    return value;
                } catch (error) {
                    signal.throwIfAborted();
                    if (error?.name !== "AbortError") throw error;
                }
            }
            const task = (async () => {
                const db = await (database ??= open());
                const key = [item.url, item.version, index];
                const cached = !background && db && await read(db, key).catch(() => null);
                signal.throwIfAborted();
                if (cached) return cached;
                if (background && (!db || !writable)) throw new Error("Cache unavailable");
                const value = await (index === -1
                    ? source.getSound(signal) : source.getFrame(index, signal));
                signal.throwIfAborted();
                if (db && writable) {
                    const written = save(db, key, value).catch(() => { writable = false; });
                    if (background) await written;
                }
                return value;
            })();
            pending.set(index, task);
            try {
                const result = await task;
                loaded.add(index);
                return result;
            } finally {
                pending.delete(index);
            }
        }

        return {
            source: {
                ...source,
                getFrame: (index, signal) => part(index, signal, false),
                getSound: signal => item.sound ? part(-1, signal, false) : Promise.resolve()
            },
            async fill(signal) {
                signal.throwIfAborted();
                const db = await (database ??= open());
                if (!db || !writable) throw new Error("Cache unavailable");
                // Skip stored frames without reading their blobs back into memory.
                const keys = await read(db, range(item.url, item.version), true);
                for (const key of keys) loaded.add(key[2]);
                for (let i = item.sound ? -1 : 0; i < source.frameCount; i++) {
                    await part(i, signal, true);
                    if (!writable) throw new Error("Cache full");
                }
            }
        };
    }

    const current = wrap(data, original);
    async function start() {
        ready = true;
        const {signal} = controller;
        try {
            await current.fill(signal);
        } catch {
            return;
        }
        for (const item of queue.next) {
            if (signal.aborted) return;
            try {
                await wrap(item, PpaaaaaAnimationSource(item)).fill(signal);
            } catch {
                // A stale or broken candidate must not block the rest.
            }
        }
    }

    addEventListener("pagehide", () => {
        controller.abort();
        database?.then(db => db?.close());
        database = undefined;
    });
    addEventListener("pageshow", event => {
        if (!event.persisted) return;
        controller = new AbortController();
        if (ready) start();
    });
    return {source: current.source, start};
};
