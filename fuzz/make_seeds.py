"""Создаёт начальные корпуса для целей Atheris."""
import json
from pathlib import Path

import harness

HERE = Path(__file__).resolve().parent


def write(directory, name, data):
    target = HERE / directory
    target.mkdir(exist_ok=True)
    (target / name).write_bytes(data)


def main():
    write("corpus-frame", "seed.png", harness.PNG)
    write("corpus-layers", "seed.json",
          json.dumps(harness.LAYERS).encode("utf-8"))
    write("corpus-sound", "seed.json",
          json.dumps(harness.SOUND).encode("utf-8"))


if __name__ == "__main__":
    main()
