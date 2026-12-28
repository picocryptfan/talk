"""Speech to text for talk_button.py, on the device itself, through sherpa-onnx. The engine is the one chosen in the settings.
stdin: pieces of sound, each with its length in front (4 bytes; 16 bit, 16 kHz). stdout: "ready", then for every piece a line of JSON."""
import glob
import json
import struct
import sys

import numpy as np
import sherpa_onnx


def engine(kind, d, threads):
    def one(*names):
        return next(iter(sorted(f for n in names for f in glob.glob(f"{glob.escape(d)}/{n}"))))
    R, tokens = sherpa_onnx.OfflineRecognizer, one("*tokens.txt")
    if kind == "transducer":
        return R.from_transducer(encoder=one("encoder*.onnx"), decoder=one("decoder*.onnx"), joiner=one("joiner*.onnx"), tokens=tokens, num_threads=threads, model_type="nemo_transducer")
    if kind == "whisper":
        return R.from_whisper(encoder=one("*encoder*.onnx"), decoder=one("*decoder*.onnx"), tokens=tokens, num_threads=threads, tail_paddings=800)
    if kind == "sense":
        return R.from_sense_voice(model=one("model*.onnx"), tokens=tokens, num_threads=threads, use_itn=True)
    raise ValueError(kind)


def main():
    net = engine(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else 2)
    print("ready", flush=True)
    read = sys.stdin.buffer.read
    while len(head := read(4)) == 4:
        x = read(struct.unpack("<I", head)[0])
        s = net.create_stream()
        s.accept_waveform(16000, np.frombuffer(x[:len(x) // 2 * 2], np.int16).astype(np.float32) / 32768)
        net.decode_stream(s)
        print(json.dumps(s.result.text.strip()), flush=True)


if __name__ == "__main__":
    main()
