/* The site owns HTTP, permissions, navigation and theme selection. */
(() => {
    "use strict";
    const mount = document.getElementById("afx-mount");
    const csrf = document.querySelector("#afx-mount [name=csrfmiddlewaretoken], #editor-form [name=csrfmiddlewaretoken]").value;
    const themes = {
        scary: {background:"#000000", tint:"#7fff00", palette:["#ff7518","#6b2d8c","#7fff00","#8a0303"]},
        default: {background:"#ffffff", tint:"#81d9ff", palette:["#81d9ff","#238b57","#f9d487","#be2949"]}
    };
    let editor;

    function sameSite(path) {
        const url = new URL(path, location.href);
        if (!path || url.origin !== location.origin || url.username || url.password)
            throw new Error("Недопустимый адрес сайта.");
        return url;
    }

    function applyTheme(name) {
        const theme = themes[name];
        editor.defaultBackground = theme.background;
        editor.palette = theme.palette;
        editor.onionTint = theme.tint;
    }

    if (!mount) return;
    const status = document.getElementById("afx-loading");
    const publication = document.getElementById("publication-status");
    const config = JSON.parse(document.getElementById("afx-config").textContent);
    let destination, blocked = "";
    let endpoint = location.href, revision = config.revision;
    function recovery(message, url, code = "PUBLISH_FAILED") {
        blocked = message;
        publication.textContent = message + " Проверьте запись и черновик перед продолжением. ";
        if (url) {
            const link = document.createElement("a");
            link.href = url;
            link.target = "_blank";
            link.rel = "noopener";
            link.textContent = "Открыть в другой вкладке";
            publication.append(link);
        }
        throw Object.assign(new Error(message), {code, publicMessage:message});
    }

    async function post(url, data, signal) {
        const timeout = AbortSignal.timeout(180000);
        let response;
        try {
            response = await fetch(sameSite(url), {
                method:"POST", mode:"same-origin", redirect:"error", body:data,
                signal:AbortSignal.any([signal, timeout]),
                headers:{"X-CSRFToken":csrf, "X-Requested-With":"XMLHttpRequest"}
            });
            const result = await response.json();
            if (response.ok) return result;
            publication.textContent = typeof result?.error === "string" && result.error.trim()
                ? result.error.trim().slice(0, 240) : httpError(response.status);
        } catch {
            signal.throwIfAborted();
            publication.textContent = timeout.aborted ? "Время ожидания ответа сайта истекло."
                : response ? httpError(response.status) : "Нет ответа от сайта. Проверьте соединение.";
        }
        const error = new Error(publication.textContent);
        error.publicMessage = error.message;
        error.status = response?.status;
        error.retryable = !response || [408,500,502,503,504].includes(response.status);
        throw error;
    }

    function httpError(status) {
        return ({
            403:"Сайт отклонил запрос. Проверьте вход в аккаунт в другой вкладке.",
            413:"Мульт слишком большой для сервера. Попробуйте уменьшить число кадров.",
            429:"Слишком много запросов. Попробуйте позже."
        }[status] || "Сайт не подтвердил сохранение (HTTP " + status + ").");
    }

    // The server can validate PCM duration even for live WebM without a duration tag.
    async function publicationAudio(file) {
        const header=new DataView(await file.slice(0,4).arrayBuffer());
        if (header.getUint32(0)!==0x1a45dfa3) return file;
        const ctx=new OfflineAudioContext(2,1,44100);
        const pcm=await ctx.decodeAudioData(await file.arrayBuffer());
        const channels=pcm.numberOfChannels, size=pcm.length*channels*2;
        if (size>64*1024*1024) throw audioLimit();
        const data=new DataView(new ArrayBuffer(44+size));
        const word=(i,n)=>data.setUint16(i,n,true);
        const int=(i,n)=>data.setUint32(i,n,true);
        data.setUint32(0,0x52494646);
        int(4,36+size);
        data.setUint32(8,0x57415645);
        data.setUint32(12,0x666d7420);
        int(16,16);
        word(20,1);
        word(22,channels);
        int(24,pcm.sampleRate);
        int(28,pcm.sampleRate*channels*2);
        word(32,channels*2);
        word(34,16);
        data.setUint32(36,0x64617461);
        int(40,size);
        for (let c=0;c<channels;c++) {
            const samples=pcm.getChannelData(c);
            for (let i=0;i<samples.length;i++)
                data.setInt16(44+2*(i*channels+c),Math.max(-32768,Math.min(32767,samples[i]*32768)),true);
        }
        return new Blob([data],{type:"audio/wav"});
    }

    function audioLimit() {
        const message = "Размер озвучки превышает 64 МиБ. Сократите запись.";
        return Object.assign(new Error(message), {publicMessage:message});
    }

    let publishedSound = config.publishedSound === true;
    let soundError = "";
    const transport = {
        async begin({signal}) {
            if (blocked) throw Object.assign(new Error(blocked), {publicMessage:blocked});
            publication.textContent = "";
            destination = null;
            const data = new FormData();
            data.set("action","begin");
            const reply = await post(mount.dataset.uploadUrl, data, signal);
            soundError = reply.soundError;
            return reply;
        },
        part({batch,index,image,signal}) {
            const data = new FormData();
            const account = document.getElementById("afx-mount")?.dataset.account;
            if (account) data.set("expected_account", account);
            data.set("batch",batch);
            data.set("part",String(index));
            data.set("png",image,"frame.png");
            return post(mount.dataset.uploadUrl, data, signal);
        },
        async finish({batch,frames,metadata,signal,baseRevision}) {
            if (blocked) throw Object.assign(new Error(blocked), {publicMessage:blocked});
            if ((baseRevision && baseRevision !== revision) ||
                (!revision && frames.some(index => index >= 0)))
                recovery("Исходная версия не совпадает. Запись остановлена.", revision && endpoint);
            const data = new FormData();
            const account = document.getElementById("afx-mount")?.dataset.account;
            if (account) data.set("expected_account", account);
            data.set("batch",batch);
            data.set("frame_plan",JSON.stringify(frames));
            data.set("revision",revision);
            const draft = document.getElementById("publish-draft");
            if (draft) data.set("is_draft", draft.checked ? "1" : "0");
            data.set("title",metadata.title);
            data.set("description",metadata.description);
            data.set("tags",JSON.stringify(metadata.tags));
            data.set("fps",String(metadata.fps));
            if (["1.2","1.3"].includes(editor.formatVersion)) {
                data.set("layers",new Blob([JSON.stringify(metadata.layers ?? null)],
                    {type:"application/json"}),"layers.json");
            }
            if (["1.1","1.2","1.3"].includes(editor.formatVersion)) {
                const sound=metadata.sound;
                if (sound && !publishedSound) {
                    const message = soundError || (!window.confirm("Списать 5000 листиков за озвучку и опубликовать мульт?")
                        ? "Публикация отменена. Листики не списаны." : "");
                    if (message) {
                        publication.textContent = message;
                        throw Object.assign(new Error(message), {publicMessage:message});
                    }
                }
                data.set("sound",JSON.stringify(sound ? {...sound,files:sound.files.length} : null));
                let total=0;
                for (const file of sound?.files ?? []) {
                    signal.throwIfAborted();
                    const upload = await publicationAudio(file).catch(error => {
                        signal.throwIfAborted();
                        if (error.publicMessage) throw error;
                        const message = "Не удалось прочитать озвучку. Проверьте запись.";
                        throw Object.assign(new Error(message), {publicMessage:message});
                    });
                    if ((total+=upload.size)>64*1024*1024) throw audioLimit();
                    data.append("audio",upload,"audio.bin");
                }
            }
            data.set("frame_backgrounds",JSON.stringify(metadata.frameBackgrounds));
            if (!revision && config.continuation) data.set("continuation_of",String(config.continuation));
            try {
                const reply = await post(endpoint, data, signal);
                signal.throwIfAborted();
                if (reply.verified_frames !== frames.length || typeof reply.redirect_url !== "string")
                    throw new Error("Нет подтверждения записи кадров.");
                destination = sameSite(reply.redirect_url);
                const result = {verifiedFrames:reply.verified_frames};
                if (config.owner === "guest") {
                    blocked = "Гостевая публикация уже сохранена. Проверьте опубликованный мульт.";
                    return result;
                }
                if (typeof reply.revision !== "string" || !reply.revision.trim() ||
                    reply.revision.length > 256 || reply.revision === revision ||
                    typeof reply.edit_url !== "string") throw new Error();
                const edit = sameSite(reply.edit_url);
                if (revision && edit.pathname !== new URL(endpoint).pathname) throw new Error();
                if (baseRevision) result.baseRevision = reply.revision;
                else if (revision && editor.apiVersion === "1.2")
                    blocked = "Эта версия редактора не поддерживает повторную правку без перезагрузки.";
                endpoint = edit.href;
                revision = reply.revision;
                publishedSound = reply.publishedSound === true;
                return result;
            } catch (error) {
                if (error.status === 409)
                    recovery(error.publicMessage || "Мульт изменился. Сравните изменения с актуальной версией.", endpoint, "SOURCE_CHANGED");
                if ([400,402,413,429].includes(error.status)) throw error;
                const reason = error.publicMessage || "Сайт не подтвердил публикацию всех кадров.";
                recovery(reason.slice(0, 170) + " Повторная отправка остановлена. Проверьте профиль.",
                    revision ? endpoint : destination?.href);
            }
        }
    };

    editor = document.createElement("animate-fx");
    if (!/^1\.(?:[2-9]|[1-9]\d+)$/.test(editor.apiVersion)) {
        status.textContent = "Для этой страницы требуется AFX API 1.2. Обновите страницу.";
        return;
    }
    editor.appearance = {theme:"dark"};
    const guest = config.owner === "guest";
    const handoff = Number(editor.apiVersion.split(".")[1]) >= 11;
    editor.features = {
        importFile:!guest, exportFile:!guest && !config.continuation,
        ...(handoff ? {requestImport:guest, requestExport:guest && !config.continuation} : {})
    };
    editor.draftContext = {
        owner:config.owner, project:config.project,
        ...(handoff && config.recover ? {recover:config.recover} : {})
    };
    if (handoff && guest) {
        const dialog = document.getElementById("afx-registration");
        const link = document.getElementById("afx-register-link");
        const notice = document.getElementById("afx-registration-status");
        let saving = false;
        editor.addEventListener("afx-file-request", () => {
            notice.textContent = "";
            if (!dialog.open) dialog.showModal();
        });
        link.addEventListener("click", async event => {
            event.preventDefault();
            if (saving) return;
            saving = true;
            notice.textContent = "Сохраняем черновик…";
            try {
                const draft = await editor.saveDraft();
                const url = sameSite(link.href);
                url.searchParams.set("draft", draft.id);
                url.searchParams.set("version", draft.version);
                if (config.continuation) url.searchParams.set("continue", config.continuation);
                if (dialog.open) location.assign(url);
            } catch {
                notice.textContent = "Не удалось сохранить черновик. Не закрывай редактор и попробуй ещё раз.";
            } finally {
                saving = false;
            }
        });
    }
    editor.addEventListener("afx-draft-recovered", () => {
        const url = new URL(location.href);
        url.searchParams.delete("recover");
        history.replaceState(history.state, "", url);
    });
    editor.transport = transport;
    applyTheme(document.documentElement.dataset.siteTheme);
    if (config.source !== null) {
        try {
            const purpose = config.continuation ? "continue" : "edit";
            const source = {...PpaaaaaAnimationSource(config.source, purpose)};
            if (purpose === "edit" && source.revision !== config.revision) throw new Error();
            if (config.hasLayers) {
                if (!["1.2","1.3"].includes(editor.formatVersion)) throw new Error();
                source.getLayers = async signal => {
                    const url = sameSite(config.source.url);
                    url.searchParams.set("purpose",purpose);
                    url.searchParams.set("version",source.revision);
                    url.searchParams.set("index","0");
                    url.searchParams.set("layers","1");
                    const response = await fetch(url,{
                        signal,mode:"same-origin",redirect:"error",cache:"no-store"
                    });
                    if (!response.ok) throw new Error();
                    return response.json();
                };
            }
            editor.loadingMode = "progressive";
            editor.project = {...source, metadata:config.metadata, editableOriginal:purpose === "edit"};
        } catch {
            status.textContent = "Не удалось открыть исходный мульт. Обновите страницу.";
            return;
        }
        // Never allow a failed edit load to overwrite the original with a blank.
        editor.inert = true;
        editor.addEventListener("afx-project-ready", () => {
            editor.inert = false;
            status.hidden = true;
        }, {once:true});
    }
    editor.addEventListener("afx-frame-error", event => {
        if (event.detail.retryable && !editor.frameCount) {
            editor.inert = false;
            status.hidden = true;
        }
    });
    editor.addEventListener("afx-ready", () => { if (!editor.inert) status.hidden = true; });
    editor.addEventListener("afx-error", event => {
        if (editor.inert) {
            status.textContent = event.detail.code === "SOURCE_CHANGED"
                ? "Исходный мульт изменился. Обновите страницу."
                : "Не удалось открыть исходный мульт. Обновите страницу.";
        }
    });
    editor.addEventListener("afx-publish-complete", event => {
        if (event.detail.dirty || editor.dirty) {
            publication.textContent = "Мульт опубликован. В редакторе остались более свежие изменения.";
            if (blocked) {
                publication.append(" " + blocked + " Сохраните локальную копию, если доступно. ");
                const link = document.createElement("a");
                link.href = destination.href;
                link.target = "_blank";
                link.rel = "noopener";
                link.textContent = "Открыть опубликованный мульт";
                publication.append(link);
            }
        } else if (destination) location.assign(destination.href);
    });
    const option = document.getElementById("draft-option");
    editor.append(document.getElementById("afx-information"));
    if (option && Number(editor.apiVersion.split(".")[1]) >= 12) {
        option.slot = "publication-options";
        editor.append(option);
    }
    mount.append(editor);
})();
