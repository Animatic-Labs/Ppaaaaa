from django import template

from cartoons.medals import prepare_stacks

register = template.Library()


@register.filter
def with_medals(rows, kind=""):
    rows = list(rows)
    if kind == "grid":
        prepare_stacks([row[0] for row in rows])
    elif kind == "daily":
        prepare_stacks([entry.cartoon for entry in rows])
    else:
        prepare_stacks(rows)
    return rows


@register.simple_tag
def medal_stack(cartoon):
    if not hasattr(cartoon, "medal_stack"):
        prepare_stacks([cartoon])
    return cartoon.medal_stack
