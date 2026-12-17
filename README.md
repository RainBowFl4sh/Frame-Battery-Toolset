<p align="center">
  <img src="packaging/icons/fbats.png" alt="Frame Battery Toolset (FBaTs) Icon" width="112"/>
</p>

# Frame Battery Toolset (`FBaTs` / `fbats`)

Battery health monitoring, automatic charge limiting, multi-channel notifications, and charging statistics for the **Steam Frame** (Linux / Arch-based SteamOS / ARM64 / Snapdragon 8 Gen 3) – inspired by **AccuBattery**.

**Current version:** `1.0.1a` · [Changelog](CHANGELOG.md) · [Support this tool](https://www.paypal.com/donate/?hosted_button_id=TNTR6BR72JZ6E)

## Features

- **Battery health & wear estimation (AccuBattery-style)**
  - Measures actual charged mAh during every charge session via Coulomb counting (`current_now` integrated over time) to estimate remaining total capacity and battery health percentage.
  - Also displays the hardware fuel-gauge health and cycle count reported by the kernel driver.
  - Calculates state-of-charge-weighted wear cycles (charging above 80% puts higher stress on Li-Ion cells).
- **Automatic charge limit at 80% (toggleable & configurable)**
  - Automatically stops charging at your chosen threshold (default: 80%, configurable 50–100%) with hysteresis to extend battery lifespan.
  - Supports Qualcomm PM8550B (`charging_pause` / `charging_enable`) on Steam Frame as well as standard Linux kernel interfaces (`charge_control_end_threshold`, `charge_behaviour`, `input_suspend`, `charging_enabled`).
- **Unplug notification at 80% & Low battery warning at 20% (both toggleable & configurable)**
  - Alerts you when the target charge level is reached (default: 80%) so you can disconnect the charger, and warns early while discharging (default: 20%).
- **SteamVR taskbar panel & background service (on by default, toggleable in Settings)**
  - **Start FBaTs app on SteamVR taskbar** – registers `FBaTs` directly on the SteamVR bottom taskbar via a zero-flicker Vulkan 1.1 dashboard overlay (`fbats-overlay.service`) without popping open on boot.
  - **Background monitoring & alert service** – runs `fbats.service` automatically on boot so charge limiting and alerts stay active even when the UI is closed, and can be paused or re-enabled in *Settings*.
- **Individually switchable notification channels (all on by default)**
  - **Headset sound** via PipeWire / PulseAudio (`pw-play` / `paplay`) with volume slider
  - **Push notification** via native SteamVR HUD (`vrcmd --notify`) and Desktop D-Bus (`notify-send`)
  - **Controller vibration** via SteamVR OpenVR dual-controller haptics with Linux Force-Feedback (`evdev`) fallback and strength slider
  - Mix and match any combination using individual switches and test each channel directly in *Settings*.
- **Statistics tab & charging graph**
  - Dual-axis chart showing battery level (%) and charging power (W) for each charging session as well as rolling time-range presets (`1h`, `3h`, `6h`, `12h`, `24h`).
  - Automatic detection and visual marker showing when and at what percentage charging slowed down.
  - Per-range durations (0–50%, 50–80%, 80–100%), average charging speed (%/h), peak power, and full session history table.
- **About tab & built-in updater**
  - Author profile, GitHub/Releases/Issues/Donation links, automatic or manual GitHub update checks (with Atom release-feed fallback), one-click package updates, and built-in changelog viewer.

## Screenshots

| Overview | Settings |
| :---: | :---: |
| ![Overview](docs/screenshot-overview.png) | ![Settings](docs/screenshot-settings.png) |

| Statistics & Charging Graph | About & Updates |
| :---: | :---: |
| ![Statistics](docs/screenshot-stats.png) | ![About](docs/screenshot-about.png) |

## Installation

### Option 1: User-space install (recommended for SteamOS read-only root FS)

```bash
git clone https://github.com/RainBowFl4sh/Frame-Battery-Toolset.git
cd Frame-Battery-Toolset
bash install.sh
```

Or from the release `Source code (zip)` archive:

```bash
unzip Frame-Battery-Toolset-1.0.1a.zip
cd Frame-Battery-Toolset-1.0.1a
bash install.sh
```

What `install.sh` does automatically:
1. Sets up an isolated Python virtual environment in `~/.local/share/fbats/venv`, links `fbats` into `~/.local/bin/fbats`, and adds `~/.local/bin` to `PATH`.
2. Installs the FBaTs icons (48 / 128 / 256 px + SVG) and desktop launcher.
3. Registers *Frame Battery Toolset* in Steam so it appears in Steam's `+` app launcher.
4. Enables and starts the background monitoring service (`fbats.service`) and the SteamVR taskbar panel service (`fbats-overlay.service`).
5. Offers to install the one-time `udev` rule (`/etc/udev/rules.d/90-fbats.rules`) so automatic charge limiting works without root privileges.

### Option 2: Arch Linux package (`PKGBUILD` / prebuilt `.pkg.tar.zst`)

On standard Arch Linux (or SteamOS with an unlocked root filesystem):

```bash
sudo pacman -U fbats-1.0.1a-1-any.pkg.tar.zst
systemctl --user enable --now fbats.service fbats-overlay.service
fbats add-to-steam
```

Or build from source:

```bash
makepkg -si
systemctl --user enable --now fbats.service fbats-overlay.service
fbats add-to-steam
```

## Uninstallation

### User-space install (`install.sh`) – works from **any** terminal folder

You do **not** need the original download folder anymore. Open any terminal and run:

```bash
fbats uninstall
```

This stops and disables both background services (`fbats.service` and `fbats-overlay.service`), removes the Steam shortcut, removes the desktop entry and icons, and deletes `~/.local/bin/fbats` and the Python virtual environment. Your battery history in `~/.local/share/fbats` is preserved unless you pass `--purge`:

```bash
fbats uninstall --purge
```

If you also installed the optional `udev` rule, remove it with:

```bash
sudo rm -f /etc/udev/rules.d/90-fbats.rules
```

*(Alternatively, if you still have the extracted installer folder, you can also run `cd Frame-Battery-Toolset && ./install.sh --uninstall`.)*

### Arch Linux package (`pacman`)

```bash
fbats remove-from-steam
systemctl --user disable --now fbats-overlay.service fbats.service
sudo pacman -R fbats
```

## Permissions for charge limiting & controller vibration (`udev`)

[`packaging/udev/90-fbats.rules`](packaging/udev/90-fbats.rules) grants the `wheel` group write access to battery charge-limit attributes under `/sys/class/power_supply/*` and grants the active user session force-feedback access to controllers (`uaccess`). To install manually:

```bash
sudo install -Dm644 packaging/udev/90-fbats.rules /etc/udev/rules.d/90-fbats.rules
sudo udevadm control --reload-rules
sudo udevadm trigger --subsystem-match=power_supply
```

> **Hardware note:** Not every Snapdragon kernel exposes the same `sysfs` charge-limiting attributes. Run `fbats status` to check which `charge_control_method` was detected on your device. If none is writable (`none`), unplug alerts remain fully functional.

## Usage & CLI

- **Launch UI:** `fbats` or `fbats ui` (or open `FBaTs` on the SteamVR taskbar / *Frame Battery Toolset* in Steam's `+` launcher)
- **Run daemon:** `fbats daemon` (managed automatically by `systemd --user`)
- **Run SteamVR overlay:** `fbats overlay` (managed automatically by `fbats-overlay.service`)
- **Print status JSON:** `fbats status`
- **Check for updates:** `fbats check-update`
- **Steam integration:** `fbats add-to-steam` / `fbats remove-from-steam`
- **Uninstall from anywhere:** `fbats uninstall` (or `fbats uninstall --purge`)
- **Test notifications:**
  ```bash
  fbats test-notify --sound --desktop --haptics --kind full
  ```
- **Simulation mode (testing without hardware):**
  ```bash
  fbats --simulate daemon &
  fbats --simulate ui
  ```

## Architecture & Data Files

| Path | Contents |
| --- | --- |
| `~/.config/fbats/config.json` | Settings (written by UI, hot-reloaded by daemon) |
| `~/.local/share/fbats/fbats.db` | SQLite database (WAL mode) storing samples and charge sessions |
| `~/.local/share/fbats/status.json` | Live daemon status consumed by the UI |
| `~/.cache/fbats/tone-*.wav` | Synthesized alert tones |
| `~/.cache/fbats/author.png` | Cached GitHub profile avatar for the About tab |

### Source Layout

- `src/fbats/battery.py` – Linux `/sys/class/power_supply` reader + SteamVR HMD battery percentage readout + `SimulatedBattery`
- `src/fbats/charge_control.py` – Charge limiting (`charging_pause`, `charging_enable`, `threshold`, `charge_behaviour`, `input_suspend`, `charging_enabled`) with hysteresis
- `src/fbats/health.py` – Per-session Coulomb counting, weighted capacity estimation, and wear model
- `src/fbats/analysis.py` – Charge curve analysis (peak power, avg %/h, slowdown point, segment durations)
- `src/fbats/openvr_bridge.py` – Pure-Python `ctypes` SteamVR bridge (HMD battery %, dual-controller haptics, `vrcmd --notify`)
- `src/fbats/vr_overlay.py` – SteamVR dashboard overlay host (`fbats-overlay.service`) with offscreen Qt rendering and pointer/scroll forwarding
- `src/fbats/vk_overlay.py` – Pure-Python Vulkan 1.1 double-buffered `VkImage` -> `SetOverlayTexture` uploader
- `src/fbats/notify.py` – Independent channels for headset sound, push notifications, and controller vibration
- `src/fbats/daemon.py` – Background daemon with one-shot alert logic and adaptive sampling interval
- `src/fbats/service.py` – `systemd --user` startup/monitoring service control, icon lookup, and universal `fbats uninstall`
- `src/fbats/steam_shortcut.py` – Pure-Python Steam `shortcuts.vdf` integration for automatic Steam launcher registration
- `src/fbats/updater.py` – GitHub release update checker (API + Atom feed fallback), package updater, avatar cache, and changelog formatter
- `src/fbats/ui/` – PySide6 UI styled for SteamOS (`app.py`, `stats.py`, `about.py`, `widgets.py`)

## Development & Tests

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[ui,haptics,dev]"
.venv/bin/ruff check src tests scripts
QT_QPA_PLATFORM=offscreen .venv/bin/pytest -q
```

Regenerate screenshots:

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python scripts/screenshots.py docs
```

## License

[MIT](LICENSE)
