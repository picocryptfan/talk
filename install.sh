#!/bin/sh
# Installs Talk for the user who runs it. Nothing is changed outside the home folder, except for packages, and those only after asking.
set -e
from=$(cd "$(dirname "$0")" && pwd); to="$HOME/.local/share/talk"
missing=""
python3 -c 'import gi; gi.require_version("Gtk","4.0"); gi.require_version("Adw","1"); from gi.repository import Gtk, Adw' 2>/dev/null || missing="$missing gtk"
python3 -c 'import gi; gi.require_version("Gtk4LayerShell","1.0"); from gi.repository import Gtk4LayerShell' 2>/dev/null || missing="$missing layer"
python3 -c 'import numpy, cairo' 2>/dev/null || missing="$missing numpy"
python3 -c 'import venv, ensurepip' 2>/dev/null || missing="$missing venv"
for p in parec pacat pactl pw-play; do command -v $p >/dev/null || missing="$missing sound"; done
if [ -n "$missing" ]; then
  if command -v pacman >/dev/null; then get="sudo pacman -S --needed gtk4 libadwaita python-gobject python-cairo python-numpy gtk4-layer-shell libpulse pipewire-audio pipewire-pulse"
  elif command -v apt >/dev/null; then get="sudo apt install python3-gi python3-gi-cairo python3-numpy python3-venv gir1.2-gtk-4.0 gir1.2-adw-1 gir1.2-gtk4layershell-1.0 pulseaudio-utils pipewire-bin"
  elif command -v dnf >/dev/null; then get="sudo dnf install gtk4 libadwaita python3-gobject python3-cairo python3-numpy gtk4-layer-shell pulseaudio-utils pipewire-utils"
  else echo "Missing:$missing. Please install GTK 4, libadwaita, gtk4-layer-shell, PyGObject, NumPy and the PulseAudio tools."; exit 1; fi
  echo "Some packages are missing. This would install them:"; echo "  $get"; printf "Go ahead? [y/N] "; read -r yes
  case "$yes" in y|Y) $get ;; *) exit 1 ;; esac
fi
mkdir -p "$to/silero" "$HOME/.local/share/applications" "$HOME/.local/state/claude-voice"
if [ "$from" != "$to" ]; then cp "$from"/*.py "$from/talk" "$from/README.md" "$from/install.sh" "$to/"; cp "$from"/silero/* "$to/silero/"; fi
chmod +x "$to/talk"
for x in "Talk|$to/talk|A button to speak to Claude Code or the dashboard|talk" "Talk settings|python3 $to/settings.py|Engines, voices, trigger words|talk-settings"; do
  IFS='|' read -r name exec about file <<X
$x
X
  printf '[Desktop Entry]\nType=Application\nName=%s\nComment=%s\nExec=%s\nIcon=audio-input-microphone\nCategories=Utility;Accessibility;\n' "$name" "$about" "$exec" > "$HOME/.local/share/applications/local.$file.desktop"
done
[ -n "$TALK_NO_WINDOW" ] && exit 0
echo "Installed. Opening the settings."
(cd / && setsid python3 "$to/settings.py" >/dev/null 2>&1 &)
