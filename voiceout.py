"""Where the dashboard's voice comes out.

With a Bluetooth headset it speaks as if it were a phone call. A headset connected to a phone as well plays only one of
the two, and the phone's music or podcast wins; for a call it goes quiet, and comes back afterwards. Without a headset
the voice comes from the tablet's speaker, louder than it was made.
"""
import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import wave

import numpy as np

HOLD_S = 1.0            # the call lasts this much longer than the phrase: often another one follows
WAKE_S = 1.2            # a headset needs this long before it can be heard
LOCK = os.path.join(tempfile.gettempdir(), f"td-voice-{os.getuid()}.lock")      # one voice at a time, also between programs
TALK = LOCK + "-talking"        # there while the user speaks into the headset: the call must stay

NEXT = LOCK + "-next"           # there while somebody waits to speak next: the call stays until then
ENDED = LOCK + "-ended"         # when the last call ended
GAP_S = 5.0                     # a new call sooner than this, and the headset forgets that the podcast was playing
HELD = LOCK + "-held"           # there while the user is on the phone or talks with somebody: nothing is said. Gone after a restart
MISSED = LOCK + "-missed"       # there when the dashboard would have said something meanwhile
SPEAKING = LOCK + "-speaking"   # there while something is being said: the talk button shows it


def held():
    return os.path.exists(HELD)


@contextlib.contextmanager
def shown():
    try:
        with open(SPEAKING, "w"):
            pass
    except OSError:
        pass
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            os.unlink(SPEAKING)


def pactl(*args):
    return subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=4)


def listed(what):
    try:
        return json.loads(pactl("-f", "json", "list", what).stdout or "[]")
    except ValueError:
        return []


@contextlib.contextmanager
def turn():
    """Our turn to speak. Gives the open file, in which stands when the last phrase ended (time.monotonic)."""
    with open(LOCK, "a+") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield f


def last_end(f):
    f.seek(0)
    try:
        t = float(f.read() or -1e9)
    except ValueError:
        return -1e9
    return t if t <= time.monotonic() else -1e9         # from before a restart of the tablet


def headset():
    """(its card, whether it is in a call, the way back to music) of a connected Bluetooth headset that can take calls, or None."""
    for c in listed("cards"):
        ways = {k: p for k, p in c.get("profiles", {}).items() if p.get("available", True)}
        if c.get("name", "").startswith("bluez_card.") and "headset-head-unit" in ways:
            music = max((k for k in ways if k.startswith("a2dp-sink")), key=lambda k: ways[k].get("priority", 0), default="off")
            return c["name"], str(c.get("active_profile", "")).startswith("headset-head-unit"), music
    return None


def call_sink(card):
    """The sink of the headset's call, once it is there."""
    name = "bluez_output." + card.split(".", 1)[1]
    for _ in range(25):
        for s in listed("sinks"):
            if s["name"].startswith(name) and str(s.get("properties", {}).get("api.bluez5.profile", "")).startswith("headset"):
                return s["name"]
        time.sleep(0.1)
    return None


SLOWER = 1.10           # the user's wish: 10 % slower than the voice speaks by itself
COMMA_S, STOP_S = 0.20, 0.45            # the pause at a comma, and between sentences


ONES = ("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen "
        "nineteen").split()
TENS = "- - twenty thirty forty fifty sixty seventy eighty ninety".split()


def number(n):
    """2350 -> two thousand three hundred and fifty"""
    if n < 20:
        return ONES[n]
    if n < 100:
        return TENS[n // 10] + (" " + ONES[n % 10] if n % 10 else "")
    for size, word in ((1_000_000, "million"), (1000, "thousand"), (100, "hundred")):
        if n >= size:
            rest = n % size
            return f"{number(n // size)} {word}" + ((" and " if rest < 100 else " ") + number(rest) if rest else "")


def by_pairs(digits):
    """A name made of digits, as people say it: 365 three sixty-five, 107 one oh seven, 10995 one oh nine nine five."""
    n = int(digits)
    if n < 100:
        return number(n)
    if len(digits) == 3 and n % 100:
        return ONES[n // 100] + (" oh " + ONES[n % 100] if n % 100 < 10 else " " + number(n % 100))
    if len(digits) == 4 and n % 100 >= 10:
        return number(n // 100) + " " + number(n % 100)
    return number(n) if n % 100 == 0 else " ".join("oh" if d == "0" else ONES[int(d)] for d in digits)


UNITS = {"km/h": "kilometres an hour", "km": "kilometres", "kg": "kilograms", "wh": "watt hours", "w": "watts", "v": "volts", "mb": "megabytes",
         "gb": "gigabytes", "mhz": "megahertz", "m": "metres", "min": "minutes", "h": "hours", "nmi": "nautical miles"}


def saints(t):
    """St. John, St-Denis and Ste-Anne are saints; "Main St." is a street."""
    t = re.sub(r"\bSte(?:\. ?|-| )(?=[A-Z])", "Sainte ", t)
    t = re.sub(r"\bSt-(?=[A-Z])", "Saint ", t)
    before = ("Lake", "Fort", "Port", "Mount", "Cape", "Bay", "The", "In", "To", "Near", "Toward", "Gulf", "Take", "Exit")

    def one(m):
        street = m[1] and m[1][0].isupper() and m[1] not in before
        return f"{m[1] or ''}{m[2] or ''}" + (("Street. " if "." in m[3] else "Street ") if street else "Saint ")
    return re.sub(r"(?:\b([\w'’]+)( ))?\bSt(\. ?| )(?=[A-Z])", one, t)


SAYINGS = os.path.expanduser("~/.config/talk.json")


def as_taught(t):
    """The words the user has taught: written one way, said another (settings of Talk, Words)."""
    try:
        at = os.path.getmtime(SAYINGS)
        if as_taught.known[0] != at:
            with open(SAYINGS) as f:
                as_taught.known = at, [(re.compile(r"(?<!\w)" + re.escape(x["written"].strip()) + r"(?!\w)", re.I), x["spoken"].strip()) for x in json.load(f).get("sayings", []) if x["written"].strip()]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return t
    for p, spoken in as_taught.known[1]:
        t = p.sub(lambda _m, s=spoken: s, t)
    return t


as_taught.known = 0, []


def said(t):
    """The numbers in a text in words, the way people say them: a voice left to itself reads 11:59 or exit 365 like a list."""
    t = saints(as_taught(t))

    def clock(m):
        h, mi = int(m[1]), int(m[2])
        if h > 24 or mi > 59:
            return m[0]
        half = m[3] or ""
        h12 = h % 12 or 12
        return number(h12) + (" o'clock" if not mi and not half else "" if not mi else " oh " + number(mi) if mi < 10 else " " + number(mi)) + (
            " " + " ".join(half.lower().replace(".", "")) if half else "")

    def amount(m):
        whole, part = m[1].replace(",", ""), m[2]
        if len(whole) > 9 or len(whole) > 1 and whole[0] == "0":
            return " ".join(ONES[int(d)] for d in whole) + (m[2] or "")
        n = int(whole)
        if part == ".5":
            return f"{number(n)} and a half" if n else "half"
        return number(n) + (" point " + " ".join(ONES[int(d)] for d in part[1:]) if part else "")
    def phone(m):
        """Digit by digit, in its groups, with a breath between them."""
        return ", ".join(" ".join("oh" if d == "0" else ONES[int(d)] for d in g) for g in m.groups() if g)
    t = re.sub(r"(?<![\d.])(?:\+?(1)[-. ])?\(?(\d{3})\)?[-. ]{1,2}(\d{3})[-. ](\d{4})(?!\d)", phone, t)
    t = re.sub(r"\b(?:TCH|Trans[- ]?Canada)\b(?: (?:Highway|Hwy)\b)?", "Trans Canada Highway", t, flags=re.I)       # measured: a gap of 58 ms with a hyphen, 32 with a space
    t = re.sub(r"(Trans Canada Highway)(?:(?:,| /|/) ?Trans Canada Highway)+", r"\1", t)      # signs give both names
    t = re.sub(r"\b(\d{1,2}):(\d\d)(?!\d)(?:\s*([ap]\.?m\b\.?))?", clock, t, flags=re.I)
    t = re.sub(r"\$\s?(\d+(?:,\d{3})*)(?!\.?\d)", r"\1 dollars", t)
    t = re.sub(r"(\d)\s*%", r"\1 percent", t)
    t = re.sub(r"(\d)\s?(km/h|km|kg|Wh|W|V|MB|GB|MHz|min|nmi|m|h)\b(?!/)", lambda m: f"{m[1]} {UNITS[m[2].lower()]}", t)
    t = re.sub(r"(?<!\w)1 (kilometre|metre|hour|minute|watt|volt|dollar)s\b", r"1 \1", t)
    t = re.sub(r"\b(exit|route|highway|hwy|autoroute|road|NB|PE|QC|NS|A)([ -])(\d{1,5})(?=[A-Z]?\b)", lambda m: f"{m[1]} {by_pairs(m[3])} ", t, flags=re.I)
    t = re.sub(r" +(?=[ ,.;:!?]|$)", "", t)
    t = re.sub(r"(?<=\d)\s?[-–]\s?(?=\d)", " to ", t)
    t = re.sub(r"(?<![\w.,])1(00|\d\d)(?= (?:kilomet|met|percent|watt|litre|dollar|mega|minute|hour|degree|and\b))",      # a hundred and ten kilometres
               lambda m: "a hundred" + (" and " + number(int(m[1])) if int(m[1]) else ""), t)
    return re.sub(r"(?<![\w.])(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?(?![\w])", amount, t)


def phrases(text):
    """[(words, the pause after them)]: this voice hurries over commas, so each part is spoken by itself, with its comma,
    which keeps the voice up. Very short parts stay with their neighbour."""
    out = []
    for s in re.split(r"(?<=[.!?])\s+", text.strip()):
        parts = []
        for x in re.split(r"(?<=[,;:])\s+", s):
            if parts and (len(x) < 9 or len(parts[-1]) < 9):
                parts[-1] += " " + x
            else:
                parts.append(x)
        out += [(x, COMMA_S) for x in parts[:-1]] + [(parts[-1], STOP_S)]
    return out


def trimmed(a, rate):
    """Without the silence at both ends, of which a voice makes more or less."""
    loud = np.flatnonzero(np.abs(a.astype(np.int32)) > 250)
    edge = int(rate * 0.03)
    return a[max(0, loud[0] - edge):loud[-1] + edge] if len(loud) else a


def speech(voice, text, english=True):
    """The sound (16 bit) of one or more sentences, without a pause at the end."""
    from piper import SynthesisConfig
    rate = voice.config.sample_rate
    how = SynthesisConfig(length_scale=voice.config.length_scale * SLOWER)
    out, pause = b"", 0
    for words, after in phrases(said(text) if english else as_taught(text)):
        a = np.concatenate([np.frombuffer(c.audio_int16_bytes, np.int16) for c in voice.synthesize(words, how)] or [np.zeros(0, np.int16)])
        out += bytes(int(rate * pause) * 2) + trimmed(a, rate).tobytes()
        pause = after
    return out


def louder(a, rate, gain=3.0):
    """The tablet's speaker is small: raise the quiet parts of the words, and hold every peak just under the limit."""
    n = max(1, int(rate * 0.004))
    k = len(a) // n + 1
    x = a * gain
    peak = np.pad(np.abs(np.pad(x, (0, k * n - len(x)))).reshape(k, n).max(1), 1, mode="edge")
    peak = np.maximum.reduce([peak[:-2], peak[1:-1], peak[2:]])
    hold = np.minimum(1, 0.97 / np.maximum(peak, 1e-6))
    hold = np.convolve(np.pad(hold, 1, mode="edge"), np.ones(3) / 3, "valid")
    return np.clip(x * np.interp(np.arange(len(x)), (np.arange(k) + 0.5) * n, hold), -0.99, 0.99)


def play(path, target=None):
    """Whether it was played to the end."""
    with wave.open(path) as w:
        long = w.getnframes() / w.getframerate()
    try:
        return subprocess.run(["pw-play", *(["--target", target] if target else []), path], stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=long + 6).returncode == 0
    except subprocess.TimeoutExpired:
        return False


def change(path, new):
    with wave.open(path) as w:
        rate, a = w.getframerate(), np.frombuffer(w.readframes(w.getnframes()), np.int16) / 32768
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((new(a, rate) * 32767).astype(np.int16).tobytes())


def start_call(last):
    """(the sink to play to, whether the headset must wake up first), or None: there is no headset, or it didn't work."""
    h = headset()
    if not h:
        return None
    card, calling, _music = h
    if not calling and pactl("set-card-profile", card, "headset-head-unit").returncode:
        return None
    sink = call_sink(card)
    if not sink:
        end_call()
        return None
    return sink, not (calling and time.monotonic() - last < HOLD_S + 1)


def lost(what="a call without sound, said again in a new one"):
    try:
        with open(os.path.expanduser("~/.local/state/claude-voice/log"), "a") as f:
            print(time.strftime("%m-%d %H:%M:%S"), what, file=f)
    except OSError:
        pass


RESET = os.path.join(tempfile.gettempdir(), f"td-voice-{os.getuid()}.reset")


def reset():
    """Bluetooth off and on again, about 8 s. Now and then the adapter gets stuck, and then every call is dead until this is done
    (26 December 2026: 16:57 to 17:00). At most every two minutes. True: the headset is back."""
    h = headset()
    if not h or os.path.exists(RESET) and time.time() - os.path.getmtime(RESET) < 120:
        return False
    mac = h[0].split(".", 1)[1].replace("_", ":")
    with open(RESET, "w"):
        pass

    def ask(*a, wait=8):
        try:
            return subprocess.run(["bluetoothctl", *a], capture_output=True, text=True, timeout=wait).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    lost("two calls without sound, Bluetooth off and on")
    ask("power", "off")
    time.sleep(1.5)
    ask("power", "on")
    time.sleep(1.5)
    for _ in range(3):
        ask("connect", mac, wait=12)
        for _ in range(10):                 # until the sound system has it too
            if headset():
                time.sleep(1)
                return True
            time.sleep(0.5)
    return False


class Probe:
    """Whether the call really carries sound. Now and then one comes about in which both directions stay dead: nothing is heard,
    and the microphone gives nothing but zeros. A living microphone always gives a little noise, within about a second."""
    DEAD_S, REST_S = 2.8, 120
    gave_up = -1e9                      # when a second call was dead too: then it isn't that, and we don't try again for a while

    def __init__(self, sink):
        self.alive, self.t0, self.p = False, time.monotonic(), None
        mac = sink.split(".")[1]
        name = next((x["name"] for x in listed("sources") if x["name"].startswith("bluez_input") and mac in x["name"].replace(":", "_")), None)
        if name and time.monotonic() - Probe.gave_up > self.REST_S:
            self.p = subprocess.Popen(["parec", "--raw", "--format=s16le", "--channels=1", "--rate=16000", "--latency-msec=100", f"--device={name}"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            threading.Thread(target=self.hear, daemon=True).start()

    def hear(self):
        while x := os.read(self.p.stdout.fileno(), 3200):
            self.alive = self.alive or any(x)

    def dead(self):
        return bool(self.p and not self.alive and time.monotonic() - self.t0 > self.DEAD_S)        # also when its recorder was thrown out: the call broke

    def ready(self):
        """Before the first word: wait until the call carries sound, mostly half a second. -> the silence (s) that must still go
        first; None: this call is dead, and nothing was lost in it."""
        if not self.p:
            return WAKE_S
        while not self.alive:
            if self.dead():
                return None
            time.sleep(0.03)
        return 0.35

    def sure(self):
        """After something short: wait until it is known whether it was heard. A living call answers at once."""
        while self.p and not self.alive and not self.dead():
            time.sleep(0.05)
        return self.dead()

    def close(self, now=False):
        """When a program stops recording the system ends the call: so only when nobody needs it any more."""
        def end():
            while not now and (os.path.exists(SPEAKING) or talking() or somebody_next()):
                time.sleep(0.5)
            self.p.kill()
            self.p.wait()
        if self.p:
            if now:
                end()
            else:
                time.sleep(0.05)
                t = threading.Timer(HOLD_S, end)
                t.start()


def in_call(path, last, again=2):
    """Say it as a call. False: there is no headset, or it didn't work."""
    to = start_call(last)
    if not to:
        return False
    probe = Probe(to[0])
    if again:
        whole = shutil.copyfile(path, path + ".again")
        ok = in_this_call(path, to, probe)
        if probe.sure():
            probe.close(now=True)
            lost()
            end_call()
            time.sleep(0.5)
            os.replace(whole, path)
            return in_call(path, -1e9, again - 1 if again == 2 or reset() else 0)
        os.unlink(whole)
    else:
        ok = in_this_call(path, to, probe)
        if probe.dead():
            Probe.gave_up = time.monotonic()
    probe.close()
    return ok


def in_this_call(path, to, probe):
    if to[1]:
        wait = probe.ready()
        if wait is None:
            return False
        quiet = lambda a, rate: np.concatenate([np.zeros(int(rate * wait)), a])       # noqa: E731
        change(path, quiet)
    if play(path, to[0]):
        return True
    end_call()
    return False


def say_on(parts, rate, wait):
    """Say many sentences without gaps: `parts` gives their sound (16 bit) one after the other, and makes the
    next while this one is heard. wait() is asked all the time: True lets somebody else speak at once.
    Returns what wasn't said of those already taken, or None when all were. If the call ends early (the system ends it when any
    program stops recording, or the headset does) that includes the sentence that was being said."""
    with turn() as f, shown():
        to = start_call(last_end(f))            # without a headset: from the speaker
        p = subprocess.Popen(["pacat", "--playback", "--raw", "--format=s16le", "--channels=1", f"--rate={rate}", "--latency-msec=400",
                              *([f"--device={to[0]}"] if to else [])], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
        left, before, stop, done = None, b"", threading.Event(), threading.Event()
        probe, settled, whole = Probe(to[0]) if to else None, threading.Event(), b""

        def watch():
            """In its own thread: asking while the sound is handed over made it stutter."""
            while not done.wait(0.4):
                h = headset()
                if probe and not settled.is_set() and probe.dead():
                    say_on.dead += 1
                    if say_on.dead == 1:                        # again from the beginning, in a new call
                        lost()
                        end_call()
                    elif say_on.dead > 2 or not reset():        # the second in a row, and it can't be helped
                        Probe.gave_up, say_on.dead = time.monotonic(), 0
                        settled.set()
                        continue
                    stop.set()
                    settled.set()
                    p.kill()
                    return
                if probe and probe.alive:
                    say_on.dead = 0
                if wait() is not False or to and h and not h[1]:
                    stop.set()
                    p.kill()                    # at once, in the middle of a word
                    return
        if p:
            fcntl.fcntl(p.stdin, fcntl.F_SETPIPE_SZ, 16384)         # with the player's own store about 0.8 s ahead
            threading.Thread(target=watch, daemon=True).start()
            try:
                if to and to[1]:
                    p.stdin.write(bytes(int(rate * (probe.ready() or 0)) * 2))
                for x in parts:
                    if not to:
                        x = (louder(np.frombuffer(x, np.int16) / 32768, rate) * 32767).astype(np.int16).tobytes()
                    whole += x
                    left = before + x           # what is lost if it is stopped now: the end of the one before may be too
                    if stop.is_set():
                        break
                    p.stdin.write(x)
                    left, before = None, x
                p.stdin.close()
            except OSError:                     # stopped, or the headset went away
                pass
            try:
                p.wait(8)
            except subprocess.TimeoutExpired:
                p.kill()
            if probe and not stop.is_set() and probe.sure():
                settled.wait(60)                # watch() makes the new call
            done.set()
            if probe:
                probe.close()
            if stop.is_set() and probe and not probe.alive and probe.dead():            # nobody heard anything of it
                left = whole or None
            elif left is None and stop.is_set():                    # during the last sentence
                left = before or None
        f.truncate(0)
        f.write(str(time.monotonic()))
        f.flush()
    return left


say_on.dead = 0             # dead calls in a row


def talking():
    return os.path.exists(TALK) and time.time() - os.path.getmtime(TALK) < 150


def hang_up():
    """The podcast may go on, unless somebody has spoken since, or the user is speaking."""
    if talking() or somebody_next():        # who speaks next ends it
        return
    with turn() as f:
        if time.monotonic() - last_end(f) < HOLD_S - 0.1:
            return
        end_call()


def end_call():
    h = headset()
    if h and h[1]:
        pactl("set-card-profile", h[0], h[2])
        with contextlib.suppress(OSError), open(ENDED, "w"):
            pass


def somebody_next():
    return os.path.exists(NEXT) and time.time() - os.path.getmtime(NEXT) < 12


def too_soon():
    """The last call ended a moment ago: let the podcast begin first. Not for directions."""
    h = headset()
    return bool(h and not h[1] and os.path.exists(ENDED) and 0 <= time.time() - os.path.getmtime(ENDED) < GAP_S)


def say(make, path):
    """make(path) writes the phrase as a WAV file; this returns once it has been said."""
    if held():                          # a direction is on the screen, and too old afterwards
        with contextlib.suppress(OSError), open(MISSED, "w"):
            pass
        return
    with turn() as f, shown():
        make(path)
        done = False
        try:
            done = in_call(path, last_end(f))
        except (OSError, subprocess.SubprocessError, KeyError):
            pass                        # then from the speaker
        if not done:
            try:
                out = pactl("get-default-sink").stdout
                if out.startswith("alsa_output.pci"):
                    change(path, louder)
            except (OSError, subprocess.SubprocessError):
                pass
            play(path)
        f.truncate(0)
        f.write(str(time.monotonic()))
        f.flush()
    if done:
        t = threading.Timer(HOLD_S, hang_up)
        t.daemon = True
        t.start()
