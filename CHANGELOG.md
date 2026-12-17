# Changelog

## 1.0.1a

### Fixed
- **Battery health showed ~90 % on new Steam Frame headsets** (*Overview* tab): Valve caps charging at 8.80 V
  (~90.6 % of the raw cell) and rescales SteamOS's percentage so 100 % in the UI matches ~90.6 % raw cell.
  Capacity estimation now uses the unscaled kernel fuel-gauge percentage (`raw_percent`) as its denominator
  against `charge_full_design_mah`, while the UI, charge limit, alerts and charts keep displaying SteamOS's
  exact percentage
- **Charging in sleep / standby** (*Overview* and *Statistics* tabs): when the headset sleeps while charging,
  the hardware Coulomb counter (`charge_now_mah`) now bridges the sleep gap instead of adding 0 mAh against
  the full percentage gain. Unplugging and replugging during sleep now splits into separate sessions, and
  implausible capacity outliers from earlier sessions are filtered out automatically
- **Charge limit, daemon and overlay after waking from sleep**: the daemon and SteamVR overlay now detect
  suspend/resume via `CLOCK_BOOTTIME` and wake up immediately (re-verifying `pm8550b-charger/charging_pause`
  in sysfs in case firmware or kernel reset it during sleep, and refreshing the overlay panel). The UI no
  longer flashes "Daemon not running!" right after resume while the daemon is still alive
- **Session dropdown in VR overlay** (*Statistics* tab): fixed `QComboBox` dropdown popups shifting to the
  left over the `1h-24h` buttons due to Qt's offscreen 800x800 screen limit. When no charging sessions have
  been recorded yet, the session selector is cleanly disabled with a "no sessions yet" hint

### Changed
- **Release packages**: `SHA256SUMS.txt` now covers only the built release packages (`.pkg.tar.zst` and
  `.whl`), relying on GitHub's built-in `Source code (zip)` archive; README install commands use `bash install.sh`

## 1.0a

### New
- **Battery health and wear estimation** (*Overview* tab): measures charged mAh during each charging session
  (Coulomb counting) to estimate remaining battery capacity, health percentage, charge cycles and SoC-weighted
  wear cycles, alongside the fuel-gauge values reported by the kernel
- **Automatic charge limit** (*Settings* tab): stops charging automatically at a configurable threshold
  (default 80 %, range 50-100 %, with hysteresis) so the battery lasts longer. Tested on Steam Frame via
  Qualcomm PM8550B `charging_pause`, with fallbacks for `charge_control_end_threshold`, `charge_behaviour`,
  `charging_enable`, `input_suspend` and `charging_enabled`. Can be switched off at any time
- **Charge-complete and low-battery alerts** (*Settings* tab): notifies you when the target charge level is
  reached (default 80 %) so you can unplug the charger, and warns early while discharging (default 20 %). Both
  thresholds are configurable and can be turned on or off independently
- **Notification channels** (*Settings* tab): choose freely between **Headset sound** (PipeWire / PulseAudio
  with volume slider), **Push notification** (native SteamVR HUD toast via `vrcmd --notify` and desktop
  `notify-send`) and **Controller vibration** (SteamVR dual-controller haptics via OpenVR plus `evdev` rumble
  fallback, with strength slider). Every channel has its own switch (all on by default) and a Test button
- **Statistics and charging graph** (*Statistics* tab): shows battery level (%) and charging power (W) for
  individual charging sessions and rolling time ranges (`1h`, `3h`, `6h`, `12h`, `24h`), marks where charging
  slowed down, lists 0-50 % / 50-80 % / 80-100 % durations and keeps a full session table
- **SteamVR taskbar panel and background service** (*Settings* tab): runs as a native SteamVR dashboard panel
  (`FBaTs` on the bottom taskbar, full name *Frame Battery Toolset* in Steam's app launcher) and monitors the
  battery in the background after boot. Both autostart and background monitoring can be toggled in *Settings*
- **About tab and update check** (*About* tab): links to the repository, releases, issue tracker and optional
  PayPal support, built-in changelog viewer and automatic or manual GitHub update checks (with Atom release-feed
  fallback)

### Under the hood
- **Zero-flicker SteamVR overlay**: renders the Qt interface offscreen and submits frames to OpenVR through a
  pure-Python double-buffered Vulkan 1.1 `VkImage` (`SetOverlayTexture`) pipeline with laser-pointer hover,
  clicks, slider dragging and thumbstick scrolling
- **Exact SteamOS battery readout**: reads the HMD battery percentage from SteamVR (`Prop_DeviceBatteryPercentage_Float`)
  so the displayed percentage matches SteamOS 1:1
- **SteamOS and Arch packaging**: user-space `install.sh` for read-only SteamOS root filesystems (adds
  `~/.local/bin` to `PATH`, registers icons and `systemd --user` services, installs the optional `udev` rule
  and supports `fbats uninstall` from any folder) alongside an Arch `PKGBUILD` package
