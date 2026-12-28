"""Profile persistence and boot-apply service status inspection."""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Dict, Optional

from .privileged_client import TuningSettings


CONFIG_DIR = Path.home() / ".config" / "radeon-forge"
PROFILES_FILE = CONFIG_DIR / "profiles.json"

BOOT_UNIT_PATH = Path("/etc/systemd/system/radeon-forge-apply.service")
BOOT_WANTS_LINK = Path("/etc/systemd/system/multi-user.target.wants/radeon-forge-apply.service")
BOOT_PROFILE_PATH = Path("/etc/radeon-forge/boot-profile.json")


@dataclass
class BootServiceStatus:
    enabled: bool = False
    summary: str = "Not enabled"
    has_fan_curve: bool = False


def get_boot_service_status() -> BootServiceStatus:
    """Read current Apply-on-Boot status without requiring root privileges."""
    enabled = BOOT_UNIT_PATH.is_file() and BOOT_WANTS_LINK.exists()
    if not enabled:
        return BootServiceStatus(enabled=False, summary="Not enabled", has_fan_curve=False)

    summary = "Enabled on boot"
    has_fan = False
    if BOOT_PROFILE_PATH.is_file():
        try:
            data = json.loads(BOOT_PROFILE_PATH.read_text(encoding="utf-8"))
            t = data.get("tuning", {})
            parts = []
            if t.get("vddgfx_offset_mv") is not None:
                parts.append(f"{int(t['vddgfx_offset_mv']):+d} mV")
            if t.get("sclk_offset_mhz") is not None:
                parts.append(f"{int(t['sclk_offset_mhz']):+d} MHz")
            if t.get("power_cap_w") is not None:
                parts.append(f"{float(t['power_cap_w']):.0f} W")
            if t.get("mclk_max_mhz") is not None:
                parts.append(f"VRAM {int(t['mclk_max_mhz'])} MHz")
            if isinstance(data.get("fan"), dict):
                has_fan = True
                parts.append("Custom Fan Curve")
            if parts:
                summary = " · ".join(parts)
        except Exception:
            pass
    return BootServiceStatus(enabled=True, summary=summary, has_fan_curve=has_fan)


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
    """Legacy helper returning systemd unit text."""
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
