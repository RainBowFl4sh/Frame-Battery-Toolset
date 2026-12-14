#!/usr/bin/env bash
# User-space installer – works with SteamOS's read-only root filesystem (no pacman required).
#
#   ./install.sh            install / upgrade (from inside the extracted folder)
#   fbats uninstall         uninstall cleanly from ANY directory
set -euo pipefail

APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/fbats"
VENV="$APP_DIR/venv"
BIN="$HOME/.local/bin"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
DESKTOP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_SVG_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"
ICON_48_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/48x48/apps"
ICON_128_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/128x128/apps"
ICON_PNG_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/256x256/apps"
SRC="$(cd "$(dirname "$0")" && pwd)"

if [[ "${1:-}" == "--uninstall" ]]; then
  if [[ -x "$VENV/bin/fbats" ]]; then
    "$VENV/bin/fbats" uninstall
  else
    systemctl --user disable --now fbats-overlay.service fbats.service 2>/dev/null || true
    rm -rf "$VENV" "$BIN/fbats" "$UNIT_DIR/fbats.service" "$UNIT_DIR/fbats-overlay.service" \
           "$DESKTOP_DIR/fbats.desktop" "$ICON_SVG_DIR/fbats.svg" \
           "$ICON_48_DIR/fbats.png" "$ICON_128_DIR/fbats.png" "$ICON_PNG_DIR/fbats.png"
    echo "Uninstalled. Recorded battery history remains in $APP_DIR (delete manually if desired)."
  fi
  exit 0
fi

echo "Installing Frame Battery Toolset (FBaTs)..."
python3 -m venv "$VENV"
"$VENV/bin/pip" install -q --upgrade pip
if ! "$VENV/bin/pip" install -q "$SRC[ui,haptics]"; then
  "$VENV/bin/pip" install -q "$SRC[ui]"
fi

mkdir -p "$BIN" "$UNIT_DIR" "$DESKTOP_DIR" "$ICON_SVG_DIR" "$ICON_48_DIR" "$ICON_128_DIR" "$ICON_PNG_DIR"
ln -sf "$VENV/bin/fbats" "$BIN/fbats"
cp "$SRC/packaging/icons/fbats.svg" "$ICON_SVG_DIR/fbats.svg"
cp "$SRC/packaging/icons/fbats-48.png" "$ICON_48_DIR/fbats.png"
cp "$SRC/packaging/icons/fbats-128.png" "$ICON_128_DIR/fbats.png"
cp "$SRC/packaging/icons/fbats.png" "$ICON_PNG_DIR/fbats.png"

# SteamOS does not include ~/.local/bin in PATH by default – add it once so `fbats` works everywhere.
PATH_LINE='export PATH="$HOME/.local/bin:$PATH"'
for rc in "$HOME/.bashrc" "$HOME/.profile"; do
  if [[ -f "$rc" ]] && ! grep -Fq '.local/bin' "$rc"; then
    printf '\n# Added by Frame Battery Toolset (FBaTs)\n%s\n' "$PATH_LINE" >> "$rc"
  fi
done

sed "s|/usr/bin/fbats|$VENV/bin/fbats|" "$SRC/packaging/systemd/fbats.service" \
  > "$UNIT_DIR/fbats.service"
sed "s|/usr/bin/fbats|$VENV/bin/fbats|" "$SRC/packaging/systemd/fbats-overlay.service" \
  > "$UNIT_DIR/fbats-overlay.service"
sed -e "s|^Exec=fbats|Exec=$VENV/bin/fbats|" \
    -e "s|^Icon=fbats|Icon=$ICON_PNG_DIR/fbats.png|" \
    "$SRC/packaging/fbats.desktop" \
  > "$DESKTOP_DIR/fbats.desktop"

update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
gtk-update-icon-cache -q -t "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor" 2>/dev/null || true

"$VENV/bin/fbats" add-to-steam --exe "$BIN/fbats" --icon "$ICON_PNG_DIR/fbats.png" >/dev/null 2>&1 || true

systemctl --user daemon-reload
systemctl --user enable fbats.service fbats-overlay.service >/dev/null 2>&1 || true
systemctl --user restart fbats.service || true
if pgrep -x vrserver >/dev/null 2>&1; then
  systemctl --user restart fbats-overlay.service || true
fi

if [[ ! -f /etc/udev/rules.d/90-fbats.rules ]] || ! cmp -s "$SRC/packaging/udev/90-fbats.rules" /etc/udev/rules.d/90-fbats.rules; then
  read -r -p "Install/update udev rule for automatic charge limiting (requires sudo)? [y/N] " ans
  if [[ "$ans" =~ ^[yY]$ ]]; then
    sudo install -Dm644 "$SRC/packaging/udev/90-fbats.rules" /etc/udev/rules.d/90-fbats.rules
    sudo udevadm control --reload-rules
    sudo udevadm trigger --subsystem-match=power_supply
    systemctl --user restart fbats.service || true
  fi
fi

echo "Installed."
echo "  Launch:    fbats"
echo "  Uninstall: fbats uninstall"
