(() => {
  const root = document.getElementById("draft-list");
  function fail() {
    root.textContent = "Хранилище браузера недоступно.";
  }
  try {
    const open = indexedDB.open("ppaaaaa-wiki-drafts", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("articles");
    open.onerror = fail;
    open.onsuccess = () => {
      const db = open.result;
      const prefix = root.dataset.owner + ":";
      const cursor = db
        .transaction("articles")
        .objectStore("articles")
        .openCursor(IDBKeyRange.bound(prefix, prefix + "\uffff"));
      cursor.onerror = fail;
      cursor.onsuccess = () => {
        const c = cursor.result;
        if (!c) {
          if (!root.children.length) root.textContent = "Черновиков пока нет.";
          return;
        }
        const d = c.value,
          key = c.key;
        const box = document.createElement("div");
        box.className = "card card-body mb-2";
        const link = document.createElement("a");
        link.textContent =
          (d.title || d.label || "Статья") +
          " · " +
          new Date(d.saved).toLocaleString("ru");
        if (d.url?.startsWith("/wiki/")) link.href = d.url;
        const download = document.createElement("a");
        download.textContent = "Скачать Markdown";
        download.href = URL.createObjectURL(
          new Blob([d.text], { type: "text/markdown" }),
        );
        download.download = "Черновик.md";
        const remove = document.createElement("button");
        remove.className = "btn btn-outline-danger align-self-start";
        remove.textContent = "Удалить";
        remove.onclick = () => {
          if (!confirm("Удалить локальную копию?")) return;
          const tx = db.transaction("articles", "readwrite");
          const store = tx.objectStore("articles");
          const get = store.get(key);
          get.onsuccess = () => {
            if (get.result?.version === d.version) store.delete(key);
          };
          tx.oncomplete = () => location.reload();
        };
        box.append(link, download, remove);
        root.append(box);
        c.continue();
      };
    };
  } catch {
    fail();
  }
})();
