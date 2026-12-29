"""Atheris-цель: серверный разбор PNG из кадра мульта."""
import sys

import harness

_codec = None


def load():
    global _codec
    harness.setup()
    from cartoons import ppaaaaa_export
    _codec = ppaaaaa_export


def test_one_input(data):
    if _codec is None:
        load()
    url = harness.png_url(data)
    try:
        size = _codec._frame_dimensions(url)
    except _codec.ExportError:
        return
    try:
        _codec._encode_frame(url, size)
    except _codec.ExportError:
        return


def main():
    import atheris
    import django  # noqa: F401 - поднимаем до инструментации
    with atheris.instrument_imports():
        load()
    atheris.Setup(sys.argv, test_one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
