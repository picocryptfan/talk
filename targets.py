"""Whom one talks to: which connection a message is for, and handing it over. Kinds:
claude     Claude Code in a terminal: Konsole, or any terminal with tmux in it
dashboard  Dashboard on this device
command    a program of the user's: it gets the words on its standard input, and what it prints is read aloud
type       the words are typed into the window in front (needs wtype or ydotool)"""
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time

import conf

QUESTION = "Claude's window has a question open. Answer that first."
TYPING = threading.Lock()
BEFORE = r"\W*(?:(?:hey|ok|okay|a|the|and|uh|um|so)\W+)*"


# ------------------------------------------------------------------ for whom
def begins(text, words):
    """Where the message goes on after one of these trigger words, or None."""
    for w in sorted((w.strip() for w in words), key=len, reverse=True):
        if w and (m := re.match(BEFORE + r"\W+".join(map(re.escape, w.split())) + r"(?:'s)?(?!\w)\W*", text, re.I)):
            return m.end()
    return None


def asked():
    """The dashboard has just asked something: "the second one" is for it."""
    try:
        return time.time() - os.path.getmtime(conf.KEEP + "/asking") < 90
    except OSError:
        return False


def an_order(text):
    """A short order that the dashboard knows ("zoom in", "find me gas"): it carries it out at once, nobody else needs to be asked."""
    n = len(text.split())
    if n < 8 and asked():
        return True
    if n > 14 or not os.path.exists(conf.DASHBOARD + "/page_voice.py"):
        return False
    try:
        if conf.DASHBOARD not in sys.path:
            sys.path.append(conf.DASHBOARD)
        import page_voice
        return page_voice.understand(text)[0] not in ("ask", "about", "wiki", "quiet", "again", "touch", "help")
    except Exception as e:
        print("talk: orders:", repr(e), file=sys.stderr, flush=True)
        return False


def online():
    for _ in range(2):
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=3).close()
            return True
        except OSError:
            pass
    return False


def choose(text, c, order=an_order, net=online):
    """(the connection a message is for, the words for it). A trigger word at the beginning decides; then short orders; then the
    connection set as the usual one; without internet the dashboard instead of Claude."""
    on = [x for x in c["connections"] if x.get("on")]
    for x in on:
        end = begins(text, x.get("words", ()))
        if end is not None and text[end:].strip():
            return x, text if x["kind"] == "dashboard" else text[end:end + 1].upper() + text[end + 1:]
    for x in on:
        if x.get("orders") and order(text):
            return x, text
    usual = next((x for x in on if x["name"] == c["to"]), on[0] if on else None)
    if usual and usual["kind"] == "claude":
        other = next((x for x in on if x["kind"] == "dashboard"), None)
        if other and not net():
            return other, text
    return usual, text


def send(x, text):
    """Hands the words over. Returns what went wrong, or None."""
    if x is None:
        return "No connection is switched on. Look in the settings of Talk."
    return {"claude": to_claude, "dashboard": to_dashboard, "command": to_command, "type": to_window}[x["kind"]](x, text)


# ------------------------------------------------------------------ the dashboard
def to_dashboard(_x, text):
    r = subprocess.run(["busctl", "--user", "--timeout=8", "call", "local.gridsquare", "/local/gridsquare", "org.gtk.Actions", "Activate", "sava{sv}",
                        "heard", "1", "s", text, "0"], capture_output=True, text=True, timeout=12)
    return "The dashboard doesn't answer." if r.returncode else None


# ------------------------------------------------------------------ a program, a window
def to_command(x, text):
    """Not through a shell: the words are only ever data."""
    try:
        r = subprocess.run(shlex.split(x.get("command", "")), input=text, capture_output=True, text=True, timeout=300, cwd=conf.HOME)
    except (OSError, ValueError, IndexError):
        return f"{x['name']} can't be started. Look at its command in the settings."
    except subprocess.TimeoutExpired:
        return f"{x['name']} didn't answer."
    if r.returncode:
        return f"{x['name']} reported an error."
    if r.stdout.strip():
        say(r.stdout.strip()[:3000], x["name"])
    return None


def to_window(_x, text):
    for cmd in (["wtype", "--", text], ["ydotool", "type", "--", text]):
        if shutil.which(cmd[0]) and subprocess.run(cmd, capture_output=True).returncode == 0:
            return None
    return "Typing into a window needs the program wtype or ydotool."


# ------------------------------------------------------------------ saying something
def say(text, who=""):
    """Puts a message in the queue of the reader. who: the connection whose voice speaks."""
    os.makedirs(conf.KEEP + "/queue", exist_ok=True)
    name = f"{time.time():.3f}"
    with open(f"{conf.KEEP}/{name}", "w") as f:                 # it appears in the queue complete
        f.write((f"\x01{who}\n" if who else "") + text)
    os.replace(f"{conf.KEEP}/{name}", f"{conf.KEEP}/queue/{name}")
    start_reader()


def start_reader():
    if os.path.exists(conf.python()):
        with open(conf.KEEP + "/log", "a") as log:
            subprocess.Popen([conf.python(), "-W", "ignore", f"{conf.HERE}/speak_reply.py", "--say"], stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True, cwd="/")


# ------------------------------------------------------------------ Claude Code
def is_claude(pid):
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            a = f.read().split(b"\0")
        return any(os.path.basename(x) == b"claude" for x in a[:2])
    except OSError:
        return False


class Konsole:
    """KDE's terminal, over D-Bus."""
    def __init__(self, bus, path):
        self.to = bus, path

    @classmethod
    def find(cls):
        def ask(*a):
            r = subprocess.run(["busctl", "--user", "--json=short", *a], capture_output=True, text=True, timeout=5)
            return json.loads(r.stdout) if r.returncode == 0 and r.stdout.strip() else None
        if not shutil.which("busctl"):
            return None
        for n in ask("list") or ():
            if n["name"].startswith("org.kde.konsole"):
                tree = subprocess.run(["busctl", "--user", "--list", "tree", n["name"]], capture_output=True, text=True, timeout=5).stdout
                for path in re.findall(r"^/Sessions/\d+$", tree, re.M):
                    pid = ask("call", n["name"], path, "org.kde.konsole.Session", "foregroundProcessId")
                    if pid and is_claude(pid["data"][0]):
                        return cls(n["name"], path)
        return None

    def call(self, method, *a):
        return subprocess.run(["busctl", "--user", "--json=short", "call", *self.to, "org.kde.konsole.Session", method, *a], capture_output=True, text=True, timeout=5)

    def shown(self):
        r = self.call("getAllDisplayedText", "b", "true")
        return json.loads(r.stdout)["data"][0] if r.returncode == 0 else None

    def write(self, text):
        return self.call("sendText", "s", text).returncode == 0

    def enter(self):
        return self.write("\r")


class Tmux:
    """Any terminal, with Claude Code inside tmux."""
    def __init__(self, pane):
        self.pane = pane

    @staticmethod
    def run(*a, **kw):
        return subprocess.run(["tmux", *a], capture_output=True, text=True, timeout=5, **kw)

    @classmethod
    def find(cls):
        if not shutil.which("tmux"):
            return None
        for line in cls.run("list-panes", "-a", "-F", "#{pane_id} #{pane_pid}").stdout.splitlines():
            pane, pid = line.split()
            todo = [pid]
            while todo:                                         # the shell in the pane, and what it started
                p = todo.pop()
                if is_claude(p):
                    return cls(pane)
                try:
                    with open(f"/proc/{p}/task/{p}/children") as f:
                        todo += f.read().split()
                except OSError:
                    pass
        return None

    def shown(self):
        r = self.run("capture-pane", "-p", "-t", self.pane)
        return r.stdout if r.returncode == 0 else None

    def write(self, text):
        return self.run("send-keys", "-t", self.pane, "-l", "--", text).returncode == 0

    def enter(self):
        return self.run("send-keys", "-t", self.pane, "Enter").returncode == 0


def terminal():
    return Konsole.find() or Tmux.find()


def waiting(display):
    """What stands in Claude's input line, between the last two rules on the screen. None: there is no such line."""
    lines = (display or "").splitlines()
    rules = [i for i, x in enumerate(lines) if x.strip().startswith("─────")]
    return "\n".join(lines[rules[-2] + 1:rules[-1]]) if len(rules) > 1 else None


def type_in(text):
    """Type it and press Enter. Returns what went wrong, or None. Never while a question is open: Enter would answer that."""
    t = terminal()
    if not t:
        return "I can't find Claude Code. It must run in Konsole, or in tmux."
    before = t.shown()
    if before is None:
        return "The terminal doesn't let me type yet. Allow it in the settings of Talk, and open the terminal again."
    if waiting(before) is None or re.search(r"❯\s*1\.|enter to (?:confirm|select)|esc to (?:cancel|exit)", "\n".join(before.splitlines()[-25:]), re.I):
        return QUESTION
    if not t.write("[voice] " + text):
        return "The terminal doesn't let me type yet. Allow it in the settings of Talk, and open the terminal again."
    for _ in range(20):                 # a busy terminal shows it only after a while
        time.sleep(0.3)
        now = re.sub(r"\s+", " ", t.shown() or "")
        if there := "[voice] " + text[:12] in now or now.count("[Pasted text") > before.count("[Pasted text"):     # a long one is shown as that
            break
    if not there:
        return "I typed it, but I can't see it, so I didn't send it."
    for _ in range(5):                  # Enter gets lost now and then while the terminal is busy: look whether the line has emptied
        t.enter()
        for _ in range(8):
            time.sleep(0.25)
            line = waiting(t.shown())
            if line is not None and "[voice]" not in line and "[Pasted text" not in line:
                return None
    return "I typed it, but it wasn't sent."


def to_claude(_x, text):
    with TYPING:
        error = type_in(text)
    if not error:
        busy(True)
    return error


def later(text, wait, minutes=30):
    """It was said while a question was open: typed in when that is answered. wait(): not just now. Returns whether it went."""
    end = time.time() + minutes * 60
    while time.time() < end:
        time.sleep(4)
        if wait():
            continue
        error = to_claude(None, text)
        if error != QUESTION:
            with open(conf.KEEP + "/heard.txt", "a") as f:
                print(time.strftime("%m-%d %H:%M:%S"), f"NOT SENT ({error})" if error else "sent after the question", text, file=f)
            return not error
    return False


# ------------------------------------------------------------------ Claude is thinking
def busy(on):
    try:
        if on:
            os.makedirs(conf.KEEP, exist_ok=True)
            with open(conf.BUSY, "w"):
                pass
        else:
            os.unlink(conf.BUSY)
    except OSError:
        pass


def thinking():
    """Claude has a message and works on it. The hooks renew the sign at every step; one left behind counts for ten minutes."""
    try:
        return time.time() - os.path.getmtime(conf.BUSY) < 600
    except OSError:
        return False


# ------------------------------------------------------------------ setting Claude Code up
SETTINGS = os.path.expanduser("~/.claude/settings.json")
EVENTS = ("UserPromptSubmit", "PreToolUse", "Stop")


def hook_command():
    return f"python3 {shlex.quote(conf.HERE + '/speak_reply.py')} 2>/dev/null || true"


def hooked():
    """Whether Claude Code tells this program what it says and does."""
    try:
        with open(SETTINGS) as f:
            h = json.load(f).get("hooks", {})
        return all(any("speak_reply.py" in x.get("command", "") for g in h.get(e, ()) for x in g.get("hooks", ())) for e in EVENTS)
    except (OSError, ValueError, AttributeError):
        return False


def set_hooks(on):
    """Adds the hooks to the user's settings of Claude Code, or takes them away. Everything else in the file stays; a copy of it is kept."""
    s = {}
    if os.path.exists(SETTINGS):
        with open(SETTINGS) as f:
            s = json.load(f)                                    # a broken file isn't touched: this raises ValueError
        shutil.copy2(SETTINGS, SETTINGS + ".before-talk")
    h = s.setdefault("hooks", {})
    for e in EVENTS:
        groups = []
        for g in h.get(e, []):
            mine = [x for x in g.get("hooks", []) if "speak_reply.py" in x.get("command", "")]
            if len(mine) < len(g.get("hooks", [])) or not mine:
                groups.append({**g, "hooks": [x for x in g.get("hooks", []) if x not in mine]} if mine else g)
        if on:
            groups.append({"hooks": [{"type": "command", "command": hook_command(), "timeout": 10}]})
        if groups:
            h[e] = groups
        else:
            h.pop(e, None)
    if not h:
        s.pop("hooks", None)
    os.makedirs(os.path.dirname(SETTINGS), exist_ok=True)
    with open(SETTINGS + ".new", "w") as f:
        json.dump(s, f, indent=2, ensure_ascii=False)
    os.replace(SETTINGS + ".new", SETTINGS)
