#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
ICON_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/scalable/apps"

chmod +x "$DIR/run.sh" "$DIR/radeon_forge/root_worker.py"

if [[ ! -x "$DIR/native/gpu_stress" ]]; then
    echo "Building native GPU stress binary..."
    gcc -O2 -Wall -Wextra "$DIR/native/gpu_stress.c" -o "$DIR/native/gpu_stress" -lEGL -lGLESv2 -lm
fi

mkdir -p "$APP_DIR" "$ICON_DIR"
cp "$DIR/assets/radeon-forge.svg" "$ICON_DIR/radeon-forge.svg"

cat > "$APP_DIR/radeon-forge.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=RadeonForge
Comment=Automated AMD GPU Overclocking & Telemetry Suite for CachyOS
Exec=$DIR/run.sh
Icon=radeon-forge
Terminal=false
Categories=System;HardwareSettings;Monitor;
Keywords=AMD;Radeon;GPU;Overclock;Undervolt;CachyOS;
EOF

echo "Installed RadeonForge desktop launcher to: $APP_DIR/radeon-forge.desktop"
echo "You can now launch RadeonForge from your CachyOS application menu or run: $DIR/run.sh"
