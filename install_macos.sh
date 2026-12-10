#!/bin/bash
# Installs antmonitor as a macOS app: a dedicated environment under
# ~/Library/Application Support/antmonitor (editable install of this repo, so
# `git pull` updates the app) plus "Glucose Monitor.app" in /Applications.
#
# Pass --with-hr to also create "Heart Rate Monitor.app" (BLE / ANT+).
set -euo pipefail

root="$(cd "$(dirname "$0")" && pwd)"
app_home="$HOME/Library/Application Support/antmonitor"
venv="$app_home/venv"
apps_dir="${ANTMONITOR_APPS_DIR:-/Applications}"

uv="$(command -v uv || true)"
if [ -z "$uv" ]; then
    echo "uv not found: install it with 'brew install uv'" >&2
    exit 1
fi

mkdir -p "$app_home" "$apps_dir"
UV_PYTHON_PREFERENCE=only-managed "$uv" venv --quiet --allow-existing --python 3.12 "$venv"
"$uv" pip install --quiet --python "$venv/bin/python" -e "$root"

make_app() {
    local name="$1" entry="$2" ico="$3" bundle_id="$4"
    local app="$apps_dir/$name.app"
    # A copy of the (statically linked) venv Python named after the app, so the Dock
    # and Activity Monitor show "Glucose Monitor" rather than "python3.12"
    local exe="$venv/bin/$name"
    cp -f "$(readlink -f "$venv/bin/python")" "$exe"
    rm -rf "$app"
    mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"

    local tmp
    tmp="$(mktemp -d)"
    sips -s format png "$root/antmonitor/$ico" --out "$tmp/icon.png" >/dev/null
    sips -s format icns "$tmp/icon.png" --out "$app/Contents/Resources/icon.icns" >/dev/null
    rm -rf "$tmp"

    # The launcher starts Python as its own process and exits instead of exec'ing it:
    # macOS hides menu bar items of a Python process exec'd from a script bundle.
    cat > "$app/Contents/MacOS/launcher" <<EOF
#!/bin/bash
pgrep -qf "^$exe -c" && exit 0
cd "$root"
"$exe" -c "import antmonitor.main as m; m.$entry()" >>"$app_home/$entry.log" 2>&1 &
disown
EOF
    chmod +x "$app/Contents/MacOS/launcher"

    cat > "$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>$name</string>
    <key>CFBundleDisplayName</key><string>$name</string>
    <key>CFBundleIdentifier</key><string>$bundle_id</string>
    <key>CFBundleExecutable</key><string>launcher</string>
    <key>CFBundleIconFile</key><string>icon</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>1.0.0</string>
    <key>LSMinimumSystemVersion</key><string>11.0</string>
    <key>NSHighResolutionCapable</key><true/>
    <!-- The launcher exits once Python is up; Python shows the Dock icon itself -->
    <key>LSUIElement</key><true/>
    <key>NSBluetoothAlwaysUsageDescription</key><string>Reads heart rate from a Bluetooth chest strap.</string>
</dict>
</plist>
EOF
    # Refresh Finder/Dock's view of the bundle
    touch "$app"
    /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$app" >/dev/null 2>&1 || true
    echo "Created $app"
}

make_app "Glucose Monitor" glucose_main glucose.ico io.github.chajath.antmonitor.glucose
if [ "${1:-}" = "--with-hr" ]; then
    make_app "Heart Rate Monitor" main icon.ico io.github.chajath.antmonitor.hr
fi

cfg="${ANTMONITOR_LLU_CONFIG:-$HOME/.antmonitor/librelinkup.json}"
if [ ! -f "$cfg" ]; then
    mkdir -p "$(dirname "$cfg")"
    printf '{ "email": "", "password": "", "region": "" }\n' > "$cfg"
    chmod 600 "$cfg"
    echo "Created $cfg: fill in your LibreLinkUp email and password"
fi
