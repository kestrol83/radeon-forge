#!/usr/bin/env python3
"""Privileged sysfs apply worker for RadeonForge.

Intended to run via `pkexec python3 -u root_worker.py` (or as root for boot apply).
Communicates over stdin/stdout newline-delimited JSON so a user only authenticates
once per tuning / Auto-OC session. Only writes strictly validated values to AMD GPU
sysfs paths under /sys/class/drm/card*/device.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


CARD_RE = re.compile(r"^card[0-9]+$")


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _write_text(path: Path, value: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(value)
        fh.flush()


def _validate_amd_card(card_name: str) -> Tuple[Path, Optional[Path]]:
    if not CARD_RE.match(card_name):
        raise ValueError(f"Invalid DRM card name: {card_name!r}")
    dev = Path("/sys/class/drm") / card_name / "device"
    if not dev.is_dir():
        raise ValueError(f"DRM device path does not exist: {dev}")
    vendor = _read_text(dev / "vendor")
    if vendor != "0x1002":
        raise ValueError(f"Refusing to touch non-AMD GPU ({vendor})")
    hwmon_dir = None
    hw_root = dev / "hwmon"
    if hw_root.is_dir():
        for c in sorted(hw_root.iterdir()):
            if c.is_dir() and c.name.startswith("hwmon"):
                hwmon_dir = c
                break
    return dev, hwmon_dir


def _parse_od_ranges(od_raw: str) -> Dict[str, Tuple[int, int]]:
    ranges: Dict[str, Tuple[int, int]] = {}
    in_range = False
    for line in od_raw.splitlines():
        s = line.strip()
        if s.endswith(":"):
            in_range = s[:-1].upper() == "OD_RANGE"
            continue
        if in_range:
            m = re.match(
                r"([A-Z0-9_]+):\s*([+-]?\d+)\s*(?:mhz|mv)\s+([+-]?\d+)\s*(?:mhz|mv)",
                s,
                re.IGNORECASE,
            )
            if m:
                ranges[m.group(1).upper()] = (int(m.group(2)), int(m.group(3)))
    return ranges


def _clamp(val: int, bounds: Optional[Tuple[int, int]]) -> int:
    if bounds is None:
        return val
    return max(bounds[0], min(bounds[1], val))


def handle_apply(req: Dict[str, Any]) -> Dict[str, Any]:
    card_name = str(req.get("card", "card0"))
    dev, hwmon = _validate_amd_card(card_name)

    applied: List[str] = []
    warnings: List[str] = []

    od_path = dev / "pp_od_clk_voltage"
    od_raw = _read_text(od_path) or ""
    od_ranges = _parse_od_ranges(od_raw)

    # 1. Power Limit (Watts -> microwatts)
    if req.get("power_cap_w") is not None and hwmon is not None:
        cap_path = hwmon / "power1_cap"
        min_raw = _read_text(hwmon / "power1_cap_min")
        max_raw = _read_text(hwmon / "power1_cap_max")
        uw = int(round(float(req["power_cap_w"]) * 1_000_000))
        if min_raw and max_raw:
            uw = max(int(min_raw), min(int(max_raw), uw))
        _write_text(cap_path, f"{uw}\n")
        applied.append(f"power_cap={uw / 1_000_000:.1f}W")

    # 2. OverDrive clocks & voltage offset
    od_cmds: List[str] = []
    if od_path.is_file():
        if req.get("sclk_offset_mhz") is not None and "SCLK_OFFSET" in od_ranges:
            v = _clamp(int(req["sclk_offset_mhz"]), od_ranges.get("SCLK_OFFSET"))
            od_cmds.append(f"s {v}")
            applied.append(f"sclk_offset={v:+d}MHz")
        elif req.get("sclk_max_mhz") is not None and "SCLK" in od_ranges:
            v = _clamp(int(req["sclk_max_mhz"]), od_ranges.get("SCLK"))
            od_cmds.append(f"s 1 {v}")
            applied.append(f"sclk_max={v}MHz")

        if req.get("vddgfx_offset_mv") is not None and "VDDGFX_OFFSET" in od_ranges:
            v = _clamp(int(req["vddgfx_offset_mv"]), od_ranges.get("VDDGFX_OFFSET"))
            od_cmds.append(f"vo {v}")
            applied.append(f"vddgfx_offset={v:+d}mV")

        if req.get("mclk_max_mhz") is not None and "MCLK" in od_ranges:
            v = _clamp(int(req["mclk_max_mhz"]), od_ranges.get("MCLK"))
            od_cmds.append(f"m 1 {v}")
            applied.append(f"mclk_max={v}MHz")

        if od_cmds:
            for cmd in od_cmds:
                _write_text(od_path, f"{cmd}\n")
            _write_text(od_path, "c\n")

    # 3. Power profile mode (optional)
    if req.get("power_profile_index") is not None:
        pidx = int(req["power_profile_index"])
        perf_path = dev / "power_dpm_force_performance_level"
        prof_path = dev / "pp_power_profile_mode"
        if perf_path.is_file() and prof_path.is_file():
            if pidx == 0:
                _write_text(perf_path, "auto\n")
                applied.append("power_profile=BOOTUP_DEFAULT(auto)")
            else:
                _write_text(perf_path, "manual\n")
                _write_text(prof_path, f"{pidx}\n")
                applied.append(f"power_profile={pidx}")

    # 4. Fast memory timing (only if kernel exposes a sysfs node)
    if req.get("fast_timing_mode") is not None:
        mode = str(req["fast_timing_mode"]).lower()
        found = False
        for candidate in ("pp_od_mem_timing", "mem_timing_level", "gpu_od/mem_ctrl/memory_timing"):
            p = dev / candidate
            if p.is_file():
                _write_text(p, "1\n" if mode == "fast" else "0\n")
                applied.append(f"mem_timing={mode}")
                found = True
                break
        if not found and mode == "fast":
            warnings.append("Fast Memory Timing skipped: unsupported by current Linux amdgpu kernel.")

    return {"ok": True, "applied": applied, "warnings": warnings}


def handle_reset(req: Dict[str, Any]) -> Dict[str, Any]:
    card_name = str(req.get("card", "card0"))
    dev, hwmon = _validate_amd_card(card_name)
    applied: List[str] = []

    od_path = dev / "pp_od_clk_voltage"
    if od_path.is_file():
        _write_text(od_path, "r\n")
        _write_text(od_path, "c\n")
        applied.append("pp_od_clk_voltage=reset")

    if hwmon is not None:
        def_cap = _read_text(hwmon / "power1_cap_default")
        if def_cap:
            _write_text(hwmon / "power1_cap", f"{def_cap}\n")
            applied.append(f"power_cap={int(def_cap) / 1_000_000:.1f}W(default)")

    perf_path = dev / "power_dpm_force_performance_level"
    if perf_path.is_file():
        _write_text(perf_path, "auto\n")
        applied.append("perf_level=auto")

    return {"ok": True, "applied": applied, "warnings": []}


def process_request(req: Dict[str, Any]) -> Dict[str, Any]:
    action = req.get("action")
    if action == "ping":
        return {"ok": True, "euid": os.geteuid()}
    if action == "apply":
        return handle_apply(req)
    if action == "reset":
        return handle_reset(req)
    if action == "quit":
        return {"ok": True, "bye": True}
    return {"ok": False, "error": f"Unknown action: {action!r}"}


def main() -> int:
    # One-shot mode via CLI arg `--oneshot '<json>'` (used by systemd boot service)
    if len(sys.argv) >= 3 and sys.argv[1] == "--oneshot":
        try:
            req = json.loads(sys.argv[2])
            resp = process_request(req)
        except Exception as exc:
            resp = {"ok": False, "error": str(exc)}
        print(json.dumps(resp), flush=True)
        return 0 if resp.get("ok") else 1

    # Interactive JSON-lines mode (used by RadeonForge GUI via pkexec)
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            resp = process_request(req)
        except Exception as exc:
            resp = {"ok": False, "error": str(exc)}
        print(json.dumps(resp), flush=True)
        if resp.get("bye"):
            break
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
