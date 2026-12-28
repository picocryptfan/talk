"""Trigger words, routing, settings, hooks and the reader's words: in a throwaway home, without microphone, sound or internet."""
import json
import os
import subprocess
import sys
import tempfile
import time

os.environ["HOME"] = home = tempfile.mkdtemp()
os.environ["TALK_DASH"] = home + "/none"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import conf  # noqa: E402
import engines  # noqa: E402
import targets  # noqa: E402
import voiceout  # noqa: E402

bad = 0


def ok(what, yes):
    global bad
    bad += not yes
    print("ok  " if yes else "FAIL", what)


c = conf.load()
order = lambda t: t.lower().rstrip(".") in ("zoom in", "find me gas")  # noqa: E731


def goes(text, net=True, c=c):
    x, t = targets.choose(text, c, order, lambda: net)
    return x and x["name"], t


for text, name, words in (("Claude, what is up with the map?", "Claude", "What is up with the map?"), ("Hey Cloud, look at the logs.", "Claude", "Look at the logs."), ("Dashboard, zoom in.", "Dashboard", "Dashboard, zoom in."),
                          ("A dash board find me food.", "Dashboard", "A dash board find me food."), ("Zoom in.", "Dashboard", "Zoom in."), ("The map is slow today.", "Claude", "The map is slow today."),
                          ("Cloudy skies tomorrow?", "Claude", "Cloudy skies tomorrow?"), ("Claude, zoom in.", "Claude", "Zoom in."), ("Claude.", "Claude", "Claude.")):
    ok(f"{text!r} goes to {name}", goes(text) == (name, words))
ok("without internet the dashboard gets it", goes("The map is slow today.", False)[0] == "Dashboard")
two = json.loads(json.dumps(c))
two["connections"].append({"name": "Notes", "kind": "command", "words": ["note", "write down"], "command": f"tee {home}/note", "voice": "", "on": True})
ok("a connection of one's own", goes("Write down: buy oil; rm -rf", c=two) == ("Notes", "Buy oil; rm -rf"))
ok("switched off, it gets nothing", goes("Note this please", c={**two, "connections": [{**x, "on": x["name"] != "Notes"} for x in two["connections"]]})[0] == "Claude")
x = {"name": "Notes", "kind": "command", "command": f"tee {home}/note"}
said = []
targets.say = lambda t, who="": said.append((t, who))
ok("the words reach the program, not a shell", targets.send(x, "$(touch /tmp/x) `id`") is None and open(home + "/note").read() == "$(touch /tmp/x) `id`")
ok("its answer is read aloud in its voice", said == [("$(touch /tmp/x) `id`", "Notes")])
ok("a program that isn't there", "can't be started" in targets.send({**x, "command": "/no/such"}, "a") and "can't be started" in targets.send({**x, "command": ""}, "a"))
ok("none switched on", "No connection" in targets.send(targets.choose("hello there", {**c, "connections": []})[0], "hello"))

# the hooks
os.makedirs(home + "/.claude")
old = {"model": "opus", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "mine.sh"}]}], "PostToolUse": [{"matcher": "Edit", "hooks": [{"type": "command", "command": "fmt"}]}]}}
with open(targets.SETTINGS, "w") as f:
    json.dump(old, f)
targets.set_hooks(True)
targets.set_hooks(True)
with open(targets.SETTINGS) as f:
    new = json.load(f)
ok("connected once, the user's own hooks stay", targets.hooked() and len(new["hooks"]["Stop"]) == 2 and new["hooks"]["PostToolUse"] == old["hooks"]["PostToolUse"] and new["model"] == "opus")
targets.set_hooks(False)
with open(targets.SETTINGS) as f:
    ok("disconnected, it is as before", json.load(f) == old)
with open(targets.SETTINGS, "w") as f:
    f.write("{ broken")
try:
    targets.set_hooks(True)
    ok("a broken file is left alone", False)
except ValueError:
    ok("a broken file is left alone", open(targets.SETTINGS).read() == "{ broken")

# the hook itself
log = home + "/t.jsonl"
with open(log, "w") as f:
    f.write(json.dumps({"type": "assistant", "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() + 5)), "message": {"content": [{"type": "text", "text": "Hello **there**"}]}}) + "\n")


def hook(event):
    return subprocess.run([sys.executable, HERE + "/speak_reply.py"], input=json.dumps({"hook_event_name": event, "transcript_path": log}), capture_output=True, text=True, env={**os.environ, "PATH": "/nowhere:/usr/bin"})


conf.change(speak="never")
r = hook("UserPromptSubmit")
ok("a message came: Claude is thinking, and nothing is printed " + r.stderr[-200:], targets.thinking() and r.stdout == "")
r = hook("Stop")
ok("the turn is over: it isn't any more " + r.stderr[-200:], not targets.thinking() and r.stdout == "")
targets.busy(True)
os.utime(conf.BUSY, (1, 1))
ok("a sign left behind doesn't count", not targets.thinking())

# taught words, speeds
conf.change(sayings=[{"written": "Kiwix", "spoken": "kee wicks"}, {"written": "VE1", "spoken": "victor echo one"}])
ok("a taught word", voiceout.said("Open kiwix, VE1 and Kiwixes.") == "Open kee wicks, victor echo one and Kiwixes.")
conf.change(sayings=[{"written": "A\\1(", "spoken": "x\\2"}])
os.utime(conf.FILE, (5, 5))
ok("odd signs do no harm", voiceout.as_taught("say A\\1( now") == "say x\\2 now")
conf.change(speeds={"en_US-a-medium": 9})
ok("a speed within reason", conf.speed("en_US-a-medium") == 2.0 and conf.speed("other") == 0.91)
with open(conf.FILE, "w") as f:
    f.write("[broken")
ok("broken settings: the usual ones", conf.load()["to"] == "Claude")

# recommendations
for mine, lang, want in (((2, 2, 1), "en", "parakeet-small-en"), ((4, 7.8, 2), "en", "parakeet-en"), ((4, 7.8, 2), "fr", "parakeet-europe"), ((2, 2, 1), "fr", "whisper-base"), ((16, 32, 3), "ar", "whisper-small"), ((4, 7.8, 2), "ja", "sense-voice")):
    ok(f"{mine} {lang}: {want}", engines.best(lang, mine) == want)

# the hold button keeps its place around the microphone, on the screen and not on top of it
import math as _m  # noqa: E402

import talk_button  # noqa: E402

B, G, SCREEN = talk_button.beside, talk_button.SIZE + talk_button.APART, (1280, 800)
ok("the hold button goes along", B((300, 300), (0, 100), SCREEN) == (300, 400) and B((500, 200), (0, 100), SCREEN) == (500, 300))
ok("at the edge it changes sides", B((300, 700), (0, 100), SCREEN) == (300, 600) and B((1190, 300), (150, 0), SCREEN) == (1040, 300))
bad_places = [(r, b, x, y) for r in range(0, 1197, 133) for b in range(0, 717, 119) for x in range(-1200, 1201, 150) for y in range(-700, 701, 100)
              for q in [B((r, b), (x, y), SCREEN)] if not (0 <= q[0] <= 1196 and 0 <= q[1] <= 716 and _m.hypot(q[0] - r, q[1] - b) >= talk_button.SIZE - 1)]
ok(f"always in sight and beside it {bad_places[:3]}", not bad_places)
print("all fine" if not bad else f"{bad} FAILED")
sys.exit(bool(bad))
