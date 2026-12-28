#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_ROOT="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor"

chmod +x "$DIR/run.sh" "$DIR/radeon_forge/root_worker.py"

if [[ ! -x "$DIR/native/gpu_stress" ]]; then
    echo "Building native GPU stress binary..."
    gcc -O2 -Wall -Wextra "$DIR/native/gpu_stress.c" -o "$DIR/native/gpu_stress" -lEGL -lGLESv2 -lm
fi

mkdir -p "$APP_DIR" "$ICON_ROOT/scalable/apps" "$ICON_ROOT/256x256/apps" "$ICON_ROOT/64x64/apps"
cp "$DIR/assets/radeon-forge.svg" "$ICON_ROOT/scalable/apps/radeon-forge.svg"
cp "$DIR/assets/radeon-forge.svg" "$ICON_ROOT/scalable/apps/org.cachyos.RadeonForge.svg"
cp "$DIR/assets/icons/hicolor/256x256/apps/radeon-forge.png" "$ICON_ROOT/256x256/apps/radeon-forge.png"
cp "$DIR/assets/icons/hicolor/256x256/apps/org.cachyos.RadeonForge.png" "$ICON_ROOT/256x256/apps/org.cachyos.RadeonForge.png"
cp "$DIR/assets/icons/hicolor/64x64/apps/radeon-forge.png" "$ICON_ROOT/64x64/apps/radeon-forge.png"
cp "$DIR/assets/icons/hicolor/64x64/apps/org.cachyos.RadeonForge.png" "$ICON_ROOT/64x64/apps/org.cachyos.RadeonForge.png"

# Desktop entry named to match GTK application_id so Wayland/KDE/GNOME show the RF icon in taskbar & docks
cat > "$APP_DIR/org.cachyos.RadeonForge.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=RadeonForge
Comment=Automated AMD GPU Overclocking & Telemetry Suite for Linux
Exec=$DIR/run.sh
Icon=org.cachyos.RadeonForge
Terminal=false
Categories=System;HardwareSettings;Monitor;
Keywords=AMD;Radeon;GPU;Overclock;Undervolt;CachyOS;
StartupWMClass=org.cachyos.RadeonForge
EOF

rm -f "$APP_DIR/radeon-forge.desktop"
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$ICON_ROOT" >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APP_DIR" >/dev/null 2>&1 || true

echo "Installed RadeonForge RF icon & desktop launcher to: $APP_DIR/org.cachyos.RadeonForge.desktop"
