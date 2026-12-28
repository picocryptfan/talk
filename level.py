"""Watches how a microphone comes in: is it turned up so far that it distorts, or so low that nothing is left? Arithmetic afterwards helps
neither: raising soft speech was tried (28 December 2026) and the recogniser, which copes with soft voices, wrote no better for it. So it only
says in which direction the microphone's own level has to go."""
import numpy as np


class Level:
    def __init__(self):
        self.loud, self.n, self.over = [], 0, 0

    def feed(self, x, sure):
        """A piece of sound (16 bit), and how surely it is speech (None: can't tell)."""
        a = np.frombuffer(x[:len(x) // 2 * 2], np.int16).astype(np.float32) / 32768
        if len(a):
            self.n += len(a)
            self.over += int((np.abs(a) > 0.985).sum())
            if (sure or 0) > 0.5:
                self.loud.append(float(np.std(a)))

    def way(self):
        """'down', 'up' or None."""
        if not self.n:
            return None
        if self.over / self.n > (0.004 if len(self.loud) > 7 else 0.05):
            return "down"
        return "up" if len(self.loud) > 7 and np.percentile(self.loud, 60) < 0.004 else None

    def about(self):
        """For the log."""
        return (f"speech at {20 * np.log10(np.percentile(self.loud, 60) + 1e-6):.0f} dB, " if self.loud else "no speech, ") + f"{100 * self.over / max(1, self.n):.1f} % distorted"
