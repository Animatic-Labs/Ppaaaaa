"""Validate the optional editable layer stack before publication."""
import json

from .ppaaaaa_export import _frame_dimensions
from .utils import validate_frames

LIMIT = 32 * 1024 * 1024
# A 32 MiB JSON can contain thousands of tiny compressed full-size PNGs.
# Bound both the number of decodes and their total pixel work.
MAX_LAYER_CELLS = 4096
MAX_LAYER_PIXELS = 2_400_000_000
BLENDS = (
    "source-over", "multiply", "screen", "overlay", "darken", "lighten",
    "difference", "lighter",
)


def valid_layer(item):
    if not isinstance(item, dict) or set(item) != {
        "name", "visible", "locked", "opacity", "blend",
    }:
        return False
    name = item["name"]
    return (
        isinstance(name, str) and name.strip() and "\x00" not in name
        and len(name.encode("utf-16-le")) <= 120
        and type(item["visible"]) is bool and type(item["locked"]) is bool
        and type(item["opacity"]) is int and 0 <= item["opacity"] <= 100
        and item["blend"] in BLENDS
    )


def read(request, frames, previous):
    upload = request.FILES.get("layers")
    if upload is None:
        if previous:
            raise ValueError("This editor cannot preserve layers")
        return None
    if upload.size > LIMIT:
        raise ValueError("Layer file too large")
    try:
        data = json.loads(upload.read().decode("utf-8"))
    except RecursionError as exc:
        raise ValueError("Nested layer data") from exc
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) != {"stack", "rows"}:
        raise ValueError("Invalid layer data")
    stack, rows = data["stack"], data["rows"]
    if (not isinstance(stack, list) or not 1 <= len(stack) <= 16
            or not all(map(valid_layer, stack))
            or not isinstance(rows, list) or len(rows) != len(frames)):
        raise ValueError("Invalid stack")
    size = _frame_dimensions(frames[0])
    cell_pixels = size[0] * size[1]
    checked = set()
    for row in rows:
        if not isinstance(row, list) or len(row) != len(stack):
            raise ValueError("Invalid row")
        for cell in row:
            if cell is None:
                continue
            if not isinstance(cell, str) or _frame_dimensions(cell) != size:
                raise ValueError("Invalid layer image")
            if cell not in checked:
                if (len(checked) >= MAX_LAYER_CELLS
                        or (len(checked) + 1) * cell_pixels
                        > MAX_LAYER_PIXELS):
                    raise ValueError("Слишком много слоёв")
                if validate_frames([cell]):
                    raise ValueError("Invalid layer image")
                checked.add(cell)
    return data
