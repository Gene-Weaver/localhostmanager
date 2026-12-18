#!/bin/sh
# Sets up the `manager` terminal command and the dock/app-menu icon.
# Safe to run again (for example after moving this folder).
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
APP="$DIR/localhost_manager.py"
PY=/usr/bin/python3

"$PY" -c "import tkinter" 2>/dev/null || {
    echo "tkinter is missing. Install it with: sudo apt install python3-tk"; exit 1; }

mkdir -p "$HOME/bin" "$HOME/.local/share/applications"

cat > "$HOME/bin/manager" <<EOF
#!/bin/sh
# Localhost Manager launcher (written by $DIR/install.sh)
case "\$1" in
    --list|--stop|--update|--version|--launchers|--launch|--add-launcher|--remove-launcher|-h|--help) exec $PY "$APP" "\$@" ;;
esac
# Start it from the systemd user session instead of as a child of this
# terminal. Otherwise, when the terminal lives inside a snap app such as
# VS Code, the desktop groups the window under that app's dock icon.
if command -v systemd-run >/dev/null 2>&1 && \\
   systemd-run --user --collect --quiet $PY "$APP" "\$@" 2>/dev/null; then
    exit 0
fi
setsid -f $PY "$APP" "\$@" >/dev/null 2>&1
EOF
chmod +x "$HOME/bin/manager"

cat > "$HOME/.local/share/applications/localhost-manager.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Localhost Manager
Comment=See which local ports are serving something, and stop them
Exec=$PY "$APP"
Icon=$DIR/icon.png
Terminal=false
Categories=Development;Utility;
StartupWMClass=Localhost-manager
EOF
update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true

# Pin to the GNOME dock if it is not there yet. Skipped with --refresh, which
# the app uses after an update to rewrite the launcher only.
if [ "$1" != "--refresh" ] && command -v gsettings >/dev/null 2>&1; then
    FAV="$(gsettings get org.gnome.shell favorite-apps 2>/dev/null || true)"
    case "$FAV" in
        *localhost-manager.desktop*|"") ;;
        *) gsettings set org.gnome.shell favorite-apps \
               "$(echo "$FAV" | sed "s/]$/, 'localhost-manager.desktop']/")" ;;
    esac
fi
echo "Installed. Type 'manager' or click the dock icon."
