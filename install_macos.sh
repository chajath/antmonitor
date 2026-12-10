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
# Python install the venv was made from (stable path across patch upgrades): the app
# launchers link its libpython
py_root="$(dirname "$(sed -n 's/^home = //p' "$venv/pyvenv.cfg")")"
command -v clang >/dev/null || { echo "clang not found: run 'xcode-select --install'" >&2; exit 1; }

make_app() {
    local name="$1" entry="$2" ico="$3" bundle_id="$4"
    local app="$apps_dir/$name.app"
    rm -f "$venv/bin/$name"  # renamed Python copy from older installs
    rm -rf "$app"
    mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"

    local tmp
    tmp="$(mktemp -d)"
    sips -s format png "$root/antmonitor/$ico" --out "$tmp/icon.png" >/dev/null
    sips -s format icns "$tmp/icon.png" --out "$app/Contents/Resources/icon.icns" >/dev/null
    rm -rf "$tmp"

    # Native executable that runs the venv's Python in-process, so the running app *is*
    # this bundle (Dock name, icon, pinning, single instance). See macos/launcher.c.
    local build
    build="$(mktemp -d)"
    "$venv/bin/python" - "$venv/bin/python" "$entry" "$app_home/$entry.log" > "$build/config.h" <<'PY'
import json, sys
venv_python, entry, log = sys.argv[1:]
print(f"#define VENV_PYTHON {json.dumps(venv_python)}")
print(f"#define ENTRY {json.dumps(entry)}")
print(f"#define LOG_PATH {json.dumps(repr(log))}")
PY
    clang -O2 -include "$build/config.h" -I"$py_root/include/python3.12" \
        -L"$py_root/lib" -lpython3.12 -Wl,-rpath,"$py_root/lib" \
        -o "$app/Contents/MacOS/$name" "$root/macos/launcher.c"
    # libpython's install name is the versioned folder (e.g. 3.12.14); use the stable
    # path so uv patch upgrades don't break the app, then re-sign (required on arm64)
    install_name_tool -change "$(otool -D "$py_root/lib/libpython3.12.dylib" | tail -1)" \
        "$py_root/lib/libpython3.12.dylib" "$app/Contents/MacOS/$name" 2>/dev/null
    codesign --force -s - "$app/Contents/MacOS/$name" 2>/dev/null
    rm -rf "$build"

    cat > "$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key><string>$name</string>
    <key>CFBundleDisplayName</key><string>$name</string>
    <key>CFBundleIdentifier</key><string>$bundle_id</string>
    <key>CFBundleExecutable</key><string>$name</string>
    <key>CFBundleIconFile</key><string>icon</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>1.0.0</string>
    <key>LSMinimumSystemVersion</key><string>11.0</string>
    <key>NSHighResolutionCapable</key><true/>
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
