"""Atheris-цель: разбор звуковой дорожки при публикации."""
import sys

import harness

_sound = None


def load():
    global _sound
    harness.setup()
    from cartoons import sound
    _sound = sound


def test_one_input(data):
    if _sound is None:
        load()
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return
    request = harness.Request(
        {"sound": text}, {"audio": [harness.Upload(harness.WAV)]},
    )
    try:
        _sound.read_upload(request)
    except ValueError:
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
