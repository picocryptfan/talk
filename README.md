# Talk

A round button that floats above everything. Tap it, speak, tap again: what you said goes to **Claude Code** in your terminal, to
**Dashboard**, or to a program of your own. The answers are read aloud. Listening and speaking both run on your device,
without internet, and recordings are deleted at once.

- **Trigger words.** "Claude, …" or "Dashboard, …": the first word decides who gets the message. You can teach a word by voice.
- **A voice for each.** Give every connection its own voice and speed, so you hear who is talking. 190 voices, about 50 languages.
- **Engines for every device.** Talk looks at memory and processor and recommends one, from 110 MB to 640 MB.
- **It shows what is happening.** Red: listening. Amber: working out the words. Blue: speaking. A ring of light: Claude is at work.
- **Hold.** One key keeps all messages back while you are on the phone.
- **Made for headsets.** Your music or podcast pauses while you talk and comes back.
- **Words said right.** Teach it how to say a name or a number.

## Install

    ./install.sh

It works on Linux with GTK 4 and PipeWire. The button can float above other windows on KDE Plasma, Sway, Hyprland and other desktops
with the layer-shell protocol; on GNOME it is an ordinary small window. The settings open by themselves and lead through the rest.

## Claude Code

Settings, Set up, Connect: this adds three hooks to `~/.claude/settings.json` (a copy of the old file is kept, your own hooks stay).
Claude Code must run in Konsole, or inside tmux in any other terminal. What you say arrives as a normal message, marked `[voice]`,
so the whole conversation stays in Claude Code. It never types while Claude has a question open.

## Dashboard and TabKeys

Both are optional. With [Dashboard] on the same device, short orders like "zoom in" or "find me gas" go straight to it, and
directions go before other messages. TabKeys, the touch keyboard, helps in the settings when there is no real keyboard.

## For developers

`conf.py` settings, `targets.py` connections and hooks, `talk_button.py` the button, `speak_reply.py` the reader and the hook,
`engines.py` the catalogue, `writer.py` and `hearing.py` the recognisers, `voiceout.py` sound. Tests: `python3 tests/test_talk.py`.

Speech engines and voices are not part of this project. They come from the sherpa-onnx, NVIDIA Parakeet, OpenAI Whisper, SenseVoice, Silero
and Piper projects, each under its own licence; look at the model card of a voice before you use it for anything commercial.

## Licence

Copyright (C) 2026 picocryptfan. Free software under the GNU General Public License, version 3 or (at your option) any later version:
use it, change it and pass it on; who passes it on, changed or not, passes on the source under the same terms. There is no warranty. The whole
text is in `LICENSE`. `silero/` is by the Silero Team, MIT licence.
