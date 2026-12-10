# ANT+ / Bluetooth Heart Rate Monitor

Desktop application for monitoring heart rate (Bluetooth LE straps such as the Coospo H6, or ANT+ via USB dongle) plus FreeStyle Libre glucose (via LibreLinkUp), with a clean, always-on-top overlay mode.

## Features

- 🏃 Real-time heart rate from Bluetooth LE straps (Coospo H6 preferred) or ANT+ devices (watches, chest straps); BLE wins when both are live
- 🩸 FreeStyle Libre glucose with trend arrow via LibreLinkUp (optional)
- 📈 10-minute graph behind the readout: BPM scale on the left, glucose scale on the right
- 🔍 Text scales with the window, so it can be shrunk to a tiny readout
- 📍 Always stays on top of other windows
- 🎨 Transparent overlay mode (press 'O')
- 🖱️ Drag anywhere to move
- ⌨️ Keyboard shortcuts

## Installation & Usage

### Windows app (Start Menu / Desktop shortcut)

```powershell
.\install_windows.ps1
```

This creates an environment under `%LOCALAPPDATA%\antmonitor` (an editable
install of this repo, so `git pull` updates the app) and adds a
**Heart Rate Monitor** and **Glucose Monitor** shortcuts to the Start Menu and Desktop. It runs without
a console window and can be pinned to the taskbar. It uses a uv-managed Python
because the Microsoft Store Python makes the taskbar show the Python icon.

### macOS app (/Applications)

```bash
./install_macos.sh            # Glucose Monitor.app only
./install_macos.sh --with-hr  # also Heart Rate Monitor.app (BLE / ANT+)
```

Needs `uv` (`brew install uv`) and the Xcode command line tools (`xcode-select --install`), which build each app's small launcher ([macos/launcher.c](macos/launcher.c)) that runs Python inside the app. The environment lives in
`~/Library/Application Support/antmonitor` (an editable install, so `git pull`
updates the app) and logs go to `glucose_main.log` there. The first run
creates an empty `~/.antmonitor/librelinkup.json` (mode 600) for your
LibreLinkUp login.

### Quick Start with uvx

```bash
uvx --from . antmonitor
```

Or install and run:

```bash
pip install .
antmonitor
```

### Development Setup

```bash
# Create virtual environment
python -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate

# Install in editable mode
pip install -e .

# Run the application
antmonitor
```

## Requirements

- Python 3.9+
- A Bluetooth LE heart rate strap (e.g. Coospo H6) and a PC with Bluetooth, **or**
  an ANT+ USB dongle (e.g., Garmin AP2USB1.05) and ANT+ heart rate monitor
- macOS/Linux: libusb (`brew install libusb` or `apt install libusb-1.0-0`)

## FreeStyle Libre glucose (optional)

Glucose is read from LibreLinkUp (the follower app's cloud service), so set up
sharing from the LibreLink phone app to a LibreLinkUp account first. Then create
`~/.antmonitor/librelinkup.json` (or point `ANTMONITOR_LLU_CONFIG` at another file):

```json
{ "email": "you@example.com", "password": "...", "region": "" }
```

`region` can be left blank; the login follows LibreLinkUp's region redirect.
Readings refresh every minute. LibreLinkUp's own history has 5-minute
resolution and ends ~20 minutes before the live value, so that stretch is drawn
as a dashed line until the app has recorded real readings.

## Glucose-only display

A separate **Glucose Monitor** app (`antglucose-gui`, or `antmonitor --glucose`)
shows just the Libre reading with a 3-hour graph (target range shaded, scale on
both sides). It never starts Bluetooth or ANT+ heart rate scanning. In the heart
rate app, if no heart rate has arrived for 30 seconds, the heart rate readout is
hidden and glucose takes its place.

## Keyboard Shortcuts

- **O** - Toggle transparent overlay mode
- **Esc** - Exit overlay mode
- **Click & Drag** - Move window anywhere

## First Time Setup

1. Plug in your ANT+ USB dongle
2. Turn on your heart rate monitor and start an activity
3. Run the app - it will automatically connect to device #42687
4. If you need to find your device ID:
   ```bash
   python -m openant scan --device_type HeartRate --auto_create
   ```
   Then update the `device_id` in `antmonitor/main.py`

## Troubleshooting

**Window hangs or freezes:**
- The app uses background threading to prevent UI freezes

**No heart rate data:**
- Ensure your heart rate monitor is actively broadcasting (start a workout)
- Check that the ANT+ dongle is connected
- Use `openant scan` to verify your device ID

**Permission errors (Linux):**
```bash
sudo usermod -a -G plugdev $USER
# Then log out and back in
```

## License

MIT
