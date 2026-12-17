# Maintainer: RainBowFl4sh
pkgname=fbats
pkgver=1.0.1a
pkgrel=1
pkgdesc="Battery monitor, 80% charge limiter, alerts, and charging statistics for the Steam Frame"
arch=('any')
url="https://github.com/RainBowFl4sh/Frame-Battery-Toolset"
license=('MIT')
depends=('python' 'pyside6' 'libnotify' 'pipewire-audio')
optdepends=('python-evdev: controller rumble notifications')
install=fbats.install
source=()

package() {
  cd "$startdir"
  # Install into a Python-minor-version-independent private directory so the
  # prebuilt package works identically on SteamOS and rolling Arch Linux.
  install -dm755 "$pkgdir/usr/lib/$pkgname"
  cp -r src/fbats "$pkgdir/usr/lib/$pkgname/"
  find "$pkgdir/usr/lib/$pkgname" -name '__pycache__' -exec rm -rf {} +
  install -Dm644 CHANGELOG.md "$pkgdir/usr/lib/$pkgname/fbats/CHANGELOG.md"

  install -Dm755 /dev/stdin "$pkgdir/usr/bin/$pkgname" <<'EOF'
#!/usr/bin/env sh
PYTHONPATH="/usr/lib/fbats${PYTHONPATH:+:$PYTHONPATH}" exec /usr/bin/python3 -m fbats "$@"
EOF

  install -Dm644 packaging/systemd/fbats.service "$pkgdir/usr/lib/systemd/user/fbats.service"
  install -Dm644 packaging/systemd/fbats-overlay.service "$pkgdir/usr/lib/systemd/user/fbats-overlay.service"
  install -Dm644 packaging/udev/90-fbats.rules "$pkgdir/usr/lib/udev/rules.d/90-fbats.rules"
  install -Dm644 packaging/fbats.desktop "$pkgdir/usr/share/applications/fbats.desktop"
  install -Dm644 packaging/icons/fbats.svg "$pkgdir/usr/share/icons/hicolor/scalable/apps/fbats.svg"
  install -Dm644 packaging/icons/fbats-48.png "$pkgdir/usr/share/icons/hicolor/48x48/apps/fbats.png"
  install -Dm644 packaging/icons/fbats-128.png "$pkgdir/usr/share/icons/hicolor/128x128/apps/fbats.png"
  install -Dm644 packaging/icons/fbats.png "$pkgdir/usr/share/icons/hicolor/256x256/apps/fbats.png"
  install -Dm644 CHANGELOG.md "$pkgdir/usr/share/doc/$pkgname/CHANGELOG.md"
  install -Dm644 LICENSE "$pkgdir/usr/share/licenses/$pkgname/LICENSE"
}
