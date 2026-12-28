"""Claude Code calls this when it gets a message, before each tool use and at the end of each turn (hooks in ~/.claude/settings.json).
It says what Claude has written since the last time, in the voice chosen for it, while a Bluetooth headset is connected.
speak_reply.py --say: the part that speaks, in the background, so that Claude doesn't wait for it."""
import base64
import fcntl
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time

import conf
import targets

DASH, KEEP = conf.DASHBOARD, conf.KEEP
LAST, QUEUE, HUSH, SAID, LOG = (KEEP + "/" + x for x in ("last", "queue", "hush", "said.json", "log"))
HELD = os.path.join(tempfile.gettempdir(), f"td-voice-{os.getuid()}.lock-held")         # voiceout.HELD
MOST = 1500             # characters; more than that is easier to read


def plain(t):
    """Markdown as one would say it."""
    t = re.sub(r"```.*?```", " ", t, flags=re.S)
    t = re.split(r"\n\s*(?:\*\*)?Sources:", t)[0]
    t = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"<?https?://\S+", "", t)
    out = []
    for line in t.splitlines():
        line = re.sub(r"^\s*(?:[-*+]|\d+\.|#+|>)\s+", "", line).strip()
        if not line or line.startswith("|") or re.fullmatch(r"[-=*_ ]+", line):
            continue
        out.append(re.sub(r"(\*\*|:)$", ".", line) if line[-1] in "*:" else line if line[-1] in ".!?;," else line + ".")
    t = re.sub(r"[*`]|(?<!\w)_|_(?!\w)", "", " ".join(out))
    t = re.sub(r"(?<![A-Z]\w )(?<!\w\w\w )\bSt\. (?=[A-Z])|(?<=\b[Tt]he )St\. (?=[A-Z])", "Saint ", t)       # no end of a sentence; the rest: voiceout.saints
    return re.sub(r"\s+", " ", t).strip()


def sentences(t):
    if len(t) > MOST:
        t = t[:MOST].rsplit(". ", 1)[0] + ". The rest is on the screen."
    out = []
    for s in re.split(r"(?<=[.!?])\s+", t):
        if out and len(out[-1]) + len(s) < 120:         # very short ones together, that sounds better
            out[-1] += " " + s
        elif s:
            out.append(s)
    return out


def written(block):
    """The text of a part of a message that is meant for the user. Remarks between two steps are sometimes kept in another form."""
    if block.get("type") == "text":
        return block["text"]
    if block.get("type") == "thinking" and block.get("thinking"):
        try:
            if b"narration" in base64.b64decode(block.get("signature", "")[:80]):
                return block["thinking"]
        except ValueError:
            pass
    return ""


def fresh(path, since):
    """[(time stamp, text)] of what Claude has written after `since`, oldest first."""
    with open(path, "rb") as f:
        f.seek(max(0, os.path.getsize(path) - 600_000))
        lines = f.read().split(b"\n")
    out = []
    for x in lines:
        if b'"assistant"' not in x:
            continue
        try:
            d = json.loads(x)
        except ValueError:
            continue
        if d.get("type") == "assistant" and not d.get("isSidechain") and d.get("timestamp", "") > since:
            text = "\n".join(filter(None, (written(b) for b in d["message"].get("content", ()) if isinstance(b, dict))))
            if text.strip():
                out.append((d["timestamp"], text))
    return out


def note(*what):
    if os.path.exists(LOG) and os.path.getsize(LOG) > 200_000:
        os.replace(LOG, LOG + ".old")
    with open(LOG, "a") as f:
        print(time.strftime("%m-%d %H:%M:%S"), *what, file=f, flush=True)


def unsaid(texts):
    """Those that haven't been said yet. The last message of a turn comes twice: from Claude Code itself, and later from the log."""
    try:
        with open(SAID) as f:
            old = json.load(f)
    except (OSError, ValueError):
        old = []
    out = []
    for t in texts:
        h = hashlib.sha1(t.encode()).hexdigest()
        if t and t != "No response requested." and h not in old:
            out.append(t)
            old.append(h)
    with open(SAID, "w") as f:
        json.dump(old[-60:], f)
    return out


def headset():
    r = subprocess.run(["pactl", "list", "cards", "short"], capture_output=True, text=True, timeout=4).stdout
    return "bluez_card." in r


def driving():
    """The dashboard gives directions just now: then also without a headset, from the tablet's speaker."""
    try:
        with open(DASH + "/going/now.json") as f:
            d = json.load(f)
        return bool(d["guide"]["on"]) and time.time() - d["ts"] < 60
    except (OSError, ValueError, KeyError, TypeError):
        return False


def hook():
    a, c = json.load(sys.stdin), conf.load()
    event = a.get("hook_event_name")
    os.makedirs(QUEUE, exist_ok=True)
    targets.busy(event != "Stop")                       # the button shows that Claude is at work
    if event == "UserPromptSubmit" or event == "PreToolUse" and not c["steps"]:
        return                                          # nothing may be printed here: Claude would get it as part of the message
    try:
        with open(LAST) as f:
            since = f.read().strip()
    except OSError:
        since = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - 60))
    new = fresh(a["transcript_path"], since)
    texts = [plain(t) for _, t in new]
    if event == "Stop":              # the last message may not be in the log yet
        if a.get("last_assistant_message"):
            texts.append(plain(a["last_assistant_message"]))
        else:
            for _ in range(15):
                if new:
                    break
                time.sleep(0.1)
                new = fresh(a["transcript_path"], since)
            texts = [plain(t) for _, t in new]
    if new:
        with open(LAST, "w") as f:
            f.write(new[-1][0])
    texts = unsaid(texts)
    if not texts:
        return
    there = c["speak"] != "never" and (held() or c["speak"] == "always" or headset() or driving())
    note(event, "spoken" if there else "silent", [t[:40] for t in texts])
    if there:
        targets.say(" ".join(texts), next((x["name"] for x in c["connections"] if x["kind"] == "claude"), "Claude"))


def direction_at():
    """When the dashboard last gave a direction."""
    t = 0
    for p in sorted(glob.glob(DASH + "/trips/*.jsonl"))[-1:]:
        with open(p, "rb") as f:
            f.seek(max(0, os.path.getsize(p) - 60_000))
            for x in f:
                if b'"k":"say"' in x and x.endswith(b"}\n"):
                    try:
                        t = json.loads(x)["t"]
                    except ValueError:
                        pass
    return t


def held():
    """The hold button is on: the messages wait. Not from voiceout: the hook runs without its libraries."""
    return os.path.exists(HELD)


def waited_until():
    """When the hold button was last let go: the messages from before aren't too old then."""
    try:
        return os.path.getmtime(KEEP + "/let-go")
    except OSError:
        return 0


def hushed(since):
    return os.path.exists(HUSH) and os.path.getmtime(HUSH) > since


def say():
    """Runs in the voice's own Python. The next sentence is made while one is heard, so there are no gaps between them."""
    with open(KEEP + "/lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return False                                # another one is speaking: it takes what is in the queue
        import queue
        import threading

        import numpy as np
        import voiceout
        from piper import PiperVoice
        rate, loaded = 22050, {}
        gap = bytes(int(rate * voiceout.STOP_S) * 2)
        made = queue.Queue(6)

        def sound(who, text):
            """The text in the voice of the connection it comes from. What the dashboard puts in the queue bears no name."""
            c = conf.load()
            x = next((x for x in c["connections"] if x["name"] == who or not who and x["kind"] == "dashboard"), {})
            path = conf.voice_file(x.get("voice", ""))
            if path not in loaded:
                if len(loaded) > 1:                             # two at a time are enough for the memory
                    loaded.clear()
                loaded[path] = PiperVoice.load(path)
            voice, name = loaded[path], os.path.basename(path)[:-5]
            voiceout.SLOWER = 1 / conf.speed(name)
            s = voiceout.speech(voice, text, english=name.startswith("en"))
            if voice.config.sample_rate != rate:
                a = np.frombuffer(s, np.int16)
                s = np.interp(np.arange(0, len(a), voice.config.sample_rate / rate), np.arange(len(a)), a).astype(np.int16).tobytes()
            return s + gap

        def make():
            idle = 0
            while idle < 8 or held():                             # a few seconds more: often the next message follows at once
                todo = [] if held() else sorted(os.listdir(QUEUE))
                if not todo:
                    idle += 1
                    made.put(None) if idle == 1 else time.sleep(0.5)
                    continue
                idle, path, at = 0, f"{QUEUE}/{todo[0]}", float(todo[0])
                with open(path) as f:
                    text = f.read()
                os.unlink(path)
                who = ""
                if text.startswith("\x01"):
                    who, text = text[1:].split("\n", 1)
                for s in sentences(text):
                    if time.time() - max(at, waited_until()) > 300 and not held() or hushed(at):
                        note("left out, too old or interrupted:", s[:40])
                        break
                    made.put((at, sound(who, s)))
            made.put("end")
        threading.Thread(target=make, daemon=True).start()
        first, again = None, 0
        while True:
            x = first or made.get()
            first = None
            if x == "end":
                return True
            if x is None or hushed(x[0]):
                continue
            try:
                while held() or time.time() - direction_at() < 4 or voiceout.talking() or voiceout.too_soon():      # the directions go first, and the user
                    if not voiceout.talking() and not held():
                        open(voiceout.NEXT, "w").close()        # one call for both, not two
                    time.sleep(0.3)
            except OSError:
                pass
            now, t0 = [x], time.time()
            told = direction_at()

            def parts():
                while now[0] and now[0] != "end":
                    if not hushed(now[0][0]):
                        yield now[0][1]
                    now[0] = made.get()

            threading.Timer(1.5, lambda: os.path.exists(voiceout.NEXT) and os.unlink(voiceout.NEXT)).start()        # it is our turn by then
            left = voiceout.say_on(parts(), rate, lambda: held() or direction_at() > told or hushed(x[0]) or voiceout.talking())
            note(f"spoke for {time.time() - t0:.1f} s", "stopped early, going on" if left else "")
            if left and again < 8:
                first = (x[0], left)                    # a direction came between, or the call was lost: go on after it
                again += 1
                if now[0] == "end":
                    made.put("end")
                if time.time() - direction_at() > 4:
                    continue
            else:
                again = 0
            if now[0] == "end" and not first:
                voiceout.hang_up()
                return True
            time.sleep(voiceout.HOLD_S)
            voiceout.hang_up()


if __name__ == "__main__":
    if "--say" not in sys.argv:
        hook()
    else:
        while say() and os.listdir(QUEUE):              # something came at the last moment
            pass
