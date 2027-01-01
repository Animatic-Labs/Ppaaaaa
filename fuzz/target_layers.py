"""Atheris-цель: разбор слоёв из загрузки редактора."""
import sys

import harness

_layers = None


def load():
    global _layers
    harness.setup()
    from cartoons import layers
    _layers = layers


def test_one_input(data):
    if _layers is None:
        load()
    request = harness.Request({}, {"layers": harness.Upload(data)})
    try:
        _layers.read(request, [harness.PNG_URL], False)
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
