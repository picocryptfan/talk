"""level.py: distortion and a microphone that is too low are noticed, everything else is left alone."""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from level import Level  # noqa: E402

R = np.random.default_rng(3)


def way(db, speech=True, secs=5):
    lv = Level()
    for i in range(int(secs / 0.06)):
        t, on = (i * 960 + np.arange(960)) / 16000, speech and i % 20 > 6
        x = (np.sin(2 * np.pi * 300 * t) * 1.4 * on + R.normal(size=960) * 0.1) * 10 ** (db / 20)
        lv.feed((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes(), 0.9 if on else 0.05)
    assert lv.about()
    return lv.way()


assert [way(db) for db in (-60, -45, -30, -20, -8, 3, 20)] == ["up", None, None, None, None, "down", "down"]
assert way(-60, speech=False) is None and way(25, speech=False) == "down" and Level().way() is None
Level().feed(b"", None)
print("level: all passed", flush=True)
