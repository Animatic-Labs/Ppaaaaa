import {
  Editor,
  rootCtx,
  defaultValueCtx,
  editorViewCtx,
  parserCtx,
} from "@milkdown/kit/core";
import {
  commonmark,
  toggleStrongCommand,
  toggleEmphasisCommand,
  toggleInlineCodeCommand,
  toggleBlockquoteCommand,
  toggleBulletListCommand,
  toggleOrderedListCommand,
  insertHrCommand,
  createCodeBlockCommand,
} from "@milkdown/kit/preset/commonmark";
import {
  gfm,
  toggleStrikethroughCommand,
  insertTableCommand,
  addRowAfterCommand,
  addColAfterCommand,
} from "@milkdown/kit/preset/gfm";
import { history } from "@milkdown/kit/plugin/history";
import { undo, redo, closeHistory } from "@milkdown/kit/prose/history";
import { setBlockType } from "@milkdown/kit/prose/commands";
import { $node, $remark, callCommand, getMarkdown } from "@milkdown/kit/utils";

const $ = (s) => document.querySelector(s),
  make = (t) => document.createElement(t);
const root = $("#workshop"),
  config = root.dataset,
  form = $("#send");
const sample = JSON.parse($("#original").textContent);
const target = /^[\p{L}\p{M}\d _().#-]{1,120}$/u;
const valid = (id) => /^[1-9]\d{0,14}$/.test(id);
function cards(ids) {
  const el = make("div");
  el.className = "gallery";
  el.textContent = "Загрузка мультов…";
  const query = new URLSearchParams(ids.map((id) => ["id", id]));
  setTimeout(async () => {
    if (!el.isConnected) return;
    try {
      const response = await fetch(config.cards + "?" + query, {
        redirect: "error",
      });
      if (!response.ok) throw Error();
      el.innerHTML = await response.text();
      if (!el.querySelector(".cartoon-card"))
        el.textContent = "Мульты не найдены";
    } catch {
      el.textContent = "Не удалось загрузить превью";
    }
  }, 250);
  return el;
}
const syntax = $remark("wikiSyntax", () => () => (tree, file) => {
  function walk(node) {
    if (
      !node.children ||
      ["link", "linkReference", "definition"].includes(node.type)
    )
      return;
    node.children = node.children.flatMap((n) => {
      if (n.type === "image" && !/^\/wiki\/special\/files\/\d+$/.test(n.url))
        return [{ type: "text", value: n.alt || "Изображение" }];
      if (n.type === "paragraph") {
        const raw = n.position
          ? String(file).slice(n.position.start.offset, n.position.end.offset)
          : n.children.map((c) => c.value).join(" ");
        const match = raw.match(
          /^:::cartoons ((?:[1-9]\d{0,14} ){0,11}[1-9]\d{0,14})\s+:::$/,
        );
        if (match) return [{ type: "cartoons", value: match[1] }];
      }
      if (n.type !== "text") {
        walk(n);
        return [n];
      }
      const out = [];
      let i = 0;
      for (const m of n.value.matchAll(
        /\[\[([^\[\]\n|]+)(?:\|([^\[\]\n|]+))?\]\]/g,
      )) {
        if (!target.test(m[1])) continue;
        if (i < m.index)
          out.push({ type: "text", value: n.value.slice(i, m.index) });
        out.push({ type: "wiki", value: m[0].slice(2, -2) });
        i = m.index + m[0].length;
      }
      if (!i) return [n];
      if (i < n.value.length)
        out.push({ type: "text", value: n.value.slice(i) });
      return out;
    });
  }
  walk(tree);
});
function atom(name) {
  const inline = name === "wiki";
  return $node(name, () => ({
    group: inline ? "inline" : "block",
    inline,
    atom: true,
    selectable: true,
    draggable: true,
    attrs: { value: { default: "" } },
    toDOM(node) {
      const value = node.attrs.value;
      const el = inline ? make("a") : cards(value.split(" "));
      el.dataset.kind = name;
      el.contentEditable = "false";
      el.title = "Нажмите, чтобы изменить";
      if (inline) {
        const [page, label] = value.split("|");
        el.className = "wiki";
        el.textContent = label || page;
        el.title = page;
        el.href =
          "/wiki/" +
          page
            .split("#")
            .map((s) => encodeURIComponent(s.replaceAll(" ", "_")))
            .join("#");
      }
      return el;
    },
    parseMarkdown: {
      match: (n) => n.type === name,
      runner: (state, n, type) => state.addNode(type, { value: n.value }),
    },
    toMarkdown: {
      match: (n) => n.type.name === name,
      runner: (state, n) =>
        state.addNode(
          "html",
          undefined,
          inline
            ? "[[" + n.attrs.value + "]]"
            : ":::cartoons " + n.attrs.value + "\n:::",
        ),
    },
  }));
}
const editor = Editor.make()
  .config((ctx) => {
    ctx.set(rootCtx, $("#editor"));
    ctx.set(defaultValueCtx, expand(original));
  })
  .use(commonmark)
  .use(gfm)
  .use(history)
  .use(syntax)
  .use(atom("wiki"))
  .use(atom("cartoons"))
  .use($prose(() => enhancements()));
const dialog = $("#insert"),
  first = $("#insert input"),
  second = $("#insert label+label input"),
  source = $("#source");
let view,
  kind,
  pos,
  mode = "visual",
  initial,
  original = sample;
const get = () => compact(editor.action(getMarkdown()));
const read = () =>
  mode === "md" ? source.value : view.state.doc.eq(initial) ? original : get();
function parseIds() {
  const ids = first.value
    .trim()
    .split(/[\s,]+/)
    .map(
      (x) =>
        x.match(
          /^(?:https:\/\/ppaaaaa\.ru\/cartoon\/)?([1-9]\d{0,14})\/?$/,
        )?.[1],
    );
  if (ids.length > 12 || !ids.every(valid))
    throw Error("Укажите до 12 номеров или ссылок с ppaaaaa.ru.");
  return ids;
}
function feedback() {
  $("#insert output").textContent = "";
  $("#sample").replaceChildren();
  if (kind === "cartoons" && first.value.trim()) {
    try {
      $("#sample").append(cards(parseIds()));
    } catch (e) {
      $("#insert output").textContent = e.message;
    }
  }
}
function openBox(type, at = null) {
  kind = type;
  pos = at;
  const node = at === null ? null : view.state.doc.nodeAt(at);
  const { from, to } = view.state.selection;
  const selected = view.state.doc.textBetween(from, to, " ").slice(0, 120);
  const [v, label] = node?.attrs.value.split("|") || [];
  const group = kind === "cartoons",
    wiki = kind === "wiki";
  $("dialog h2").textContent = group
    ? "Карточки мультов"
    : wiki
      ? "Ссылка Вики"
      : "Внешняя ссылка";
  $("dialog p").textContent = group
    ? "Через пробел, до 12 мультов."
    : wiki
      ? "Укажите название статьи. Для раздела добавьте # и заголовок."
      : "Поддерживаются ссылки HTTPS.";
  $("#insert label span").textContent = group
    ? "Ссылки или номера"
    : wiki
      ? "Статья"
      : "Адрес";
  first.placeholder = group
    ? "https://ppaaaaa.ru/cartoon/2/"
    : wiki
      ? "История сайта"
      : "https://";
  first.value = v || (wiki && target.test(selected) ? selected : "");
  second.parentElement.hidden = group;
  second.value = node ? label || "" : selected;
  $("#remove").hidden = !node;
  $("#insert .primary").textContent = node ? "Применить" : "Вставить";
  feedback();
  dialog.showModal();
  first.focus();
  first.select();
}
first.oninput = feedback;
$("#cancel").onclick = () => dialog.close();
dialog.onclose = () => {
  $("#sample").replaceChildren();
  view.focus();
};
function commit(remove = false) {
  const { state } = view,
    tr = closeHistory(state.tr);
  if (remove) tr.delete(pos, pos + 1);
  else {
    const a = first.value.trim(),
      b = second.value.trim();
    if (kind === "external") {
      if (!/^https:\/\//i.test(a)) throw Error("Нужен адрес HTTPS.");
      const url = new URL(a);
      if (url.username || url.password) throw Error("Уберите данные входа.");
      tr.replaceSelectionWith(
        state.schema.text(b || a, [
          state.schema.marks.link.create({ href: url.href }),
        ]),
        false,
      );
    } else {
      if (kind === "wiki" && (!target.test(a) || /[\[\]|*_`~\\<>]/.test(b)))
        throw Error("Проверьте название и подпись. Используйте обычный текст.");
      const value =
        kind === "cartoons"
          ? parseIds().join(" ")
          : a + (b && b !== a ? "|" + b : "");
      const node = state.schema.nodes[kind].create({ value });
      if (pos === null) tr.replaceSelectionWith(node, false);
      else tr.replaceWith(pos, pos + 1, node);
    }
  }
  if (!tr.docChanged) throw Error("Выберите другое место в тексте.");
  view.dispatch(tr.scrollIntoView());
  dialog.close();
}
$("#insert form").onsubmit = (e) => {
  e.preventDefault();
  try {
    commit();
  } catch (err) {
    $("#insert output").textContent = err.message;
  }
};
$("#remove").onclick = () => commit(true);
const nav = $(".toolbar");
function button(text, title, action) {
  const el = make("button");
  el.type = "button";
  el.textContent = text;
  el.title = title;
  el.setAttribute("aria-label", title);
  el.onmousedown = (e) => e.preventDefault();
  el.onclick = () => {
    view.focus();
    action();
  };
  nav.append(el);
}
const cmd = (c) => () => editor.action(callCommand(c.key));
function tools() {
  button("↶", "Отменить", () => undo(view.state, view.dispatch));
  button("↷", "Повторить", () => redo(view.state, view.dispatch));
  const select = make("select");
  select.ariaLabel = "Стиль блока";
  [
    "Текст",
    "Заголовок 1",
    "Заголовок 2",
    "Заголовок 3",
    "Заголовок 4",
    "Заголовок 5",
    "Заголовок 6",
  ].forEach((t, i) => select.add(new Option(t, i)));
  select.onchange = () => {
    const level = Number(select.value),
      nodes = view.state.schema.nodes;
    setBlockType(
      level ? nodes.heading : nodes.paragraph,
      level ? { level } : {},
    )(view.state, view.dispatch);
    view.focus();
  };
  nav.append(select);
  for (const [t, h, c] of [
    ["Ж", "Полужирный", toggleStrongCommand],
    ["К", "Курсив", toggleEmphasisCommand],
    ["S", "Зачёркнутый", toggleStrikethroughCommand],
    ["‹›", "Код", toggleInlineCodeCommand],
    ["• ≡", "Список", toggleBulletListCommand],
    ["1.", "Нумерация", toggleOrderedListCommand],
    ["❞", "Цитата", toggleBlockquoteCommand],
    ["{ }", "Блок кода", createCodeBlockCommand],
    ["━", "Разделитель", insertHrCommand],
    ["▦", "Таблица", insertTableCommand],
    ["+↧", "Добавить строку", addRowAfterCommand],
    ["+↦", "Добавить столбец", addColAfterCommand],
  ])
    button(t, h, cmd(c));
  button("↗", "Внешняя ссылка", () => openBox("external"));
  button("Вики", "Ссылка Вики", () => openBox("wiki"));
  button("@", "Упомянуть пользователя", () => {
    view.dispatch(view.state.tr.insertText("@"));
    suggest(view);
  });
  button("▧", "Изображение", () => showPhoto());
  button("＋ Мульт", "Вставить мульт", () => openBox("cartoons"));
  function sync() {
    const p = view.state.selection.$from.parent;
    select.value = p.type.name === "heading" ? p.attrs.level : 0;
    const marks = view.state.storedMarks || view.state.selection.$from.marks();
    ["strong", "emphasis", "strike_through", "inlineCode"].forEach((k, i) =>
      nav.children[i + 3].classList.toggle(
        "on",
        marks.some((m) => m.type.name === k),
      ),
    );
  }
  document.addEventListener("selectionchange", sync);
  nav.addEventListener("click", sync);
}
function change(next) {
  if (mode === next) return;
  if (mode === "md" && source.value !== original) {
    const doc = editor.action((ctx) =>
      ctx.get(parserCtx)(expand(source.value)),
    );
    if (!doc) return;
    view.dispatch(
      closeHistory(
        view.state.tr.replaceWith(0, view.state.doc.content.size, doc.content),
      ),
    );
    original = source.value;
    initial = view.state.doc;
  }
  if (next === "md") {
    source.value = read();
    original = source.value;
    initial = view.state.doc;
  }
  mode = next;
  source.hidden = next !== "md";
  $("#editor").hidden = next === "md";
  nav.hidden = next !== "visual";
  view.setProps({ editable: () => mode === "visual" });
  document.body.dataset.mode = mode;
  $("#choices").hidden = true;
  outline();
  for (const el of document.querySelectorAll(".modes button"))
    el.classList.toggle("on", el.id === mode);
  $("#status").textContent =
    mode === "preview"
      ? "Просмотр без редактирования"
      : mode === "md"
        ? "Исходный текст"
        : "Нажмите на карточку или ссылку для правки";
}
async function start() {
  await restore();
  await editor.create();
  view = editor.action((ctx) => ctx.get(editorViewCtx));
  initial = view.state.doc;
  tools();
  $("#status").textContent = "Нажмите на карточку или ссылку для правки";
  for (const b of document.querySelectorAll(".modes button"))
    b.onclick = () => change(b.id);
  $("#editor").onclick = (e) => {
    const el = e.target.closest("[data-kind]");
    if (e.target.closest("a")) e.preventDefault();
    if (!el || mode !== "visual") return;
    view.state.doc.descendants((node, at) => {
      if (node.type.name === el.dataset.kind && view.nodeDOM(at) === el)
        openBox(el.dataset.kind, at);
    });
  };
  $("#save").onclick = () => {
    const a = make("a");
    a.href = URL.createObjectURL(new Blob([read()], { type: "text/markdown" }));
    a.download = "Вики.md";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  setup();
  $("#publish").disabled = false;
  window.ready = true;
}
import { $prose } from "@milkdown/kit/utils";
import { Plugin } from "@milkdown/kit/prose/state";
import { Decoration, DecorationSet } from "@milkdown/kit/prose/view";
let profiles = [],
  lookupTimer;
const popup = $("#choices"),
  notice = $("#state");
let selected = 0,
  choose,
  db,
  version = 0,
  dirty = false,
  timer,
  sequence = 0;
const key = config.owner + ":" + config.draft;
function expand(text) {
  return text.replace(/\(wiki-file:(\d+)\)/g, "(/wiki/special/files/$1)");
}
function compact(text) {
  return text.replace(/\(\/wiki\/special\/files\/(\d+)\)/g, "(wiki-file:$1)");
}
function suggest(v, loaded = false) {
  clearTimeout(lookupTimer);
  popup.hidden = true;
  const { empty, $from, from } = v.state.selection;
  if (
    !empty ||
    mode !== "visual" ||
    $from.parent.type.spec.code ||
    $from.marks().some((m) => m.type.spec.code || m.type.name === "link")
  )
    return;
  const m = $from.parent
    .textBetween(0, $from.parentOffset, "", " ")
    .match(/(?:^|[^\p{L}\d_@])@([\p{L}\d_]*)$/u);
  if (!m) return;
  if (!loaded) {
    if (!m[1]) return;
    lookupTimer = setTimeout(async () => {
      try {
        const res = await fetch(
          config.users + "?q=" + encodeURIComponent(m[1]),
        );
        const data = await res.json();
        profiles = data.users.map((u) => [
          u.id,
          u.name,
          u.badge === "fan" ? "fan" : u.badge ? "🎃" : "",
          "var(--bs-link-color)",
        ]);
        suggest(v, true);
      } catch {
        popup.hidden = true;
      }
    }, 220);
    return;
  }
  const matches = profiles.filter((r) =>
    r.slice(0, 2).some((s) => s.toLowerCase().startsWith(m[1].toLowerCase())),
  );
  if (!matches.length) return;
  selected = 0;
  popup.replaceChildren();
  choose = (i) => {
    const id = matches[i][0];
    popup.hidden = true;
    v.dispatch(
      v.state.tr
        .insertText("@" + id + " ", from - m[1].length - 1, from)
        .scrollIntoView(),
    );
    v.focus();
  };
  matches.forEach(([id, name, badge, color], i) => {
    const b = make("button");
    if (badge === "fan") {
      b.classList.add("fan-user");
      badge = "";
    }
    b.textContent = badge + " " + name + "  @" + id;
    b.style.color = color;
    b.onmousedown = (e) => e.preventDefault();
    b.onclick = () => choose(i);
    popup.append(b);
  });
  popup.firstChild.className = "on";
  const box = v.coordsAtPos(from);
  popup.hidden = false;
  popup.style.left =
    Math.max(4, Math.min(box.left, innerWidth - popup.offsetWidth - 8)) + "px";
  popup.style.top =
    Math.max(
      4,
      box.bottom + popup.offsetHeight + 6 > innerHeight
        ? box.top - popup.offsetHeight - 4
        : box.bottom + 4,
    ) + "px";
}
function enhancements() {
  return new Plugin({
    props: {
      decorations(state) {
        const list = [];
        state.doc.descendants((node, pos, parent) => {
          if (
            !node.isText ||
            parent.type.spec.code ||
            node.marks.some((m) => m.type.spec.code || m.type.name === "link")
          )
            return;
          for (const m of node.text.matchAll(
            /(?<![\p{L}\d_@])@([\p{L}\d_]+)(?![\p{L}\d_])/gu,
          )) {
            const profile = profiles.find(
              (r) => r[0].toLowerCase() === m[1].toLowerCase(),
            );
            if (!profile) continue;
            const [id, name, badge, color] = profile;
            const start = pos + m.index;
            list.push(
              Decoration.inline(start, start + m[0].length, {
                nodeName: "a",
                class: "mention",
                style: "color:" + color,
                href: "/user/" + encodeURIComponent(id) + "/",
                title: "@" + id,
                "data-display": badge + " " + name,
              }),
            );
          }
        });
        return DecorationSet.create(state.doc, list);
      },
      handleKeyDown(v, e) {
        if (popup.hidden) return false;
        if (e.key === "Escape") popup.hidden = true;
        else if (["Enter", "Tab"].includes(e.key)) choose(selected);
        else if (["ArrowDown", "ArrowUp"].includes(e.key)) {
          const n = popup.children.length;
          selected = (selected + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
          Array.from(popup.children).forEach((b, i) =>
            b.classList.toggle("on", i === selected),
          );
        } else return false;
        return true;
      },
    },
    view: () => ({
      update(v, prev) {
        if (!window.ready) return;
        if (prev.doc !== v.state.doc) {
          schedule();
          outline();
        }
        if (prev.doc !== v.state.doc || !prev.selection.eq(v.state.selection))
          suggest(v);
      },
    }),
  });
}
function outline() {
  const toc = $("#toc");
  toc.replaceChildren();
  if (mode === "md") {
    const doc = editor.action((ctx) =>
      ctx.get(parserCtx)(expand(source.value)),
    );
    doc?.descendants((n) => {
      if (n.type.name === "heading") add(n.attrs.level, n.textContent, null);
    });
  } else {
    view.state.doc.descendants((node, at) => {
      if (node.type.name === "heading") {
        const el = view.nodeDOM(at);
        add(node.attrs.level, el?.textContent || node.textContent, el);
      }
    });
  }
  function add(level, title, el) {
    const b = make("button");
    b.textContent = title || "Без названия";
    b.style.paddingLeft = 8 + 10 * (level - 1) + "px";
    b.disabled = !el;
    b.onclick = () => el.scrollIntoView({ block: "start", behavior: "smooth" });
    toc.append(b);
  }
  if (!toc.childElementCount) toc.textContent = "Добавьте заголовки";
}
function request(req) {
  return new Promise((ok, fail) => {
    req.onsuccess = () => ok(req.result);
    req.onerror = () => fail(req.error);
  });
}
function failure() {
  notice.textContent = "Не сохранено. Скачайте .md перед закрытием.";
  notice.className = "warn";
}
async function restore() {
  try {
    const open = indexedDB.open("ppaaaaa-wiki-drafts", 1);
    open.onupgradeneeded = () => open.result.createObjectStore("articles");
    db = await request(open);
    const data = await request(
      db.transaction("articles").objectStore("articles").get(key),
    );
    if (data) {
      version = data.version;
      original = data.text;
      if (form.elements.title) form.elements.title.value = data.title;
      form.elements.summary.value = data.summary;
      notice.textContent = "Черновик восстановлен";
    }
  } catch {
    failure();
  }
}
let chain = Promise.resolve(),
  sent = false;
function schedule() {
  if (sent) return;
  dirty = true;
  clearTimeout(timer);
  notice.textContent = "Есть изменения…";
  timer = setTimeout(() => save(), 850);
}
function save(remove = false) {
  clearTimeout(timer);
  chain = chain
    .then(async () => {
      if (!db) {
        failure();
        return;
      }
      if (!dirty && !remove) return;
      const data = {
        text: read(),
        url: location.pathname + location.search,
        saved: Date.now(),
        label: document.querySelector(".wiki h2")?.textContent,
        title: form.elements.title?.value || "",
        summary: form.elements.summary.value,
        version: version + 1,
      };
      dirty = false;
      const tx = db.transaction("articles", "readwrite"),
        store = tx.objectStore("articles");
      const current = await request(store.get(key));
      if ((current?.version || 0) !== version) {
        notice.textContent = "Конфликт вкладок. Скачайте свою копию.";
        return;
      }
      await new Promise((ok, fail) => {
        tx.oncomplete = ok;
        tx.onabort = () => fail(tx.error);
        if (remove) store.delete(key);
        else store.put(data, key);
      });
      version++;
      if (!dirty)
        notice.textContent =
          "Сохранено в " + new Date().toLocaleTimeString("ru");
    })
    .catch(failure);
  return chain;
}
function setup() {
  let delay;
  form.addEventListener("input", () => {
    schedule();
    clearTimeout(delay);
    if (mode === "md") delay = setTimeout(outline, 300);
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden && !sent) save();
  });
  window.addEventListener("pagehide", () => {
    if (!sent) save();
  });
  document.addEventListener("mousedown", (e) => {
    if (!popup.contains(e.target)) popup.hidden = true;
  });
  document.addEventListener("scroll", () => (popup.hidden = true));
  $("#discard").onclick = async () => {
    if (!confirm("Удалить локальный черновик и вернуть исходный текст?"))
      return;
    await save(true);
    location.reload();
  };
  form.onsubmit = async (e) => {
    e.preventDefault();
    const data = new FormData(form);
    data.set("text", read());
    $("#publish").disabled = true;
    root.inert = true;
    try {
      const res = await fetch(location.href, {
        method: "POST",
        body: data,
        redirect: "error",
        headers: { "X-Wiki": "editor" },
      });
      if (!res.ok) {
        const message = res.headers
          .get("content-type")
          ?.startsWith("text/plain")
          ? await res.text()
          : "Ошибка " + res.status;
        throw Error(message);
      }
      const { url } = await res.json();
      sent = true;
      await save(true);
      location.assign(url);
    } catch (err) {
      root.inert = false;
      $("#publish").disabled = false;
      alert(err.message + " Текст оставлен в редакторе.");
    }
  };
  outline();
}
let uploadFile;
const photo = $("#photo"),
  fileInput = $("#photo input"),
  alt = $("#alt"),
  picture = $("#photo img");
function showPhoto(file) {
  if (!photo.open) {
    fileInput.value = "";
    alt.value = "";
    photo.showModal();
  }
  loadPhoto(file);
}
async function loadPhoto(file) {
  uploadFile = file;
  const token = ++sequence;
  $("#put").disabled = true;
  picture.hidden = true;
  picture.removeAttribute("src");
  const message = $("#photo output");
  message.textContent = "";
  if (!file) return;
  try {
    if (file.size > 5 * 1024 * 1024) throw Error("Файл больше 5 МБ.");
    const bytes = new Uint8Array(await file.slice(0, 12).arrayBuffer());
    const sig = String.fromCharCode(...bytes);
    if (
      !sig.startsWith("\x89PNG\r\n\x1a\n") &&
      !sig.startsWith("\xff\xd8\xff") &&
      !(sig.startsWith("RIFF") && sig.slice(8) === "WEBP")
    )
      throw Error("Выберите PNG, JPEG или WebP.");
    const img = await createImageBitmap(file);
    try {
      if (token !== sequence) return;
      if (
        img.width * img.height > 12000000 ||
        Math.max(img.width, img.height) > 4096
      )
        throw Error("Максимум 12 Мп и 4096 пикселей по стороне.");
      const c = make("canvas"),
        scale = Math.min(1, 1600 / Math.max(img.width, img.height));
      c.width = Math.max(1, Math.round(img.width * scale));
      c.height = Math.max(1, Math.round(img.height * scale));
      c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
      picture.src = c.toDataURL("image/webp", 0.9);
      picture.hidden = false;
      $("#put").disabled = false;
    } finally {
      img.close();
    }
  } catch (e) {
    if (token === sequence)
      message.textContent =
        e.name === "Error" ? e.message : "Не удалось прочитать изображение.";
  }
}
fileInput.onchange = () => loadPhoto(fileInput.files[0]);
document.addEventListener(
  "paste",
  (e) => {
    const file = e.clipboardData?.files[0];
    if (!file || mode !== "visual" || dialog.open) return;
    e.preventDefault();
    showPhoto(file);
  },
  true,
);
$("#back").onclick = () => photo.close();
photo.onclose = () => {
  sequence++;
  view.focus();
};
$("#put").onclick = async () => {
  const data = new FormData();
  data.set("image", uploadFile);
  data.set("csrfmiddlewaretoken", form.elements.csrfmiddlewaretoken.value);
  $("#put").disabled = true;
  const token = sequence;
  try {
    const res = await fetch(config.upload, {
      method: "POST",
      body: data,
      redirect: "error",
    });
    if (!res.ok)
      throw Error(
        res.headers.get("content-type")?.startsWith("text/plain")
          ? await res.text()
          : "Ошибка загрузки",
      );
    const { id } = await res.json();
    if (token !== sequence) return;
    const node = view.state.schema.nodes.image.create({
      src: "/wiki/special/files/" + id,
      alt: alt.value.trim() || "Иллюстрация",
    });
    view.dispatch(
      closeHistory(view.state.tr)
        .replaceSelectionWith(node, false)
        .scrollIntoView(),
    );
    photo.close();
  } catch (err) {
    $("#photo output").textContent = err.message;
    $("#put").disabled = false;
  }
};
start().catch(() => {
  notice.textContent = "Не удалось открыть редактор. Обновите страницу.";
});
