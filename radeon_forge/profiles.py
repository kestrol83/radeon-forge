"""Profile persistence and CachyOS systemd/Polkit export helpers."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Dict

from .privileged_client import TuningSettings


CONFIG_DIR = Path.home() / ".config" / "radeon-forge"
PROFILES_FILE = CONFIG_DIR / "profiles.json"


def load_profiles() -> Dict[str, TuningSettings]:
    if not PROFILES_FILE.is_file():
        return {}
    try:
        data = json.loads(PROFILES_FILE.read_text(encoding="utf-8"))
        out: Dict[str, TuningSettings] = {}
        for name, vals in data.items():
            out[name] = TuningSettings(**vals)
        return out
    except Exception:
        return {}


def save_profile(name: str, settings: TuningSettings) -> Path:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    existing = load_profiles()
    existing[name] = settings
    raw = {k: asdict(v) for k, v in existing.items()}
    PROFILES_FILE.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    return PROFILES_FILE


def delete_profile(name: str) -> None:
    existing = load_profiles()
    if name in existing:
        del existing[name]
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        raw = {k: asdict(v) for k, v in existing.items()}
        PROFILES_FILE.write_text(json.dumps(raw, indent=2), encoding="utf-8")


def generate_systemd_service(settings: TuningSettings) -> str:
    """Generate a ready-to-install systemd unit to apply a profile on boot in CachyOS."""
    worker = Path(__file__).resolve().parent / "root_worker.py"
    payload = json.dumps({"action": "apply", **asdict(settings)}, separators=(",", ":"))
    escaped = payload.replace('"', '\\"')
    return f"""[Unit]
Description=RadeonForge AMD GPU Overclock Profile Apply
After=multi-user.target

[Service]
Type=oneshot
ExecStart={sys.executable} {worker} --oneshot "{escaped}"

[Install]
WantedBy=multi-user.target
"""
