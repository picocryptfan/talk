"""Tells speech from the noise of the road (Silero, MIT licence), for talk_button.py, which can't load the library itself.
stdin: pieces of sound, each with its length in front (4 bytes; 16 bit, 16 kHz); length 0: a new recording begins.
stdout: for every piece how surely it holds speech, 0 to 1, as a line."""
import os
import struct
import sys

import numpy as np
import onnxruntime as ort

STEP, BEFORE = 512, 64


def main():
    o = ort.SessionOptions()
    o.intra_op_num_threads = o.inter_op_num_threads = 1
    net = ort.InferenceSession(os.path.join(os.path.dirname(os.path.abspath(__file__)), "silero", "silero_vad.onnx"), o, providers=["CPUExecutionProvider"])
    rate = np.array(16000, np.int64)

    def new():
        return np.zeros((2, 1, 128), np.float32), np.zeros(BEFORE, np.float32), np.zeros(0, np.float32), 0.0
    state, before, rest, sure = new()
    read = sys.stdin.buffer.read
    while len(head := read(4)) == 4:
        n = struct.unpack("<I", head)[0]
        if not n:
            state, before, rest, sure = new()
            continue
        x = read(n)
        if len(x) < n:
            return
        rest = np.concatenate([rest, np.frombuffer(x[:n // 2 * 2], np.int16).astype(np.float32) / 32768])
        best = None
        while len(rest) >= STEP:
            piece, rest = rest[:STEP], rest[STEP:]
            p, state = net.run(None, {"input": np.concatenate([before, piece])[None], "state": state, "sr": rate})
            before, best = piece[-BEFORE:], max(best or 0.0, float(p[0][0]))
        sure = sure if best is None else best
        print(f"{sure:.3f}", flush=True)


if __name__ == "__main__":
    main()
