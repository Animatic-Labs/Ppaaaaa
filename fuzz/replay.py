"""Прогон целей на фиксированных входах без Atheris."""
import json

import harness
import target_frame
import target_layers
import target_sound


def main():
    cases = [
        (target_frame.test_one_input, [harness.PNG, b"", b"not a png"]),
        (target_layers.test_one_input, [
            json.dumps(harness.LAYERS).encode("utf-8"), b"{", b"",
        ]),
        (target_sound.test_one_input, [
            json.dumps(harness.SOUND).encode("utf-8"), b"{", b"",
        ]),
    ]
    for function, inputs in cases:
        for data in inputs:
            function(data)
    print("ok")


if __name__ == "__main__":
    main()
