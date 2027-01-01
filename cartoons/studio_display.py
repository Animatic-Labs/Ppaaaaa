import re
from collections import Counter

from django.contrib.auth.models import User

from .models import Cartoon

HINTS = {
    "admission": (
        "Определяет, можно ли вступить сразу, подать заявку или "
        "ждать приглашения."
    ),
    "method": (
        "Как команда выберет следующего директора после "
        "окончания срока."
    ),
    "term": (
        "Сколько дней директор управляет студией до очередной " "смены."
    ),
    "voters": "Кто получит голос при открытии нового голосования.",
    "tenure": (
        "Сколько дней нужно быть в команде для голосования. При "
        "открытом приёме минимум 7 дней."
    ),
    "threshold": (
        "Доля голосов за предложение среди проголосовавших. "
        "Участвовать должна хотя бы половина избирателей."
    ),
    "hours": (
        "Сколько часов есть на решение после открытия " "голосования."
    ),
    "limit": (
        "Общий лимит трат студии за последние семь дней. 0 "
        "запрещает расходы, -1 снимает ограничение."
    ),
    "publishing": "Кто может публиковать мульты от имени студии.",
    "team": "Кто приглашает, принимает и исключает участников.",
    "chat": (
        "Кто может скрывать сообщения и ограничивать участие в " "чате."
    ),
    "money": (
        "Кто решает, на какие медали и козырные места тратить " "листики."
    ),
    "works": (
        "Кто закрепляет мульты, отправляет их в архив и "
        "возвращает в альбом."
    ),
    "look": (
        "Кто меняет описание, аватар и оформление страницы " "студии."
    ),
    "roles": (
        "Кто назначает участникам должности и меняет их " "полномочия."
    ),
    "rules": (
        "Кто меняет правила студии и принимает решение о " "закрытии."
    ),
}


def help_rules(form):
    for name, field in form.fields.items():
        field.help_text = HINTS[name]
        value = form[name].value()
        field.display = dict(getattr(field, "choices", [])).get(
            value, value
        )


def prepare(items):
    for p in items:
        data = p.data
        args = data.get("args", {})
        title, _, result = p.text.rpartition(" - ")
        p.result = data.get("outcome", "")
        if not p.ends and result in (
            "Принято",
            "Не принято",
            "Не удалось выполнить",
            "Начато голосование",
            "Второй тур",
            "Директор выбран",
            "Выбран художник месяца",
        ):
            p.result = result
        else:
            title = p.text
        p.failed = p.result in ("Не принято", "Не удалось выполнить")
        p.label, *parts = title.split(" · ")
        p.person = args.get("person")
        p.work_id = args.get("avatar_id")
        if data.get("op") != "hide":
            p.work_id = args.get("id", p.work_id)
        if not data and parts and re.fullmatch(r"№\d{1,18}", parts[0]):
            if p.label != "Скрыть сообщение":
                p.work_id = int(parts.pop(0)[1:])
        if p.work_id and args.get("id") and parts:
            parts.pop(0)
        if p.person or p.work_id:
            parts = [
                v
                for v in parts
                if not v.startswith(("@", "№"))
                and v != "Мульт"
                and not v.startswith("Аватарка - ")
            ]
        p.details = parts
        p.tally = Counter(data.get("votes", {}).values())
        p.scores = [
            (v, p.tally[k]) for k, v in data.get("options", {}).items()
        ]
    works = (
        Cartoon.objects.visible()
        .filter(is_draft=False)
        .in_bulk({p.work_id for p in items if p.work_id})
    )
    people = User.objects.in_bulk({p.person for p in items if p.person})
    for p in items:
        p.work = works.get(p.work_id)
        p.target = people.get(p.person)
        p.face = p.target or p.author
