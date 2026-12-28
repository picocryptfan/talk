"""The settings of Talk: setting it up step by step, engines for listening, voices, connections with their trigger words, taught words."""
import os
import subprocess
import sys
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

import conf  # noqa: E402
import engines  # noqa: E402
import targets  # noqa: E402

AUTOSTART = os.path.expanduser("~/.config/autostart/claude-talk.desktop")
POWER = {1: "weak", 2: "medium", 3: "strong"}
GUIDE = (
    ("Talking", "Tap the microphone and wait for the beep. Speak, then tap again. It also stops by itself after a few seconds of silence."),
    ("Who gets it", "Begin with a trigger word: \"Claude, …\" or \"Dashboard, …\". Without one, short orders the dashboard knows go there, and the rest goes to the usual connection."),
    ("Colours", "Red: it listens. Amber: it works out the words. Blue waves: it speaks. A gliding ring of light: Claude is at work on your message."),
    ("Hold", "The key with two bars holds back every spoken message while you are on the phone. Tap it again and they come."),
    ("Moving and settings", "Hold the microphone to move it; the key with two bars goes along. Drag that key to put it anywhere around the microphone. Rest a finger on it to open these settings."),
    ("Privacy", "Speech is turned into words on this device, without internet, and the recording is deleted at once. Only the words go to the connection you talk to."),
)


def row(title, sub, *ends):
    r = Adw.ActionRow(title=GLib.markup_escape_text(title), subtitle=GLib.markup_escape_text(sub))
    for e in ends:
        e.set_valign(Gtk.Align.CENTER)
        r.add_suffix(e)
    return r


def key(text, do, cls=""):
    b = Gtk.Button(label=text, css_classes=cls.split(), width_request=92, height_request=42)
    b.connect("clicked", lambda *_: do())
    return b


def group(title, about="", rows=()):
    g = Adw.PreferencesGroup(title=title, description=about)
    for r in rows:
        g.add(r)
    return g


class Settings(Adw.Application):
    def __init__(self):
        super().__init__(application_id=os.environ.get("TALK_ID", "local.talk.settings"))
        self.working, self.voices, self.sample = None, [], None

    def do_activate(self):
        if self.get_windows():
            self.get_windows()[0].present()
            return
        self.win = Adw.ApplicationWindow(application=self, title="Talk", default_width=1040, default_height=720)
        self.pages, self.toasts = Adw.ViewStack(), Adw.ToastOverlay()
        for name, title, icon in (("start", "Set up", "emblem-ok-symbolic"), ("listen", "Listening", "audio-input-microphone-symbolic"), ("speak", "Voices", "audio-speakers-symbolic"),
                                  ("to", "Connections", "mail-send-receive-symbolic"), ("words", "Words", "accessories-dictionary-symbolic"), ("guide", "Guide", "help-about-symbolic")):
            page = self.pages.add_titled_with_icon(Adw.PreferencesPage(), name, title, icon)
            setattr(self, "p_" + name, page.get_child())
        self.groups = {}
        head = Adw.HeaderBar(title_widget=Adw.ViewSwitcher(stack=self.pages, policy=Adw.ViewSwitcherPolicy.WIDE))
        self.bar = Gtk.Label(xalign=0, margin_start=16, margin_end=16, margin_top=8, margin_bottom=8, visible=False, ellipsize=3)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for w in (head, self.pages, self.bar):
            box.append(w)
        self.pages.set_vexpand(True)
        self.toasts.set_child(box)
        self.win.set_content(self.toasts)
        self.show_all()
        if os.environ.get("TALK_PAGE"):
            self.pages.set_visible_child_name(os.environ["TALK_PAGE"])
        self.win.present()

    def put(self, page, *groups):
        """These groups instead of the ones on the page."""
        for g in self.groups.get(page, ()):
            page.remove(g)
        self.groups[page] = groups
        for g in groups:
            page.add(g)

    def show_all(self):
        for f in (self.show_start, self.show_listen, self.show_speak, self.show_to, self.show_words, self.show_guide):
            f()

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=GLib.markup_escape_text(text), timeout=4))

    def save(self, **kw):
        conf.change(**kw)

    # ------------------------------------------------------------------ getting something
    def fetch(self, *jobs):
        """jobs: functions that take say(text). One after the other, in the background."""
        if self.working:
            self.toast("One thing after the other: something is still being fetched")
            return
        self.working = True
        last = [""]

        def say(text):
            if text != last[0]:
                last[0] = text
                GLib.idle_add(lambda: (self.bar.set_visible(True), self.bar.set_text(text), False)[-1])

        def work():
            wrong = None
            try:
                for j in jobs:
                    j(say)
            except Exception as e:                      # shown, whatever it is
                wrong = str(e) or repr(e)
            GLib.idle_add(done, wrong)

        def done(wrong):
            self.working = None
            self.bar.set_visible(False)
            self.toast("It didn't work: " + wrong if wrong else "It is here")
            self.show_all()
            return False
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ set up
    def show_start(self):
        c, (cores, gb, power) = conf.load(), engines.device()
        lang = (os.environ.get("LANG") or "en")[:2]
        pick = engines.best(lang)
        libs, eng, voice = os.path.exists(conf.python()), engines.have(), engines.voices_here()
        here = Gtk.Label(label="Here", css_classes=["success"])
        steps = [row("1. Speech libraries", "About 130 MB, in a place of their own", here if libs else key("Get", lambda: self.fetch(engines.setup), "suggested-action")),
                 row("2. An engine that understands you", f"Best for this device: {engines.LISTEN[pick][0]}, {engines.LISTEN[pick][3]} MB", Gtk.Label(label="Here", css_classes=["success"]) if eng else
                     key("Get", lambda: self.fetch(lambda say: engines.get_engine(pick, say)), "suggested-action")),
                 row("3. A voice", "Choose one under Voices" if not voice else f"{len(voice)} on this device", Gtk.Label(label="Here", css_classes=["success"]) if voice else key("Choose", lambda: self.pages.set_visible_child_name("speak"), "suggested-action"))]
        hooked = targets.hooked()
        claude = [row("4. Claude Code", "It tells Talk what it writes, so that you can hear it" if hooked else "Adds three entries to its settings. A copy of the old settings is kept",
                      key("Disconnect" if hooked else "Connect", self.connect_claude, "" if hooked else "suggested-action")),
                  row("Where Claude Code runs", "In Konsole, or inside tmux in any other terminal", key("Look", self.look_for_claude))]
        if os.path.exists(os.path.expanduser("~/.config/konsolerc")) and not self.konsole_open():
            claude.append(row("Konsole", "It must allow other programs to type. Then open it again", key("Allow", self.open_konsole, "suggested-action")))
        dash = os.path.exists(conf.DASHBOARD + "/page_voice.py")
        auto = Gtk.Switch(active=os.path.exists(AUTOSTART))
        auto.connect("notify::active", lambda s, _p: self.autostart(s.get_active()))
        self.put(self.p_start,
                 group("Set up", f"This device: {cores} processor threads, {gb:.0f} GB of memory, a {POWER[power]} one for speech", steps),
                 group("Connections", "", [*claude, row("Dashboard", "Found. Begin with \"Dashboard\" to talk to it" if dash else "Not on this device. Talk works without it"),
                                           row("Start with the system", "The button is there when you sign in", auto)]))
        del c

    def connect_claude(self):
        try:
            targets.set_hooks(not targets.hooked())
            self.toast("Connected. It counts from the next message on" if targets.hooked() else "Disconnected")
        except (OSError, ValueError):
            self.toast("The settings of Claude Code can't be read, so they were left alone")
        self.show_start()

    def look_for_claude(self):
        def work():
            t = targets.terminal()
            GLib.idle_add(lambda: self.toast(f"Found it, in {type(t).__name__}" if t else "Claude Code isn't running in Konsole or tmux just now") and False)
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def konsole_open():
        with open(os.path.expanduser("~/.config/konsolerc")) as f:
            return "EnableSecuritySensitiveDBusAPI=true" in f.read()

    def open_konsole(self):
        subprocess.run(["kwriteconfig6", "--file", "konsolerc", "--group", "KonsoleWindow", "--key", "EnableSecuritySensitiveDBusAPI", "true"], capture_output=True)
        self.show_start()

    def autostart(self, on):
        if on:
            os.makedirs(os.path.dirname(AUTOSTART), exist_ok=True)
            with open(AUTOSTART, "w") as f:
                f.write("[Desktop Entry]\nType=Application\nName=Talk\nComment=A floating button: tap it, speak, tap again; hold it to move it\n"
                        f"Exec={conf.HERE}/talk\nIcon=audio-input-microphone\nX-KDE-autostart-phase=2\n")
        elif os.path.exists(AUTOSTART):
            os.unlink(AUTOSTART)

    # ------------------------------------------------------------------ listening
    def show_listen(self):
        c, have, mine = conf.load(), engines.have(), engines.device()
        using = c["engine"] if c["engine"] in have else engines.best() if engines.best() in have else have[0] if have else None
        rows = []
        for e, (name, _k, _a, mb, ram, power, langs, about) in engines.LISTEN.items():
            word = engines.advice(e, mine)
            ends = [Gtk.Label(label=word, css_classes=["success" if word == "Runs well here" else "warning"])]
            ends.append(Gtk.Label(label="In use", width_request=92) if e == using else key("Use", lambda e=e: (self.save(engine=e), self.show_listen())) if e in have
                        else key("Get", lambda e=e: self.fetch(lambda say: engines.get_engine(e, say))))
            rows.append(row(name, f"{langs}. {about}. Needs a {POWER[power]} device, {ram / 1000:.1f} GB of memory; {mb} MB to download", *ends))
        quiet = Adw.SpinRow.new_with_range(2, 10, 0.5)
        quiet.set_title("Seconds of silence that end a recording")
        quiet.set_value(c["silence"])
        quiet.connect("notify::value", lambda r, _p: self.save(silence=r.get_value()))
        self.put(self.p_listen, group("Engines", "They run on this device, without internet. The recommendation comes from its memory and processor", rows),
                 group("Recording", "", [quiet, self.switch("Look for the headset", "Connects a known Bluetooth headset again after a restart", "reconnect")]))

    def switch(self, title, sub, name):
        r = Adw.SwitchRow(title=title, subtitle=sub, active=conf.load()[name])
        r.connect("notify::active", lambda r, _p: self.save(**{name: r.get_active()}))
        return r

    # ------------------------------------------------------------------ voices
    def show_speak(self):
        c, here = conf.load(), engines.voices_here()
        when = Adw.ComboRow(title="Read messages aloud", model=Gtk.StringList.new(["With a headset", "Always", "Never"]), selected=("headset", "always", "never").index(c["speak"]))
        when.connect("notify::selected", lambda r, _p: self.save(speak=("headset", "always", "never")[r.get_selected()]))
        mine = []
        for v in here:
            speed = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.6, 1.6, 0.05)
            speed.set_size_request(230, 44)
            speed.set_value(conf.speed(v))
            speed.set_draw_value(True)
            speed.set_value_pos(Gtk.PositionType.LEFT)
            speed.set_format_value_func(lambda _s, x: f"{100 * x:.0f} %")
            speed.connect("value-changed", lambda s, v=v: self.set_speed(v, round(s.get_value(), 2)))
            used = [x["name"] for x in c["connections"] if x["voice"] == v] + (["the usual one"] if os.path.basename(conf.voice_file("") or "") == v + ".onnx" else [])
            mine.append(row(v.split("-")[1].replace("_", " ").title(), v.split("-")[0].replace("_", ", ") + (". " + ", ".join(used) if used else ""), speed, key("Listen", lambda v=v: self.listen(v)),
                            key("Use", lambda v=v: (self.save(voice=v), self.show_speak(), self.show_to()))))
        self.languages = Adw.ComboRow(title="Language", model=Gtk.StringList.new(["…"]), enable_search=True, expression=Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"))
        self.languages.connect("notify::selected", lambda *_: self.show_catalogue())
        self.shelf, self.shelf_rows = group("More voices", "From the Piper project, 20 to 120 MB each. Medium sounds good on every device; high needs a strong one", [self.languages]), []
        self.put(self.p_speak, group("When", "", [when, self.switch("Also between steps", "What Claude says while it is still working", "steps"), self.switch("Show that Claude is at work", "A ring of light glides round the button", "thinking")]),
                 group("On this device", "Each voice has its own speed. Each connection can have its own voice, see Connections", mine or [row("No voice yet", "Choose one below")]), self.shelf)

        def work():
            try:
                self.voices = self.voices or engines.catalogue()
            except (OSError, ValueError):
                return
            GLib.idle_add(lambda: self.languages.set_model(Gtk.StringList.new(self.language_names())) or self.languages.set_selected(self.first_language()) or self.show_catalogue() or False)
        threading.Thread(target=work, daemon=True).start()

    def language_names(self):
        return list(dict.fromkeys(f"{v['language']} ({v['native']})" for v in self.voices))

    def first_language(self):
        code = (os.environ.get("LANG") or "en")[:2]
        first = next((v for v in self.voices if v["code"] == code and "United States" in v["language"]), None) or next((v for v in self.voices if v["code"] == code), self.voices[0])
        return self.language_names().index(f"{first['language']} ({first['native']})")

    def show_catalogue(self):
        for r in self.shelf_rows:
            self.shelf.remove(r)
        names, i, here = self.language_names(), self.languages.get_selected(), engines.voices_here()
        self.shelf_rows = [row(v["speaker"], f"{v['quality']}, {v['size'] / 1e6:.0f} MB", key("Get", lambda n=v["name"]: self.fetch(lambda say: engines.get_voice(n, say))))
                           for v in self.voices if i < len(names) and f"{v['language']} ({v['native']})" == names[i] and v["name"] not in here]
        for r in self.shelf_rows:
            self.shelf.add(r)

    def set_speed(self, voice, x):
        c = conf.load()
        c["speeds"][voice] = x
        conf.save(c)

    def listen(self, voice, text="This is how I sound. Take exit one seventy-five, then turn left in 300 metres."):
        """Says something with this voice, through the speaker or the headset, as music and not as a call."""
        if self.sample and self.sample.poll() is None:
            self.sample.kill()
        code = ("import sys,wave,os\nsys.path.insert(0,sys.argv[1])\nimport conf,voiceout\nfrom piper import PiperVoice\nv=PiperVoice.load(sys.argv[2]+'/'+sys.argv[3]+'.onnx')\nvoiceout.SLOWER=1/conf.speed(sys.argv[3])\n"
                "import subprocess\np=subprocess.Popen(['pacat','--raw','--format=s16le','--channels=1','--rate='+str(v.config.sample_rate)],stdin=subprocess.PIPE)\n"
                "p.communicate(voiceout.speech(v,sys.argv[4],english=sys.argv[3].startswith('en')))")
        self.sample = subprocess.Popen([conf.python(), "-W", "ignore", "-c", code, conf.HERE, conf.VOICES, voice, text], stderr=subprocess.DEVNULL, cwd="/")

    # ------------------------------------------------------------------ connections
    def show_to(self):
        c, here = conf.load(), engines.voices_here()
        names = [x["name"] for x in c["connections"]]
        usual = Adw.ComboRow(title="The usual one", subtitle="Gets everything without a trigger word", model=Gtk.StringList.new(names), selected=names.index(c["to"]) if c["to"] in names else 0)
        usual.connect("notify::selected", lambda r, _p: self.save(to=names[r.get_selected()]))
        rows = []
        for i, x in enumerate(c["connections"]):
            about = {"claude": "Claude Code in the terminal", "dashboard": "Dashboard on this device", "command": "A program of yours", "type": "Types into the window in front"}[x["kind"]]
            r = Adw.ExpanderRow(title=GLib.markup_escape_text(x["name"]), subtitle=GLib.markup_escape_text(f"{about}. Begins with: {', '.join(x['words']) or 'nothing yet'}"), show_enable_switch=True, enable_expansion=x["on"])
            r.connect("notify::enable-expansion", lambda r, _p, i=i: self.set_connection(i, on=r.get_enable_expansion()))
            words = Adw.EntryRow(title="Trigger words, with commas between them", text=", ".join(x["words"]), show_apply_button=True)
            words.connect("apply", lambda e, i=i: (self.set_connection(i, words=[w.strip().lower() for w in e.get_text().split(",") if w.strip()]), self.show_to()))
            r.add_row(words)
            r.add_row(row("Teach it by voice", "Tap Teach, then the microphone, and say only the word. That finds out how the engine writes it", key("Teach", lambda n=x["name"]: self.teach(n))))
            voice = Adw.ComboRow(title="Its voice", subtitle="So that you hear who is talking", model=Gtk.StringList.new(["The usual voice", *here]), selected=here.index(x["voice"]) + 1 if x["voice"] in here else 0)
            voice.connect("notify::selected", lambda v, _p, i=i: self.set_connection(i, voice=here[v.get_selected() - 1] if v.get_selected() else ""))
            r.add_row(voice)
            if x["kind"] == "command":
                cmd = Adw.EntryRow(title="Command: gets your words on its input, what it prints is read aloud", text=x.get("command", ""), show_apply_button=True)
                cmd.connect("apply", lambda e, i=i: self.set_connection(i, command=e.get_text()))
                r.add_row(cmd)
            if x["kind"] == "dashboard":
                orders = Adw.SwitchRow(title="Short orders go there without the word", subtitle="\"Zoom in\", \"find me gas\"", active=bool(x.get("orders")))
                orders.connect("notify::active", lambda s, _p, i=i: self.set_connection(i, orders=s.get_active()))
                r.add_row(orders)
            if x["kind"] in ("command", "type"):
                r.add_row(row("Remove this connection", "", key("Remove", lambda i=i: self.remove(i), "destructive-action")))
            rows.append(r)
        self.put(self.p_to, group("Whom you talk to", "The first word decides. Give each its own voice, then you hear who answers", [usual, *rows]),
                 group("Add one", "", [row("A program of yours", "Any program that reads words and prints an answer", key("Add", lambda: self.add("command"))),
                                       row("Typing", "Writes what you say into the window in front", key("Add", lambda: self.add("type")))]))

    def set_connection(self, i, **kw):
        c = conf.load()
        if i < len(c["connections"]):
            c["connections"][i].update(kw)
            conf.save(c)

    def teach(self, name):
        with open(conf.LEARN, "w") as f:
            f.write(name)
        self.toast(f"Now tap the microphone and say the word for {name}")

    def add(self, kind):
        c = conf.load()
        base = "Program" if kind == "command" else "Typing"
        name = next(n for n in (base, *(f"{base} {k}" for k in range(2, 99))) if n not in [x["name"] for x in c["connections"]])
        c["connections"].append({"name": name, "kind": kind, "words": [name.lower()], "voice": "", "on": True, **({"command": ""} if kind == "command" else {})})
        conf.save(c)
        self.show_to()

    def remove(self, i):
        c = conf.load()
        del c["connections"][i]
        conf.save(c)
        self.show_to()

    # ------------------------------------------------------------------ words
    def show_words(self):
        c = conf.load()
        self.w_written, self.w_spoken = Adw.EntryRow(title="Written, for example Kiwix"), Adw.EntryRow(title="Say it like, for example kee wicks")
        rows = [row(f"{x['written']}", f"said as: {x['spoken']}", key("Listen", lambda x=x: self.listen_word(x["written"])), key("Remove", lambda i=i: self.drop_word(i))) for i, x in enumerate(c["sayings"])]
        self.put(self.p_words, group("Teach it to say a word", "Write a word, a name or a number the way it is written, and below it the way it sounds, in simple English syllables. It counts for every voice, the dashboard's too",
                                     [self.w_written, self.w_spoken, row("Try it until it sounds right", "", key("Listen", lambda: self.listen_word(None)), key("Keep", self.keep_word, "suggested-action"))]),
                 group("Taught so far", "Times, distances, roads and amounts are already said the way people say them", rows or [row("Nothing yet", "")]))

    def listen_word(self, written):
        voice = os.path.basename(conf.voice_file("") or "")[:-5]
        if voice:
            self.listen(voice, written or self.w_spoken.get_text() or self.w_written.get_text())

    def keep_word(self):
        a, b = self.w_written.get_text().strip(), self.w_spoken.get_text().strip()
        if a and b:
            c = conf.load()
            c["sayings"] = [x for x in c["sayings"] if x["written"].lower() != a.lower()] + [{"written": a, "spoken": b}]
            conf.save(c)
            self.show_words()

    def drop_word(self, i):
        c = conf.load()
        del c["sayings"][i]
        conf.save(c)
        self.show_words()

    def show_guide(self):
        self.put(self.p_guide, group("How it works", "", [row(a, b) for a, b in GUIDE]))


if __name__ == "__main__":
    sys.exit(Settings().run(None))
