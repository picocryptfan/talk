"""The engines that write down speech and the voices that speak: what there is, what suits this device, and getting them.
  python3 engines.py setup            the speech libraries, in a Python environment of their own
  python3 engines.py engine ID        an engine            python3 engines.py voice NAME      a voice"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.error
import urllib.parse
import urllib.request

import conf

UA = {"User-Agent": "Talk/1.0"}
SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
PIPER = "https://huggingface.co/rhasspy/piper-voices/resolve/main/"
EUROPE = "English, French, German, Spanish, Italian, Portuguese, Dutch, Polish and 17 more of Europe"
# id: (name, kind, archive, MB to download, MB of memory while it listens, power it needs 1 to 3, languages, remark)
LISTEN = {
    "parakeet-small-en": ("Parakeet small", "transducer", "sherpa-onnx-nemo-parakeet_tdt_transducer_110m-en-36000-int8", 108, 320, 1, "English", "Quick on weak devices"),
    "whisper-base": ("Whisper base", "whisper", "sherpa-onnx-whisper-base", 208, 450, 1, "99 languages", "For the languages the others don't know. Makes more mistakes"),
    "sense-voice": ("SenseVoice", "sense", "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09", 166, 500, 1, "Chinese, Cantonese, Japanese, Korean, English", "Quick"),
    "parakeet-en": ("Parakeet", "transducer", "sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8", 482, 850, 2, "English", "The best for English, also over the noise of the road"),
    "parakeet-europe": ("Parakeet Europe", "transducer", "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8", 488, 850, 2, EUROPE, "Hears by itself which language it is"),
    "whisper-small": ("Whisper small", "whisper", "sherpa-onnx-whisper-small", 639, 1100, 3, "99 languages", "Better than base, but slow"),
}


def device():
    """(cores, GB of memory, 1 to 3)"""
    with open("/proc/meminfo") as f:
        gb = int(re.search(r"MemTotal:\s+(\d+)", f.read())[1]) / 1e6
    n = os.cpu_count() or 1
    return n, gb, 1 if gb < 3.5 or n < 4 else 2 if gb < 12 or n < 8 else 3


def advice(e, mine=None):
    """What to say about an engine on this device."""
    _n, gb, power = mine or device()
    memory, needs = LISTEN[e][4], LISTEN[e][5]
    if memory / 1000 > gb * 0.35:
        return "Too large for this device"
    return "Runs well here" if needs <= power else "Slow on this device"


def best(language="en", mine=None):
    """The engine for a language on this device."""
    order = ("parakeet-en", "parakeet-small-en") if language == "en" else ("sense-voice",) if language in ("zh", "ja", "ko", "yue") else \
        ("parakeet-europe",) if language in "bg hr cs da nl et fi fr de el hu it lv lt mt pl pt ro ru sk sl es sv uk".split() else ("whisper-small",)
    return next((e for e in (*order, "whisper-base") if advice(e, mine) == "Runs well here"), "whisper-base")


def have():
    return [e for e in LISTEN if os.path.isdir(f"{conf.ENGINES}/{e}")]


def voices_here():
    return sorted(f[:-5] for f in os.listdir(conf.VOICES) if f.endswith(".onnx") and os.path.exists(f"{conf.VOICES}/{f}.json")) if os.path.isdir(conf.VOICES) else []


def ready():
    """What is still missing, in words. Empty: everything is here."""
    out = []
    if not os.path.exists(conf.python()):
        out.append("the speech libraries")
    if not have():
        out.append("an engine for listening")
    if not voices_here():
        out.append("a voice")
    return out


# ------------------------------------------------------------------ getting
def fetch(url, path, say, md5=None, name=""):
    """A file; a broken-off one goes on where it stopped."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    part = path + ".part"
    for attempt in range(6):
        got = os.path.getsize(part) if os.path.exists(part) else 0
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={**UA, **({"Range": f"bytes={got}-"} if got else {})}), timeout=40) as r:
                got = got if r.status == 206 else 0
                total = got + int(r.headers.get("Content-Length") or 0)
                if shutil.disk_usage(os.path.dirname(path)).free < 3 * (total - got) + 5e8:
                    raise ValueError("there isn't enough free space")
                with open(part, "ab" if got else "wb") as f:
                    while b := r.read(1 << 19):
                        f.write(b)
                        got += len(b)
                        say(f"{name}: {100 * got // max(1, total)} percent")
            if got >= total:
                break
        except urllib.error.HTTPError as e:
            if e.code != 416:
                raise
            break
        except OSError:
            if attempt == 5:
                raise
    if md5:
        h = hashlib.md5()
        with open(part, "rb") as f:
            while b := f.read(1 << 20):
                h.update(b)
        if h.hexdigest() != md5:
            os.unlink(part)
            raise ValueError("it arrived damaged, try again")
    os.replace(part, path)


def get_engine(e, say=print):
    name, _kind, archive = LISTEN[e][:3]
    path, to = f"{conf.DATA}/{archive}.tar.bz2", f"{conf.ENGINES}/{e}"
    fetch(f"{SHERPA}{archive}.tar.bz2", path, say, name=name)
    say(f"{name}: unpacking")
    shutil.rmtree(to + ".new", ignore_errors=True)
    os.makedirs(to + ".new")
    with tarfile.open(path) as t:
        for m in t:
            base = os.path.basename(m.name)
            if m.isfile() and re.search(r"\.onnx$|tokens\.txt$|LICENSE|README", base) and not (LISTEN[e][1] == "whisper" and base.endswith(".onnx") and "int8" not in base):
                with t.extractfile(m) as a, open(f"{to}.new/{base}", "wb") as b:
                    shutil.copyfileobj(a, b)
    os.unlink(path)
    if not any(f.endswith("tokens.txt") for f in os.listdir(to + ".new")):
        raise ValueError("the archive isn't what it should be")
    os.replace(to + ".new", to)


def catalogue(fresh=False):
    """[{name, language, speaker, quality, size}] of all voices, from the last list there is when offline."""
    path = f"{conf.DATA}/voices.json"
    if fresh or not os.path.exists(path):
        fetch(PIPER + "voices.json", path, lambda t: None)
    with open(path) as f:
        d = json.load(f)
    out = []
    for key, v in d.items():
        size = sum(x["size_bytes"] for n, x in v["files"].items() if n.endswith(".onnx"))
        lang = v["language"]
        out.append({"name": key, "language": f"{lang['name_english']}, {lang['country_english']}", "native": lang["name_native"], "code": lang["family"], "speaker": v["name"].replace("_", " ").title(), "quality": v["quality"].replace("_", " "),
                    "size": size, "files": {n: x["md5_digest"] for n, x in v["files"].items() if n.endswith((".onnx", ".onnx.json"))}})
    return sorted(out, key=lambda v: (v["language"], v["speaker"], v["quality"]))


def get_voice(name, say=print):
    v = next(x for x in catalogue() if x["name"] == name)
    if not re.fullmatch(r"[\w-]+", name):
        raise ValueError(name)
    for path, md5 in sorted(v["files"].items(), reverse=True):          # the description first: a voice counts only with both
        fetch(PIPER + urllib.parse.quote(path), f"{conf.VOICES}/{name}{'.onnx.json' if path.endswith('.json') else '.onnx'}", say, md5, v["speaker"])


def setup(say=print):
    """The speech libraries, about 130 MB, kept away from the system's own Python."""
    say("Preparing a place for the speech libraries")
    subprocess.run([sys.executable, "-m", "venv", f"{conf.DATA}/venv"], check=True, capture_output=True)
    say("Getting the speech libraries, about 130 MB")
    r = subprocess.run([f"{conf.DATA}/venv/bin/python", "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "sherpa-onnx", "piper-tts", "onnxruntime", "numpy"], capture_output=True, text=True)
    if r.returncode:
        raise OSError((r.stderr.strip().splitlines() or ["it didn't work"])[-1])


if __name__ == "__main__":
    what, arg = sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None
    {"setup": lambda: setup(), "engine": lambda: get_engine(arg), "voice": lambda: get_voice(arg)}[what]()
