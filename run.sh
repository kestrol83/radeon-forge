#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [[ ! -x "$DIR/native/gpu_stress" ]]; then
    echo "Compiling native headless EGL/GLES 3.1 GPU stress runner..."
    gcc -O2 -Wall -Wextra "$DIR/native/gpu_stress.c" -o "$DIR/native/gpu_stress" -lEGL -lGLESv2 -lm
fi

export PYTHONPATH="$DIR:${PYTHONPATH:-}"
exec python3 -m radeon_forge.main "$@"
