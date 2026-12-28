"""Talk: a round button that floats above everything. Tap it, speak, tap it again, and what was said goes to Claude Code, to the
dashboard, or to another connection (targets.py). Hold it to move it; the other one goes with it. That one holds back all voice messages, and dragged it finds another place around the first; held down
for a moment it opens the settings.
It listens through the Bluetooth headset (the podcast goes quiet, as for a call) or the device's own microphone, and only
while it is red. The words are recognised on the device; the recording is deleted at once."""
import functools
import itertools
import json
import math
import os
import queue
import re
import select
import subprocess
import sys
import tempfile
import threading
import time
import wave

import cairo
import gi
import numpy as np

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Graphene", "1.0")
gi.require_version("Gtk4LayerShell", "1.0")
from gi.repository import Gdk, Gio, GLib, Graphene, Gtk  # noqa: E402
from gi.repository import Gtk4LayerShell as LayerShell  # noqa: E402

import conf  # noqa: E402
import engines  # noqa: E402
import level  # noqa: E402
import targets  # noqa: E402
import voiceout  # noqa: E402
from conf import KEEP  # noqa: E402

DASH = conf.DASHBOARD
PLACE = KEEP + "/button.json"

SIZE, RATE, HOLD_MS, LONGEST_S, SLIDE = 84, 16000, 450, 90, 24
PAD = 16                # around the button, for its rings
RIM = 4                 # around the hold button
APART = 6               # at least this much between the two
REST_MS = 900           # so long a finger rests on the hold button for the settings
COLOUR = {"idle": (0.09, 0.13, 0.15, 0.82), "wait": (0.35, 0.40, 0.43, 0.95), "listen": (0.80, 0.12, 0.12, 0.97), "think": (0.93, 0.63, 0.10, 0.97)}
BEEP = b"".join(int(5000 * math.sin(i * 2 * math.pi * 880 / RATE) * min(1, i / 200, (2400 - i) / 200)).to_bytes(2, "little", signed=True)
                for i in range(2400)) + bytes(RATE // 2)


def loudness(x):
    """0 (quiet) to 1 (loud), the way the ear measures."""
    a = np.frombuffer(x[:len(x) // 2 * 2], np.int16).astype(float)
    return float(np.clip((20 * np.log10(max(1.0, np.sqrt((a ** 2).mean()))) - 42) / 30, 0, 1)) if len(a) else 0.0


def voice_at(sound):
    """When the first words begin in a recording, in seconds: where it gets clearly louder than its quiet parts for 0.12 s."""
    n = RATE // 50
    a = np.frombuffer(bytes(sound[:len(sound) // 2 * 2]), np.int16).astype(float)
    loud = np.sqrt((a[:len(a) // n * n].reshape(-1, n) ** 2).mean(1))
    if not loud.any():
        return 0.0
    over = loud > max(4 * np.percentile(loud[loud > 0], 10), 150)
    return next((i / 50 for i in range(len(over) - 5) if over[i:i + 6].all()), 0.0)


class Ear:
    """hearing.py, which tells speech from noise. It stays ready between recordings; without it a tap ends the recording."""
    def __init__(self):
        self.p, self.broken = None, 0

    def new(self):
        """A recording begins."""
        if self.broken > 3:
            return
        try:
            if self.p is None or self.p.poll() is not None:
                self.p = subprocess.Popen([conf.python(), "-I", conf.HERE + "/hearing.py"], bufsize=0,
                                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd="/")
            self.p.stdin.write(bytes(4))
        except OSError as e:
            self.fail(e)

    def fail(self, why):
        print("talk: hearing:", repr(why), file=sys.stderr, flush=True)
        self.broken += 1
        if self.p:
            self.p.kill()
            self.p.wait()
        self.p = None

    def speech(self, x):
        """How surely this piece of sound holds speech, 0 to 1. None: can't tell."""
        if self.p is None:
            return None
        try:
            self.p.stdin.write(len(x).to_bytes(4, "little") + x)
            if select.select([self.p.stdout], [], [], 4)[0]:            # at the very first it is still loading
                return float(self.p.stdout.readline())
            raise TimeoutError("no answer")
        except (OSError, ValueError) as e:
            self.fail(e)
            return None


class Writer:
    """writer.py, which turns speech into text. It is loaded when a recording begins and stays for a while: that takes some seconds,
    in which the user is speaking. If it fails, whisper does it."""
    REST_S = 600                        # after so long without a recording its memory is given back

    def __init__(self):
        self.p, self.ready, self.broken, self.lock, self.used = None, False, 0, threading.Lock(), 0.0

    def new(self):
        self.used = time.monotonic()
        if self.broken > 2 or self.p and self.p.poll() is None:
            return
        here = engines.have()
        e = conf.load()["engine"]
        e = e if e in here else engines.best() if engines.best() in here else here[0] if here else None
        if e is None:
            return
        try:
            self.ready = False
            self.p = subprocess.Popen(["nice", "-n", "5", conf.python(), "-I", conf.HERE + "/writer.py", engines.LISTEN[e][1], f"{conf.ENGINES}/{e}", str(min(4, max(1, (os.cpu_count() or 2) // 2)))], bufsize=0, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL, cwd="/")
        except OSError as e:
            self.fail(e)

    def fail(self, why):
        print("talk: writer:", repr(why), file=sys.stderr, flush=True)
        self.broken += 1
        self.close()

    def close(self):
        if self.p:
            self.p.kill()
            self.p.wait()
        self.p = None

    def rest(self):
        """Called now and then."""
        if self.p and time.monotonic() - self.used > self.REST_S and self.lock.acquire(blocking=False):
            try:
                self.close()
            finally:
                self.lock.release()
        return True

    def changed(self):
        """Another engine was chosen: the next recording loads it."""
        with self.lock:
            self.broken = 0
            self.close()

    def line(self, wait):
        if not select.select([self.p.stdout], [], [], wait)[0]:
            raise TimeoutError("no answer")
        x = self.p.stdout.readline()
        if not x:
            raise EOFError("it ended")
        return x

    def words(self, sound):
        """The text, or None if it can't."""
        with self.lock:
            if self.p is None:
                return None
            self.used = time.monotonic()
            try:
                if not self.ready:
                    self.ready = self.line(40) == b"ready\n"
                self.p.stdin.write(len(sound).to_bytes(4, "little"))
                rest = memoryview(sound)
                while rest:                                     # a pipe takes only so much at once
                    rest = rest[self.p.stdin.write(rest):]
                return clean(json.loads(self.line(20 + len(sound) / 2 / RATE * 2)))
            except (OSError, ValueError, EOFError) as e:
                self.fail(e)
                return None


class Taken:
    """Takes the sound from a recorder as it comes and keeps it, whatever else the tablet is busy with: the recorder itself holds
    only two seconds, and what comes after is lost."""
    def __init__(self, rec):
        self.q, self.rest, self.over = queue.Queue(), b"", False
        threading.Thread(target=self.take, args=(rec.stdout.fileno(),), daemon=True).start()

    def take(self, fd):
        try:
            while x := os.read(fd, 1920):
                self.q.put(x)
        except OSError:
            pass
        self.q.put(None)

    def get(self, n, wait):
        """n bytes; None: they aren't there yet; b"": it is over."""
        end = time.monotonic() + wait
        while len(self.rest) < n and not self.over:
            try:
                x = self.q.get(timeout=max(0.001, end - time.monotonic()))
            except queue.Empty:
                return None
            if x is None:
                self.over = True
            else:
                self.rest += x
        if len(self.rest) < n:
            return b""
        x, self.rest = self.rest[:n], self.rest[n:]
        return x


class Pieces:
    """Cuts the sound at the pauses, and works out the words of each piece while the next is being spoken."""
    AFTER, NOBODY = 4.0, 12.0           # seconds without a word, then it is over; without any word at all
    SPEECH, STILL = 0.4, 0.2            # so sure that somebody begins to speak; that somebody who just spoke goes on, softer, over the road

    def __init__(self, path, writer=None):
        self.writer, self.AFTER = writer, float(conf.load()["silence"])
        self.path, self.sound, self.t, self.spoke, self.has, self.sure = path, bytearray(), 0.0, None, False, True
        self.heard = []                 # for the log: (how surely speech, how loud, no sound at all) of each piece
        self.jobs, self.said, self.n = queue.Queue(), [], 0
        self.worker = threading.Thread(target=self.work, daemon=True)
        self.worker.start()

    def feed(self, x, p):
        """A piece of sound, and how surely it is speech -> True when nobody has spoken for a while."""
        self.sound += x
        self.t += len(x) / 2 / RATE
        if p is None:                   # it can't tell: everything counts, and nothing is cut
            self.has, self.sure = True, False
        if not self.sure:
            return False
        self.heard.append((p, loudness(x), not any(x)))
        if p > (self.STILL if self.spoke is not None and self.t - self.spoke < 2 else self.SPEECH):
            self.spoke, self.has = self.t, True
            return False
        quiet = self.t - (self.spoke or 0)
        long = len(self.sound) / 2 / RATE
        if self.has and (quiet > 1.2 or quiet > 0.55 and long > 4 or quiet > 0.24 and long > 8):      # who talks on without a pause: at a short one
            self.cut(min(0.25, quiet / 2))
        elif not self.has and len(self.sound) > RATE:                       # half a second before the next word is enough
            del self.sound[:len(self.sound) - RATE]
        return quiet > (self.AFTER if self.spoke else self.NOBODY)

    def trace(self):
        """The last nine seconds in half seconds, for the log: speech 0 to 9, loudness 0 to 9, and how much of all of it was without any sound."""
        def row(i):
            v = [h[i] for h in self.heard[-150:]]
            return "".join(str(min(9, int(max(v[k:k + 8]) * 10))) for k in range(0, len(v), 8))
        return f"speech {row(0)} loud {row(1)} no sound {100 * sum(h[2] for h in self.heard) / max(1, len(self.heard)):.0f} %"

    def cut(self, keep=0.0):
        n = len(self.sound) - int(keep * RATE) * 2
        if self.has and n > 0:
            self.jobs.put(bytes(self.sound[:n]))
        del self.sound[:max(0, n)]
        self.has = False

    def work(self):
        while (sound := self.jobs.get()) is not None:
            self.n += 1
            path = self.path.replace(".wav", f"-{self.n}.wav")
            try:
                said = self.writer.words(sound) if self.writer else None
                if said is not None:
                    self.said.append(said)
                    continue
                with wave.open(path, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(RATE)
                    w.writeframes(sound + bytes(max(0, int(1.5 * RATE) * 2 - len(sound))))
                self.said.append(words(path))
            except Exception as e:      # the other pieces still count
                print("talk: words:", repr(e), file=sys.stderr, flush=True)
            finally:
                if os.path.exists(path):
                    os.unlink(path)

    def text(self):
        """Everything that was said."""
        self.cut()
        self.jobs.put(None)
        self.worker.join(200)
        return " ".join(x for x in self.said if x)


def words(path):
    """What is said in a sound file, or "" if there is nothing clear."""
    with wave.open(path) as w:
        long = w.getnframes() / w.getframerate()
    part = [] if long > 24 else ["-ac", str(min(1500, 128 + 64 * math.ceil(long * 50 / 64)))]      # not half a minute of silence too
    # the small model takes 4 s longer than the base one, but still understands speech through road noise;
    # for a long message it took more than a minute
    cmd = ["whisper-cli", "-m", DASH + f"/models/ggml-{'base' if long > 24 else 'small'}.en-q5_1.bin", "-t", "3", "-np", "-nt", *part, "-f", path]
    r = subprocess.run(["powerprofilesctl", "launch", "-p", "performance", "--", "nice", "-n", "8", *cmd], capture_output=True, text=True, timeout=90)
    if r.returncode:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    return clean(r.stdout)


def clean(t):
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*", " ", t)           # [BLANK_AUDIO], (wind blowing)
    t = re.sub(r"[\x00-\x1f\x7f]+", " ", t)                         # never a key press
    t = re.sub(r"\s+", " ", t).strip()
    return t if len(re.sub(r"\W", "", t)) > 2 else ""


def learned(text):
    """In the settings somebody asked it to learn a trigger word: these words are that, as this engine writes them."""
    try:
        with open(conf.LEARN) as f:
            name, fresh = f.read(), time.time() - os.path.getmtime(conf.LEARN) < 90
        os.unlink(conf.LEARN)
    except OSError:
        return False
    word = re.sub(r"[^\w' -]+", "", text).strip().lower()
    if not fresh or not word or len(word.split()) > 4:
        return False
    c = conf.load()
    for x in c["connections"]:
        if x["name"] == name and word not in x["words"]:
            x["words"].append(word)
    conf.save(c)
    targets.say(f"Learned. {word.capitalize()} is for {name}.", name)
    return True


def driving():
    try:
        with open(DASH + "/going/now.json") as f:
            d = json.load(f)
        return bool(d["guide"]["on"]) and time.time() - d["ts"] < 60
    except (OSError, ValueError, KeyError, TypeError):
        return False


def find_headset():
    """Connects the headsets it knows: after a restart, and while driving also when one was out of reach for a while. They don't
    come back by themselves."""
    def ask(*a, wait=10):
        try:
            return subprocess.run(["bluetoothctl", *a], capture_output=True, text=True, timeout=wait).stdout
        except (OSError, subprocess.TimeoutExpired):
            return ""
    for n in itertools.count():
        if n < 12 or driving():
            about = {x.split()[1]: ask("info", x.split()[1]) for x in ask("devices", "Paired").splitlines() if x.startswith("Device")}
            about = {k: v for k, v in about.items() if "audio-head" in v}
            if not any("Connected: yes" in v for v in about.values()):
                for k, v in about.items():
                    if "Trusted: yes" in v:
                        ask("connect", k, wait=20)
        time.sleep(10 if n < 12 else 40)


def open_settings():
    subprocess.Popen([sys.executable, conf.HERE + "/settings.py"], start_new_session=True, cwd="/", env={k: v for k, v in os.environ.items() if k != "LD_PRELOAD"})


@functools.lru_cache(2)
def light_ring(scale):
    """The ring of light, once painted and then only turned: bright at its head, fading away behind it, with a soft glow around."""
    side, r = (SIZE + 2 * PAD) * scale * 2, (SIZE / 2 + 4.5) * scale * 2
    y, x = np.mgrid[0:side, 0:side] + 0.5 - side / 2
    away, f = (np.hypot(x, y) - r) / (scale * 2), np.arctan2(y, x) / (2 * math.pi) % 1          # from the ring's line; 0 at the tail, 1 at the head
    lead = np.clip((1 - f) / 0.035, 0, 1)                       # it doesn't end in a cut, but softly
    bright = 0.16 + 0.84 * f ** 2.2 * lead * lead * (3 - 2 * lead)
    line, glow, shade = np.exp(-(away / 1.25) ** 4) * bright, np.exp(-(away / 4.2) ** 2) * 0.50 * bright, np.exp(-(away / 4.0) ** 2) * 0.22
    light = 1 - (1 - line) * (1 - glow)
    alpha = light + shade * (1 - light)
    white = (line * f ** 5)[..., None]
    colour = light[..., None] * (np.array([0.98, 0.78, 0.26]) * (1 - white) + white)        # blue, green, red, as cairo keeps them
    out = np.concatenate([colour, alpha[..., None]], 2)
    s = cairo.ImageSurface.create_for_data(bytearray((out * 255).clip(0, 255).astype(np.uint8).tobytes()), cairo.FORMAT_ARGB32, side, side)
    s.set_device_scale(scale * 2, scale * 2)
    return s


class Ring(Gtk.Widget):
    """The ring of light under the button. The graphics chip turns it: painting it anew each time cost a tenth of a processor core."""
    def __init__(self):
        super().__init__(can_target=False, visible=False)
        self.picture = None

    def do_measure(self, _way, _for):
        side = SIZE + 2 * PAD
        return side, side, -1, -1

    def do_snapshot(self, snap):
        side = SIZE + 2 * PAD
        if self.picture is None:
            s = light_ring(self.get_scale_factor())
            self.picture = Gdk.MemoryTexture.new(s.get_width(), s.get_height(), Gdk.MemoryFormat.B8G8R8A8_PREMULTIPLIED, GLib.Bytes.new(bytes(s.get_data())), s.get_stride())
        t = time.monotonic()
        snap.translate(Graphene.Point().init(side / 2, side / 2))
        snap.rotate(math.degrees(t * 1.9) % 360)
        snap.append_texture(self.picture, Graphene.Rect().init(-side / 2, -side / 2, side, side))


def full_level(mic):
    """A headset's microphone listens as well as it can: some come up turned down."""
    if mic and mic.startswith("bluez_input"):
        voiceout.pactl("set-source-volume", mic, "100%")


def turn_microphone(mic, way):
    """The tablet's own microphone distorts when it is turned up too far, and hears nothing when too low: a step in the right direction."""
    if not way or mic and mic.startswith("bluez_input"):
        return
    name = mic or voiceout.pactl("get-default-source").stdout.strip()
    m = re.search(r"(\d+)%", voiceout.pactl("get-source-volume", name).stdout)
    if not m or name.endswith(".monitor"):
        return
    new = max(5, round(int(m[1]) * 0.7)) if way == "down" else min(100, round(int(m[1]) * 1.3) + 1)
    voiceout.pactl("set-source-volume", name, f"{new}%")
    with open(KEEP + "/log", "a") as f:
        print(time.strftime("%m-%d %H:%M:%S"), f"button: microphone turned {way} from {m[1]} to {new} %", file=f)


def beside(mic, off, screen):
    """Where the hold button goes: (from the right, from the bottom). It keeps its place around the microphone; where that would be off the
    screen, or on the microphone, it goes to the other side."""
    (r, b), (dx, dy), (w, h) = mic, off, screen
    far = math.hypot(dx, dy)
    if far < SIZE + APART:                              # never on top of it
        dx, dy = (dx * (SIZE + APART) / far, dy * (SIZE + APART) / far) if far > 1 else (0, SIZE + APART)
    for x, y in ((dx, dy), (dx, -dy), (-dx, dy), (-dx, -dy)):
        if 0 <= r + x <= w - SIZE and 0 <= b + y <= h - SIZE:
            return r + x, b + y
    x, y = max(0, min(r + dx, w - SIZE)), max(0, min(b + dy, h - SIZE))
    if math.hypot(x - r, y - b) < SIZE:                  # pushed onto it by the edge
        y = b + SIZE + APART if b + 2 * SIZE + APART <= h else b - SIZE - APART
    return x, y


class Button(Gtk.Application):
    def __init__(self):
        super().__init__(application_id="local.claude.talk")
        self.state, self.ghost, self.down = "idle", None, None
        self.level = self.shown_level = 0.0     # how loud the microphone hears us, 0 to 1
        self.speaking = self.moving = False
        self.ear, self.writer = Ear(), Writer()
        self.ear.new()                  # it loads for some seconds: before it is needed
        GLib.timeout_add_seconds(60, self.writer.rest)
        self.turn = 0                   # counts the recordings, so that an old one can't disturb a new one

    def do_activate(self):
        if self.get_windows():
            return
        os.makedirs(KEEP, exist_ok=True)
        try:
            with open(PLACE) as f:
                self.right, self.bottom, *off = json.load(f)
        except (OSError, ValueError):
            self.right, self.bottom, off = 96, 84, []
        self.hold_down, self.only_hold = None, False
        self.off = tuple(off) if len(off) == 2 else (0, SIZE + PAD)            # where the hold button is, seen from this one: to the left, up
        css = Gtk.CssProvider()
        css.load_from_string("window.talk { background: transparent; }")
        self.win = Gtk.Window(application=self, decorated=False, resizable=False, title="Talk")
        self.win.add_css_class("talk")
        Gtk.StyleContext.add_provider_for_display(self.win.get_display(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        if not LayerShell.is_supported():           # GNOME: an ordinary small window, to be kept on top by hand
            print("talk: this desktop can't keep the button above everything", file=sys.stderr, flush=True)
        LayerShell.init_for_window(self.win)
        LayerShell.set_namespace(self.win, "claude-talk")
        LayerShell.set_layer(self.win, LayerShell.Layer.OVERLAY)
        LayerShell.set_keyboard_mode(self.win, LayerShell.KeyboardMode.NONE)
        for edge in (LayerShell.Edge.BOTTOM, LayerShell.Edge.RIGHT):
            LayerShell.set_anchor(self.win, edge, True)
        self.face = Gtk.DrawingArea(content_width=SIZE + 2 * PAD, content_height=SIZE + 2 * PAD)
        self.face.set_draw_func(self.draw)
        self.ring = Ring()
        faces = Gtk.Overlay(child=self.face)
        faces.add_overlay(self.ring)
        self.face.update_property([Gtk.AccessibleProperty.LABEL], ["Tap to talk, hold to move"])
        g = Gtk.GestureDrag()
        g.connect("drag-begin", lambda *_: self.press())
        g.connect("drag-update", lambda _g, x, y: self.slide(x, y))
        g.connect("drag-end", lambda *_: self.release())
        g.connect("cancel", lambda *_: self.release(False))
        self.face.add_controller(g)
        self.hold = Gtk.DrawingArea(content_width=SIZE + 2 * RIM, content_height=SIZE + 2 * RIM)
        self.hold.set_draw_func(self.draw_hold)
        self.hold.update_property([Gtk.AccessibleProperty.LABEL], ["Hold all voice messages"])
        h = Gtk.GestureDrag()                       # a tap holds the messages back, dragging moves it around the other one, resting on it opens the settings
        h.connect("drag-begin", lambda *_: self.hold_press())
        h.connect("drag-update", lambda _g, x, y: self.hold_slide(x, y))
        h.connect("drag-end", lambda *_: self.hold_release())
        h.connect("cancel", lambda *_: self.hold_release(False))
        self.hold.add_controller(h)
        self.win.set_child(faces)
        self.hold_win = Gtk.Window(application=self, decorated=False, resizable=False, title="Hold messages", child=self.hold)
        self.hold_win.add_css_class("talk")
        LayerShell.init_for_window(self.hold_win)
        LayerShell.set_namespace(self.hold_win, "claude-talk-hold")
        LayerShell.set_layer(self.hold_win, LayerShell.Layer.OVERLAY)
        LayerShell.set_keyboard_mode(self.hold_win, LayerShell.KeyboardMode.NONE)
        for edge in (LayerShell.Edge.BOTTOM, LayerShell.Edge.RIGHT):
            LayerShell.set_anchor(self.hold_win, edge, True)
        self.place()
        self.win.present()
        self.hold_win.present()
        if conf.load()["reconnect"]:
            threading.Thread(target=find_headset, daemon=True).start()
        self.watch = Gio.File.new_for_path(voiceout.SPEAKING).monitor_file(Gio.FileMonitorFlags.NONE, None)
        self.watch.set_rate_limit(100)
        self.watch.connect("changed", lambda *_: self.voice_changed())
        self.pondering = False
        self.busy_watch = Gio.File.new_for_path(conf.BUSY).monitor_file(Gio.FileMonitorFlags.NONE, None)
        self.busy_watch.connect("changed", lambda *_: self.ponder())
        self.ponder()
        self.engine = conf.load()["engine"]
        self.conf_watch = Gio.File.new_for_path(conf.FILE).monitor_file(Gio.FileMonitorFlags.NONE, None)
        self.conf_watch.connect("changed", lambda *_: self.settings_changed())
        if engines.ready():
            open_settings()

    def settings_changed(self):
        e = conf.load()["engine"]
        if e != self.engine:
            self.engine = e
            threading.Thread(target=self.writer.changed, daemon=True).start()
        self.face.queue_draw()

    def ponder(self):
        """A ring of light glides round the button while Claude works on something."""
        if self.pondering or not targets.thinking() or not conf.load()["thinking"]:
            return
        self.pondering, self.pondered = True, 0.0

        def step():
            now = time.monotonic()
            if now - self.pondered > 1:                         # the files needn't be asked twenty times a second
                self.pondered = now
                self.pondering = targets.thinking() and conf.load()["thinking"]
            self.ring.set_visible(self.pondering and self.state == "idle" and not self.speaking and not self.ghost)
            if self.ring.get_visible():
                self.ring.queue_draw()
            return self.pondering
        GLib.timeout_add(60, step)

    def place(self):
        LayerShell.set_margin(self.win, LayerShell.Edge.RIGHT, max(0, int(self.right) - PAD))
        LayerShell.set_margin(self.win, LayerShell.Edge.BOTTOM, max(0, int(self.bottom) - PAD))
        right, bottom = beside((self.right, self.bottom), self.off, self.screen())
        LayerShell.set_margin(self.hold_win, LayerShell.Edge.RIGHT, max(0, int(right) - RIM))
        LayerShell.set_margin(self.hold_win, LayerShell.Edge.BOTTOM, max(0, int(bottom) - RIM))

    def screen(self):
        """The size of the screen the button is on."""
        d, surface = self.win.get_display(), self.win.get_surface()
        m = (d.get_monitor_at_surface(surface) if surface else None) or d.get_monitors().get_item(0)
        g = m.get_geometry() if m else None
        return (g.width, g.height) if g else (1280, 800)

    def keep_place(self):
        with open(PLACE, "w") as f:
            json.dump([int(self.right), int(self.bottom), int(self.off[0]), int(self.off[1])], f)

    def show_state(self, state):
        self.state = state
        self.animate()

    def voice_changed(self):
        self.speaking = os.path.exists(voiceout.SPEAKING)
        self.animate()

    def animate(self):
        """Twenty pictures a second, only while something is going on."""
        if not self.moving and (self.state != "idle" or self.speaking):
            self.moving = True

            def step():
                self.shown_level += (self.level - self.shown_level) * (0.6 if self.level > self.shown_level else 0.25)
                self.face.queue_draw()
                self.moving = self.state != "idle" or self.speaking
                return self.moving
            GLib.timeout_add(50, step)
        self.face.queue_draw()

    def rings(self, cr, w, h):
        """Red ones that grow with your voice, an amber arc that goes round while the words are worked out, and soft blue waves
        while the tablet speaks."""
        t, r = time.monotonic(), SIZE / 2 - 2
        cr.set_line_cap(1)
        if self.state == "listen":
            for grow, strong in ((PAD - 2, 0.35), ((PAD - 2) * 0.5, 0.75)):
                cr.set_line_width(3.5)
                cr.set_source_rgba(1.0, 0.36, 0.33, strong)
                cr.arc(w / 2, h / 2, r + 1 + grow * (0.12 + 0.88 * self.shown_level), 0, 2 * math.pi)
                cr.stroke()
        elif self.state in ("wait", "think"):
            cr.set_line_width(4)
            cr.set_source_rgba(*(COLOUR["think"][:3] if self.state == "think" else (0.85, 0.90, 0.92)), 0.95)
            a = t * 4.2 % (2 * math.pi)
            cr.arc(w / 2, h / 2, r + 6, a, a + 1.7)
            cr.stroke()
        elif self.speaking:
            for k in (0, 0.5):
                f = (t * 0.7 + k) % 1
                cr.set_line_width(3)
                cr.set_source_rgba(0.36, 0.76, 0.95, 0.85 * (1 - f))
                cr.arc(w / 2, h / 2, r + 1 + (PAD - 3) * f, 0, 2 * math.pi)
                cr.stroke()

    def draw(self, _area, cr, w, h):
        if self.ghost:                          # it is being moved: the other window shows it
            return
        self.rings(cr, w, h)
        cr.translate(PAD, PAD)
        self.paint(cr, SIZE, SIZE)

    # ------------------------------------------------------------------ on the phone, or talking with somebody
    def set_hold(self, on):
        """While it is on nothing is said. Afterwards the messages come, and the next turn if a direction was left out."""
        if on == voiceout.held():
            return
        try:
            if on:
                if os.path.exists(voiceout.MISSED):
                    os.unlink(voiceout.MISSED)
                open(voiceout.HELD, "w").close()
            else:
                open(KEEP + "/let-go", "w").close()
                os.unlink(voiceout.HELD)
        except OSError:
            pass
        self.hold.queue_draw()
        if not on:
            if os.path.exists(voiceout.MISSED) and driving() and self.state == "idle":
                threading.Thread(target=targets.to_dashboard, args=(None, "what is the next turn"), daemon=True).start()
            if os.listdir(KEEP + "/queue") if os.path.isdir(KEEP + "/queue") else False:
                targets.start_reader()

    def draw_hold(self, _area, cr, _w, _h):
        if self.ghost:                          # it is drawn under the finger, or goes along with the other one
            return
        cr.translate(RIM, RIM)
        self.paint_hold(cr)

    def paint_hold(self, cr):
        """Two bars, as on a player; amber while it holds."""
        on = voiceout.held()
        cr.arc(SIZE / 2, SIZE / 2, SIZE / 2 - 3, 0, 2 * math.pi)
        cr.set_source_rgba(*(COLOUR["think"] if on else COLOUR["idle"]))
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.55)
        cr.set_line_width(2)
        cr.stroke()
        cr.set_source_rgb(*((0.07, 0.10, 0.12) if on else (1, 1, 1)))
        cr.set_line_width(8)
        cr.set_line_cap(1)
        for x in (-10, 10):
            cr.move_to(SIZE / 2 + x, SIZE / 2 - 14)
            cr.line_to(SIZE / 2 + x, SIZE / 2 + 14)
        cr.stroke()

    def paint(self, cr, w, h):
        r = min(w, h) / 2 - 3
        cr.arc(w / 2, h / 2, r, 0, 2 * math.pi)
        cr.set_source_rgba(*COLOUR[self.state])
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.55)
        cr.set_line_width(2)
        cr.stroke()
        cr.set_source_rgb(1, 1, 1)
        cr.translate(w / 2, h / 2)
        cr.set_line_cap(1)
        if self.state in ("wait", "think"):
            for i in (-1, 0, 1):
                cr.arc(i * 14, 0, 4, 0, 2 * math.pi)
                cr.fill()
            return
        cr.set_line_width(13)                   # the microphone
        cr.move_to(0, -13)
        cr.line_to(0, -1)
        cr.stroke()
        cr.set_line_width(3.2)
        cr.arc(0, -1, 13, 0, math.pi)
        cr.stroke()
        cr.move_to(0, 12)
        cr.line_to(0, 20)
        cr.move_to(-8, 20)
        cr.line_to(8, 20)
        cr.stroke()

    # ------------------------------------------------------------------ the finger
    def press(self):
        self.down = object()
        GLib.timeout_add(HOLD_MS, lambda d=self.down: self.down is d and self.lift() and False)

    def slide(self, x, y):
        if self.down and not self.ghost and math.hypot(x, y) > SLIDE:
            self.lift()
        if self.ghost:
            self.offset = x, y
            self.ghost.get_child().queue_draw()

    def release(self, tapped=True):
        if self.ghost:
            self.right, self.bottom = self.moved()
            self.put_down()
        elif self.down and tapped:
            if self.state == "idle":
                self.begin()
            else:
                self.finish()
        self.down = None

    def put_down(self):
        self.place()
        self.keep_place()
        g, self.ghost = self.ghost, None
        self.face.queue_draw()
        self.hold.queue_draw()
        GLib.timeout_add(120, g.destroy)                # once the button itself is there, so that it doesn't blink

    def hold_press(self):
        self.hold_down = object()
        GLib.timeout_add(REST_MS, lambda d=self.hold_down: self.hold_down is d and not self.ghost and self.hold_rest() and False)

    def hold_rest(self):
        self.hold_down = None
        open_settings()

    def hold_slide(self, x, y):
        if self.hold_down and not self.ghost and math.hypot(x, y) > SLIDE:
            self.lift(True)
        if self.ghost:
            self.offset = x, y
            self.ghost.get_child().queue_draw()

    def hold_release(self, tapped=True):
        if self.ghost and self.only_hold:
            right, bottom = self.hold_moved()
            self.off = right - self.right, bottom - self.bottom
            self.put_down()
        elif self.hold_down and tapped:
            self.set_hold(not voiceout.held())
        self.hold_down = None

    def hold_moved(self):
        """Where the finger has the hold button: anywhere around the other one, but not on it."""
        w, h = self.ghost.get_width(), self.ghost.get_height()
        size = (w, h) if w > SIZE and h > SIZE else self.screen()
        right, bottom = self.hold_from[0] - self.offset[0], self.hold_from[1] - self.offset[1]
        right, bottom = max(0, min(right, size[0] - SIZE)), max(0, min(bottom, size[1] - SIZE))
        return beside((self.right, self.bottom), (right - self.right, bottom - self.bottom), size)

    def lift(self, only_hold=False):
        """From now on it follows the finger. The button's own window stays where it is until the finger is lifted: moved under
        the finger, it changed what the finger's position is measured from, and jumped about."""
        if self.ghost:
            return
        self.offset, self.only_hold = (0, 0), only_hold
        self.hold_from = beside((self.right, self.bottom), self.off, self.screen())
        area = Gtk.DrawingArea(hexpand=True, vexpand=True)
        g = self.ghost = Gtk.Window(application=self, decorated=False, title="Moving the talk button", child=area)
        g.add_css_class("talk")
        LayerShell.init_for_window(g)
        LayerShell.set_namespace(g, "claude-talk-move")
        LayerShell.set_layer(g, LayerShell.Layer.OVERLAY)
        LayerShell.set_keyboard_mode(g, LayerShell.KeyboardMode.NONE)
        for edge in (LayerShell.Edge.TOP, LayerShell.Edge.BOTTOM, LayerShell.Edge.LEFT, LayerShell.Edge.RIGHT):
            LayerShell.set_anchor(g, edge, True)
        area.set_draw_func(self.draw_moving)
        g.connect("map", lambda w: w.get_surface().set_input_region(cairo.Region()))
        g.present()

    def moved(self):
        """(from the right, from the bottom) where the finger has it, on the screen."""
        w, h = self.ghost.get_width(), self.ghost.get_height()
        right, bottom = self.right - self.offset[0], self.bottom - self.offset[1]
        return (max(0, min(right, w - SIZE)), max(0, min(bottom, h - SIZE))) if w > SIZE and h > SIZE else (max(0, right), max(0, bottom))

    def draw_moving(self, _area, cr, w, h):
        self.face.queue_draw()
        self.hold.queue_draw()
        mic = (self.right, self.bottom) if self.only_hold else self.moved()
        hold = self.hold_moved() if self.only_hold else beside(mic, self.off, (w, h))
        for (right, bottom), what, held in ((mic, lambda: self.paint(cr, SIZE, SIZE), not self.only_hold), (hold, lambda: self.paint_hold(cr), self.only_hold)):
            cr.save()
            cr.translate(w - right - SIZE / 2, h - bottom - SIZE / 2)
            if held:                            # it is in the hand
                cr.scale(1.15, 1.15)
            cr.translate(-SIZE / 2, -SIZE / 2)
            what()
            cr.restore()

    # ------------------------------------------------------------------ listening
    def begin(self):
        was_held = voiceout.held()
        self.set_hold(False)                    # who talks to it wants an answer
        self.turn += 1
        self.stop = threading.Event()
        self.show_state("wait")
        if not was_held:                        # otherwise what waited comes after this
            with open(KEEP + "/hush", "w"):     # Claude stops talking
                pass
        threading.Thread(target=self.listen, args=(self.turn, self.stop), daemon=True).start()
        GLib.timeout_add_seconds(LONGEST_S, lambda n=self.turn: self.finish(n) and False)

    def finish(self, n=None):
        if n in (None, self.turn) and self.state in ("wait", "listen"):
            self.show_state("think")
            self.stop.set()

    def source(self):
        """The microphone to listen to; with a headset the call begins."""
        with voiceout.turn() as f:
            to = voiceout.start_call(voiceout.last_end(f))
        if to:
            mine = to[0].split(".")[1].replace("_", ":")
            for line in voiceout.pactl("list", "sources", "short").stdout.splitlines():
                name = line.split("\t")[1]
                if name.startswith("bluez_input") and mine in name.replace("_", ":"):
                    return name, to[0]
        return None, None

    def listen(self, n, stop):
        path = os.path.join(tempfile.gettempdir(), f"claude-talk-{os.getpid()}-{n}.wav")
        said = error = None
        try:
            with open(voiceout.TALK, "w"):
                pass
            t0 = time.monotonic()
            h = voiceout.headset()
            early = h and "bluez_input." + h[0].split(".", 1)[1].replace("_", ":")
            rec = self.recorder(early)          # it waits for the microphone while the call begins: that saves a second
            mic, ear = self.source()
            t1 = time.monotonic()
            player = self.player(ear)
            if mic != early:
                rec.kill()
                rec = self.recorder(mic)
            full_level(mic)
            sound, ready, dead, fit = bytearray(), False, 0, level.Level()

            tries, taken, pieces, alone = 0, None, Pieces(path, self.writer), False
            self.ear.new()
            self.writer.new()

            def end():                          # also when the headset has gone and nothing comes any more
                stop.wait(LONGEST_S + 5)
                time.sleep(0.6)
                rec.kill()
            threading.Thread(target=end, daemon=True).start()
            while True:
                if taken is None:
                    taken = Taken(rec)
                x = taken.get(1920, 0.5)                        # 60 ms
                if not ready and not stop.is_set() and time.monotonic() - t1 > (2.5, 3, 4, 1e9)[tries]:
                    # nothing but silence: every fifth call or so carries no sound, either way. A new one helps
                    tries, taken = tries + 1, None
                    rec.kill()
                    rec.wait()
                    player.kill()
                    if tries < 2 or not voiceout.reset():       # the second in a row: the adapter is stuck
                        voiceout.end_call()
                        time.sleep(0.6)
                    mic, ear = self.source()
                    player = self.player(ear)
                    rec = self.recorder(mic)
                    t1 = time.monotonic()
                    with open(KEEP + "/log", "a") as f:
                        print(time.strftime("%m-%d %H:%M:%S"), "button: a call without sound, a new one", file=f)
                    continue
                if x == b"" or x is None and stop.is_set():
                    break
                if not ready and tries == 3 and time.monotonic() - t1 > 5:
                    GLib.idle_add(self.finish, n)
                    break
                if x is None:
                    continue
                if not ready and any(x):
                    ready, dead = True, len(sound) / 2 / RATE   # from now on it hears
                    self.beep(player)
                    GLib.idle_add(self.heard, n)
                    with open(KEEP + "/log", "a") as f:
                        print(time.strftime("%m-%d %H:%M:%S"), f"button: call after {t1 - t0:.1f} s, listening after {time.monotonic() - t0:.1f} s", file=f)
                sound += x
                self.level = loudness(x)
                sure = self.ear.speech(x) if ready else None
                if ready:
                    fit.feed(x, sure)
                if ready and pieces.feed(x, sure) and not stop.is_set():
                    alone = True
                    GLib.idle_add(self.finish, n)
                    stop.set()
                    break
                if stop.is_set():
                    x = b""                                     # the end of the last word, and what still waits here
                    t3 = time.monotonic()
                    while (len(x) < RATE // 2 or not taken.q.empty()) and time.monotonic() - t3 < 6 and (y := taken.get(1920, 0.3)):
                        x += y
                    sound += x
                    if ready:                                   # only what is speech: from silence the recogniser makes words of its own
                        for i in range(0, len(x), 1920):
                            pieces.feed(x[i:i + 1920], self.ear.speech(x[i:i + 1920]))
                    break
            rec.kill()
            rec.wait()
            player.kill()
            try:                                                # first the call, then the sign: who waits to speak would begin in the
                voiceout.end_call()                             # call that is just ending, and nobody would hear it
                time.sleep(0.3)
            except (OSError, subprocess.SubprocessError) as e:
                print("talk: the call didn't end:", repr(e), file=sys.stderr, flush=True)       # no reason to lose what was said
            os.unlink(voiceout.TALK)
            with wave.open(path, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes(bytes(sound[int(dead * RATE) * 2:]))
            first, long = voice_at(sound), len(sound) / 2 / RATE
            with open(KEEP + "/log", "a") as f:
                print(time.strftime("%m-%d %H:%M:%S"), f"button: recorded {long:.1f} s, {dead:.1f} s of it before the beep, first words {first - dead:.1f} s after the beep{', ended by itself' if alone else ''}", file=f)
                print(time.strftime("%m-%d %H:%M:%S"), "button:", pieces.trace(), file=f)
                print(time.strftime("%m-%d %H:%M:%S"), "button: microphone:", fit.about(), file=f)
            turn_microphone(mic, fit.way())
            t2 = time.monotonic()
            said = pieces.text() if ready and len(sound) > RATE else ""
            with open(KEEP + "/log", "a") as f:
                print(time.strftime("%m-%d %H:%M:%S"), f"button: words ready {time.monotonic() - t2:.1f} s after the end, {pieces.n} pieces{'' if pieces.sure else ', no speech detector'}", file=f)
            if said and learned(said):
                said = ""
            else:
                to, message = targets.choose(said, conf.load()) if said else (None, "")
                error = "The microphone gave no sound. Please try again." if not ready else "I didn't catch that." if not said else targets.send(to, message)
            if said:                                        # whatever happens to it, it can be read there
                with open(KEEP + "/heard.txt", "a") as f:
                    print(time.strftime("%m-%d %H:%M:%S"), "NOT SENT" if error else "sent", said, file=f)
            if said and error:
                with open(KEEP + "/unsent.txt", "a") as f:
                    print(time.strftime("%m-%d %H:%M:%S"), said, file=f)
                if error == targets.QUESTION:
                    threading.Thread(target=targets.later, args=(message, lambda: os.path.exists(voiceout.TALK)), daemon=True).start()
                    error += " I'll send your message after that."
                else:
                    error += " Your words are saved."
        except Exception as e:                  # never leave the button stuck
            error = "Something went wrong with the microphone."
            print("talk:", repr(e), file=sys.stderr, flush=True)
        finally:
            for p in (path, voiceout.TALK):
                if os.path.exists(p):
                    os.unlink(p)
        if error:                               # what went well isn't repeated: the user doesn't want it
            targets.say(error)
        GLib.idle_add(lambda: self.show_state("idle") and False)

    def heard(self, n):
        if n == self.turn and self.state == "wait":
            self.show_state("listen")
        return False

    def recorder(self, mic):
        return subprocess.Popen(["parec", "--raw", "--format=s16le", "--channels=1", f"--rate={RATE}", "--latency-msec=60",
                                 *([f"--device={mic}"] if mic else [])], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def player(self, ear):
        """Ready to beep without delay: starting a player only then took longer than the first word."""
        return subprocess.Popen(["pacat", "--playback", "--raw", "--format=s16le", "--channels=1", f"--rate={RATE}", "--latency-msec=40",
                                 *([f"--device={ear}"] if ear else [])], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def beep(self, player):
        """Speak now. The player stays open until the recording ends: with nothing playing the headset's output falls asleep after five
        seconds, from then on twice as much sound goes to the Bluetooth chip as it can take, and when the call ends the kernel stops the
        whole system, up to 25 s, to clear what has piled up (26 December 2026, measured)."""
        try:
            player.stdin.write(BEEP)
            player.stdin.flush()
        except OSError:
            pass


if __name__ == "__main__":
    os.makedirs(KEEP, exist_ok=True)
    sys.exit(Button().run(None))
