import difflib
import re
from urllib.parse import quote

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils.html import escape, format_html
from django.utils.safestring import mark_safe
from markdown_it import MarkdownIt

from cartoons.templatetags.cartoon_tags import (
    cartoons,
    decorated_name,
    profile_url,
)
from .models import Name

MENTION = re.compile(r"(?<![\w@])@([\w-]{1,150})(?![\w-])")
INLINE = re.compile(
    r"\[\[([\w .()#-]{1,120})(?:\|([^\[\]\n]{1,120}))?\]\]"
    r"|(?<![\w@])@([\w-]{1,150})(?![\w-])"
)
GRID = re.compile(
    r":::cartoons ((?:[1-9]\d{0,14} ){0,11}[1-9]\d{0,14})\s+:::"
)


def people(names):
    return (
        get_user_model()
        .objects.filter(is_active=True, username__in=names)
        .select_related("preference")
    )


def render_text(text, request):
    md = MarkdownIt("commonmark", {"html": False, "maxNesting": 24}).enable(
        ["table", "strikethrough"]
    )
    md.validateLink = lambda url: url.startswith(
        ("https://", "http://", "#", "/wiki/", "wiki-file:")
    )
    users = {
        u.username.casefold(): u
        for u in people(MENTION.findall(text)[:100])
    }
    keys = [
        m[0].split("#")[0].replace("_", " ").casefold()
        for m in INLINE.findall(text)[:200]
        if m[0]
    ]
    pages = {
        n.key: n.page
        for n in Name.objects.filter(
            key__in=keys, page__deleted=False
        ).select_related("page")
    }

    def inline(value):
        out = []
        start = 0
        for match in INLINE.finditer(value):
            end = match.start()
            out.append(escape(value[start:end]))
            name, label, handle = match.groups()
            if handle:
                user = users.get(handle.casefold())
                if user:
                    out.append(
                        format_html(
                            '<a class="username-link" href="{}">{}</a>',
                            profile_url(user),
                            decorated_name(user),
                        )
                    )
                else:
                    out.append(escape(match[0]))
            else:
                target, _, anchor = name.partition("#")
                page = pages.get(target.replace("_", " ").casefold())
                url = (
                    page.url()
                    if page
                    else reverse("wiki:create") + "?title=" + quote(target)
                )
                if anchor and page:
                    url += "#wiki-" + quote(anchor.replace(" ", "_"))
                out.append(
                    format_html(
                        '<a class="{}" href="{}">{}</a>',
                        "" if page else "text-danger",
                        url,
                        label or name,
                    )
                )
            start = match.end()
        out.append(escape(value[start:]))
        return "".join(out)

    def image(tokens, idx, *args):
        token = tokens[idx]
        m = re.fullmatch(
            r"wiki-file:([0-9]{1,18})", token.attrGet("src") or ""
        )
        if not m:
            return escape(token.content)
        return format_html(
            '<img loading="lazy" class="img-fluid" src="{}" alt="{}">',
            reverse("wiki:image", args=[m[1]]),
            token.content,
        )

    md.renderer.rules["image"] = image
    tokens = md.parse(text)
    toc = []
    anchors = set()
    count = 0
    for i, token in enumerate(tokens):
        if token.type != "inline":
            continue
        prev = tokens[i - 1]
        if prev.type == "heading_open":
            title = token.content[:150]
            anchor = title.replace(" ", "_")
            if anchor in anchors:
                anchor += f"-{i}"
            anchors.add(anchor)
            prev.attrSet("id", "wiki-" + anchor)
            toc.append((anchor, title))
        grid = GRID.fullmatch(token.content)
        if grid and prev.type == "paragraph_open" and count < 10:
            count += 1
            prev.hidden = tokens[i + 1].hidden = True
            token.type = "html_block"
            token.content = cartoons({"request": request}, *grid[1].split())
            continue
        linked = False
        for part in token.children:
            if part.type == "link_open":
                linked = True
            elif part.type == "link_close":
                linked = False
            elif part.type == "text" and not linked:
                part.type = "html_inline"
                part.content = inline(part.content)
    return mark_safe(md.renderer.render(tokens, md.options, {})), toc


def compare(left, right):
    def tokens(text):
        return re.findall(r"\w+|\s+|[^\w\s]", text)

    a, b = tokens(left), tokens(right)
    if len(a) + len(b) > 12000:
        a, b = left.splitlines(True), right.splitlines(True)
    out = [[], []]
    for tag, i, j, k, l in difflib.SequenceMatcher(
        None, a, b
    ).get_opcodes():
        for side, chunk in enumerate([a[i:j], b[k:l]]):
            value = escape("".join(chunk))
            if tag != "equal" and value:
                value = format_html(
                    "<ins>{}</ins>" if side else "<del>{}</del>", value
                )
            out[side].append(value)
    return [mark_safe("".join(x)) for x in out]
