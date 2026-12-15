#!/usr/bin/env bash
# Surround Panel installer - any Linux distro running PipeWire.
#
#   curl -fsSL https://raw.githubusercontent.com/DEATHLESSEVIL/surround-panel/main/install.sh | bash
#   ./install.sh [options]
#
# Options:
#   --no-deps     don't install missing packages (just report them)
#   --adopt       take over hand-made upmix configs in ~/.config/pipewire (keeps their tuning)
#   --retask      also enable 5.1 jack retasking if this board supports it (admin + reboot)
#   --yes         don't ask questions
#   --uninstall   remove the app (add --purge to also delete settings)
#   --ref REF     branch or tag to download when run via curl (default: main)
#
# Everything is installed for the current user (~/.local); only package installation
# and jack retasking use sudo.
set -euo pipefail

REPO="DEATHLESSEVIL/surround-panel"
REF="main"
DEPS=1 ADOPT=0 RETASK=0 YES=0 UNINSTALL=0 PURGE=0
while (($#)); do
  case "$1" in
    --no-deps) DEPS=0 ;;
    --adopt) ADOPT=1 ;;
    --retask) RETASK=1 ;;
    --yes|-y) YES=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --purge) PURGE=1 ;;
    --ref) REF="$2"; shift ;;
    -h|--help) sed -n '2,19p' "$0" 2>/dev/null || echo "see https://github.com/$REPO"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
APP_DIR="$DATA/surround-panel/app"
BIN_DIR="$HOME/.local/bin"
BIN="$BIN_DIR/surround-panel"
DESKTOP="$DATA/applications/surround-panel.desktop"
ICON="$DATA/icons/hicolor/scalable/apps/surround-panel.svg"

say()  { printf '\e[1;36m==>\e[0m %s\n' "$*"; }
ok()   { printf '   \e[32m✓\e[0m %s\n' "$*"; }
warn() { printf '   \e[33m!\e[0m %s\n' "$*"; }
die()  { printf '\e[1;31mError:\e[0m %s\n' "$*" >&2; exit 1; }
ask()  { ((YES)) && return 0; [[ -t 0 ]] || [[ -e /dev/tty ]] || return 0
         local a; read -r -p "   $1 [Y/n] " a </dev/tty || true; [[ -z $a || $a =~ ^[Yy] ]]; }

[[ $EUID -eq 0 ]] && die "run as your normal user, not root (sudo is used only where needed)"

# ------------------------------------------------------------------ uninstall
if ((UNINSTALL)); then
  say "Removing Surround Panel"
  if [[ -x $BIN ]]; then "$BIN" reset || true; fi
  rm -rf "$APP_DIR" "$BIN" "$DESKTOP" "$ICON"
  rm -f "${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/surround-panel-effects.service"
  systemctl --user daemon-reload 2>/dev/null || true
  if ((PURGE)); then rm -rf "${XDG_CONFIG_HOME:-$HOME/.config}/surround-panel" "${XDG_CACHE_HOME:-$HOME/.cache}/surround-panel"; fi
  ok "removed"
  if [[ -e /etc/modprobe.d/surround-panel-retask.conf ]]; then
    warn "5.1 jack retasking is still installed. To undo it:  sudo rm /etc/modprobe.d/surround-panel-retask.conf /usr/lib/firmware/surround-panel-retask.fw  then reboot"
  fi
  exit 0
fi

# ------------------------------------------------------------------ source
SRC=""
if [[ -n ${BASH_SOURCE[0]:-} && -f ${BASH_SOURCE[0]} ]]; then
  here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  [[ -d $here/surround_panel ]] && SRC="$here"
fi
if [[ -z $SRC ]]; then
  say "Downloading Surround Panel ($REF)"
  TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
  url="https://github.com/$REPO/archive/$REF.tar.gz"
  if command -v curl >/dev/null; then curl -fsSL "$url" -o "$TMP/src.tgz"
  elif command -v wget >/dev/null; then wget -qO "$TMP/src.tgz" "$url"
  else die "need curl or wget"; fi
  tar -xzf "$TMP/src.tgz" -C "$TMP"
  SRC="$(find "$TMP" -mindepth 1 -maxdepth 1 -type d | head -1)"
  [[ -d $SRC/surround_panel ]] || die "download looks wrong: $url"
fi

# ------------------------------------------------------------------ requirements
say "Checking the sound system"
server="$(LC_ALL=C pactl info 2>/dev/null | sed -n 's/^Server Name: //p' || true)"
if [[ $server == *PipeWire* ]]; then ok "$server"
elif [[ -n $server ]]; then die "the sound server is '$server'. Surround Panel needs PipeWire (with pipewire-pulse)."
else warn "could not reach the sound server (pactl missing or not logged into a desktop session)"; fi

pm=""
for p in pacman apt-get dnf zypper; do command -v $p >/dev/null && { pm=$p; break; }; done

missing=()      # package names
need_pkg() {    # need_pkg <check-cmd> <pacman> <apt> <dnf> <zypper>
  if ! eval "$1" >/dev/null 2>&1; then
    case $pm in
      pacman) missing+=("$2") ;; apt-get) missing+=("$3") ;; dnf) missing+=("$4") ;; zypper) missing+=("$5") ;;
      *) missing+=("$2") ;;
    esac
  fi
}
need_pkg "command -v python3"                  python          python3            python3          python3
need_pkg "python3 -c 'import PyQt6.QtWidgets'"  python-pyqt6    python3-pyqt6      python3-pyqt6    python3-PyQt6
need_pkg "command -v pactl"                    libpulse        pulseaudio-utils   pulseaudio-utils pulseaudio-utils
need_pkg "command -v pw-cli && command -v pw-dump && command -v pw-play" \
                                               pipewire        pipewire-bin       pipewire-utils   pipewire-tools
need_pkg "command -v amixer"                   alsa-utils      alsa-utils         alsa-utils       alsa-utils

if ((${#missing[@]})); then
  warn "missing: ${missing[*]}"
  if ((DEPS)) && [[ -n $pm ]] && ask "Install them with $pm (needs sudo)?"; then
    case $pm in
      pacman)  sudo pacman -S --needed --noconfirm "${missing[@]}" ;;
      apt-get) sudo apt-get update -qq && sudo apt-get install -y "${missing[@]}" ;;
      dnf)     sudo dnf install -y "${missing[@]}" ;;
      zypper)  sudo zypper --non-interactive install "${missing[@]}" ;;
    esac
  else
    die "install these packages and run the installer again: ${missing[*]}"
  fi
else
  ok "python3, PyQt6, pactl, pw-cli/pw-dump/pw-play, amixer"
fi
python3 - <<'EOF' || die "Python 3.9 or newer is required"
import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)
EOF
pwver="$(pipewire --version 2>/dev/null | sed -n 's/.*libpipewire \([0-9.]*\).*/\1/p' | head -1)"
if [[ -n $pwver ]]; then
  if [[ "$(printf '%s\n1.0.0\n' "$pwver" | sort -V | head -1)" != "1.0.0" ]]; then
    warn "PipeWire $pwver is older than 1.0 - upmix tuning and effects may not work"
  else ok "PipeWire $pwver"; fi
fi

# ------------------------------------------------------------------ install files
say "Installing for $USER"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR" "$BIN_DIR" "$(dirname "$DESKTOP")" "$(dirname "$ICON")"
cp -r "$SRC/surround_panel" "$APP_DIR/"
find "$APP_DIR" -name '__pycache__' -prune -exec rm -rf {} +
cat > "$BIN" <<EOF
#!/bin/sh
# Surround Panel launcher (installed by install.sh)
exec python3 -c 'import sys; sys.path.insert(0, sys.argv.pop(1)); from surround_panel.cli import main; sys.exit(main())' "$APP_DIR" "\$@"
EOF
chmod +x "$BIN"
install -m644 "$SRC/data/surround-panel.desktop" "$DESKTOP"
install -m644 "$SRC/data/surround-panel.svg" "$ICON"
command -v update-desktop-database >/dev/null && update-desktop-database -q "$(dirname "$DESKTOP")" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q "$DATA/icons/hicolor" 2>/dev/null || true
ok "app        $APP_DIR"
ok "command    $BIN"
ok "menu entry Surround Panel"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) warn "$BIN_DIR is not in your PATH - add it, or start the app from the menu";; esac

"$BIN" --help >/dev/null || die "the app does not start; run: $BIN detect"

# ------------------------------------------------------------------ existing configs
foreign="$(python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); from surround_panel import upmix; print("\n".join(upmix.foreign_configs()))' "$APP_DIR")"
if [[ -n $foreign ]]; then
  say "Existing upmix configuration found"
  printf '   %s\n' $foreign
  if ((ADOPT)) || ask "Let Surround Panel manage it (same sound, file moved to a backup)?"; then
    "$BIN" adopt
  else
    warn "left as is - the app's upmix 'Off' switch can't override it"
  fi
fi

# ------------------------------------------------------------------ hardware
say "Your audio hardware"
"$BIN" detect | sed 's/^/   /'

if ((RETASK)); then
  plan="$("$BIN" retask plan)"
  if grep -q '^Card ' <<<"$plan"; then
    say "5.1 jack retasking"
    sed 's/^/   /' <<<"$plan"
    ask "Apply it (needs sudo, then a reboot)?" && "$BIN" retask apply
  else
    ok "$plan"
  fi
fi

say "Done. Open \"Surround Panel\" from the app menu, or run: surround-panel"
