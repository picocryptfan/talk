"""The settings of Talk, in ~/.config/talk.json, and where its things are."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
FILE = f"{HOME}/.config/talk.json"
KEEP = f"{HOME}/.local/state/claude-voice"          # messages, the log, and the signs between the programs
DATA = f"{HOME}/.local/share/talk-models"
ENGINES, VOICES = f"{DATA}/engines", f"{DATA}/voices"
DASHBOARD = os.environ.get("TALK_DASH") or f"{HOME}/.local/share/gridsquare"
BUSY = f"{KEEP}/busy"                               # there while Claude works on something
LEARN = f"{KEEP}/learn"                             # the next words spoken become a trigger word of the connection named in it

# Whom one can talk to. words: what a message begins with to go there. orders: short orders it knows go there without the word
CONNECTIONS = [
    {"name": "Claude", "kind": "claude", "words": ["claude", "claud", "clod", "cloud"], "voice": "", "on": True},
    {"name": "Dashboard", "kind": "dashboard", "words": ["dashboard", "dash board"], "orders": True, "voice": "", "on": True},
]
DEFAULTS = {"engine": "", "voice": "", "speeds": {}, "sayings": [], "volume": 3.0, "speak": "headset", "steps": True, "thinking": True, "reconnect": True, "silence": 4.0, "to": "Claude", "connections": CONNECTIONS}


def load():
    try:
        with open(FILE) as f:
            c = json.load(f)
    except (OSError, ValueError):
        c = {}
    return {**json.loads(json.dumps(DEFAULTS)), **(c if isinstance(c, dict) else {})}


def save(c):
    os.makedirs(os.path.dirname(FILE), exist_ok=True)
    with open(FILE + ".new", "w") as f:
        json.dump(c, f, indent=1, ensure_ascii=False)
    os.replace(FILE + ".new", FILE)


def change(**kw):
    save({**load(), **kw})


def speed(voice):
    """How fast this voice speaks; 1 is its own speed. A little slower is easier to follow."""
    return min(2.0, max(0.5, float(load()["speeds"].get(voice, 0.91))))


def python():
    """The Python with the speech libraries."""
    return next((p for p in (f"{HERE}/venv/bin/python", f"{DATA}/venv/bin/python") if os.path.exists(p)), f"{DATA}/venv/bin/python")


def voice_file(name=""):
    """The file of a voice, or of the first there is."""
    have = sorted(f[:-5] for f in os.listdir(VOICES) if f.endswith(".onnx")) if os.path.isdir(VOICES) else []
    name = name if name in have else load()["voice"]
    name = name if name in have else have[0] if have else None
    return name and f"{VOICES}/{name}.onnx"
