"""AMD GPU sysfs discovery, live telemetry, and OverDrive state parser."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple


@dataclass
class RangeInt:
    min_val: int
    max_val: int


@dataclass
class OverDriveState:
    """Parsed contents of pp_od_clk_voltage (supports RDNA 4 offset & RDNA 2/3 min-max formats)."""

    available: bool = False
    architecture_mode: str = "unknown"  # "rdna4_offset" | "legacy_minmax" | "unknown"
    raw_text: str = ""

    # RDNA 4 style: OD_SCLK_OFFSET
    sclk_offset_mhz: Optional[int] = None
    sclk_offset_range: Optional[RangeInt] = None

    # RDNA 2/3 style: OD_SCLK 0: min, 1: max
    sclk_min_mhz: Optional[int] = None
    sclk_max_mhz: Optional[int] = None
    sclk_range: Optional[RangeInt] = None

    # Memory clock (OD_MCLK)
    mclk_min_mhz: Optional[int] = None
    mclk_max_mhz: Optional[int] = None
    mclk_range: Optional[RangeInt] = None

    # Voltage offset (OD_VDDGFX_OFFSET)
    vddgfx_offset_mv: Optional[int] = None
    vddgfx_offset_range: Optional[RangeInt] = None

    # Fast memory timing probe (upstream Linux amdgpu does not yet expose VRAM strap switching)
    fast_timing_supported: bool = False
    fast_timing_sysfs_path: Optional[str] = None
    fast_timing_mode: str = "normal"  # "normal" | "fast"
    fast_timing_reason: str = (
        "Linux amdgpu kernel driver does not expose VBIOS VRAM timing straps "
        "(Adrenalin Fast Timing uses closed Windows ADL/PMFW calls). "
        "RadeonForge probes sysfs automatically if a future kernel exposes it."
    )


@dataclass
class PowerProfileInfo:
    active_index: int = 0
    active_name: str = "BOOTUP_DEFAULT"
    available: List[Tuple[int, str]] = field(default_factory=list)


@dataclass
class FanCurvePoint:
    index: int
    temp_c: int
    speed_pct: int


@dataclass
class FanControlState:
    """Parsed contents of /sys/class/drm/card*/device/gpu_od/fan_ctrl/*."""

    available: bool = False
    using_vbios_default: bool = True
    points: List[FanCurvePoint] = field(default_factory=list)
    temp_range: RangeInt = field(default_factory=lambda: RangeInt(25, 100))
    speed_range: RangeInt = field(default_factory=lambda: RangeInt(15, 100))

    zero_rpm_enable: Optional[bool] = None
    zero_rpm_stop_temp: Optional[int] = None
    zero_rpm_stop_range: RangeInt = field(default_factory=lambda: RangeInt(30, 80))

    minimum_pwm: Optional[int] = None
    minimum_pwm_range: RangeInt = field(default_factory=lambda: RangeInt(15, 100))

    target_temp: Optional[int] = None
    target_temp_range: RangeInt = field(default_factory=lambda: RangeInt(25, 105))

    acoustic_limit_rpm: Optional[int] = None
    acoustic_limit_range: RangeInt = field(default_factory=lambda: RangeInt(500, 5000))

    acoustic_target_rpm: Optional[int] = None
    acoustic_target_range: RangeInt = field(default_factory=lambda: RangeInt(500, 5000))


@dataclass
class GpuTelemetry:
    # Temperatures (°C)
    temp_edge_c: Optional[float] = None
    temp_junction_c: Optional[float] = None
    temp_mem_c: Optional[float] = None
    temp_edge_crit_c: Optional[float] = None
    temp_junction_crit_c: Optional[float] = None
    temp_mem_crit_c: Optional[float] = None

    # Clocks & Voltage
    sclk_mhz: Optional[int] = None
    mclk_mhz: Optional[int] = None
    vddgfx_mv: Optional[int] = None

    # Power (Watts)
    power_draw_w: Optional[float] = None
    power_cap_w: Optional[float] = None
    power_cap_default_w: Optional[float] = None
    power_cap_min_w: Optional[float] = None
    power_cap_max_w: Optional[float] = None

    # Utilization & VRAM
    gpu_busy_pct: Optional[int] = None
    mem_busy_pct: Optional[int] = None
    vram_used_mb: Optional[float] = None
    vram_total_mb: Optional[float] = None

    # Cooling
    fan_rpm: Optional[int] = None
    fan_max_rpm: Optional[int] = None
    fan_pwm_pct: Optional[int] = None

    # Performance level
    perf_level: str = "auto"

    @property
    def effective_vram_mhz(self) -> Optional[int]:
        """GDDR6 effective clock (2x MCLK in Adrenalin UI display)."""
        if self.mclk_mhz is None:
            return None
        return self.mclk_mhz * 2

    @property
    def effective_vram_gbps(self) -> Optional[float]:
        """GDDR6 effective data rate (16x base MCLK / 1000)."""
        if self.mclk_mhz is None:
            return None
        return round((self.mclk_mhz * 16.0) / 1000.0, 2)


@dataclass
class AmdGpuDevice:
    card_name: str  # e.g., "card1"
    device_path: Path
    hwmon_path: Optional[Path]
    pci_slot: str
    vendor_id: str
    device_id: str
    display_name: str
    subsystem_name: str
    vbios_version: str
    vram_vendor: str
    vram_total_gb: float
    overdrive_enabled: bool
    ppfeaturemask: str


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _read_int(path: Path) -> Optional[int]:
    txt = _read_text(path)
    if txt is None:
        return None
    try:
        return int(txt)
    except ValueError:
        return None


def _find_hwmon_dir(device_path: Path) -> Optional[Path]:
    hwmon_root = device_path / "hwmon"
    if not hwmon_root.is_dir():
        return None
    for child in sorted(hwmon_root.iterdir()):
        if child.is_dir() and child.name.startswith("hwmon"):
            return child
    return None


def _lspci_names(pci_slot: str) -> Tuple[str, str]:
    """Return (gpu_name, subsystem_name) from lspci -s <slot> -v."""
    display = f"AMD Radeon GPU ({pci_slot})"
    subsys = ""
    try:
        out = subprocess.check_output(
            ["lspci", "-s", pci_slot, "-v"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2,
        )
        lines = out.splitlines()
        if lines:
            # e.g. 03:00.0 VGA compatible controller: Advanced Micro Devices, Inc. [AMD/ATI] Navi 48 [Radeon RX 9070/9070 XT/9070 GRE] (rev c0)
            m = re.search(r"\[Radeon[^\]]+\]", lines[0])
            if m:
                display = "AMD " + m.group(0).strip("[]")
            else:
                parts = lines[0].split(": ", 1)
                if len(parts) == 2:
                    display = parts[1].strip()
        for line in lines[1:]:
            if "Subsystem:" in line:
                subsys = line.split("Subsystem:", 1)[1].strip()
                # Prefer clean bracketed model name if available
                m2 = re.search(r"\[([^\]]*Radeon[^\]]*)\]", subsys)
                if m2:
                    display = m2.group(1).strip()
                break
    except Exception:
        pass
    return display, subsys


def read_ppfeaturemask() -> Tuple[str, bool]:
    """Return (hex_string, overdrive_bit_enabled)."""
    raw = _read_text(Path("/sys/module/amdgpu/parameters/ppfeaturemask"))
    if not raw:
        return "unknown", False
    try:
        val = int(raw, 0)
        # Bit 14 (0x4000) = PP_OVERDRIVE_MASK
        return hex(val), bool(val & 0x4000)
    except ValueError:
        return raw, False


def check_conflicting_daemons() -> List[str]:
    """Detect other GPU tuning daemons (e.g., lactd, corectrl) that may overwrite sysfs."""
    active: List[str] = []
    for svc in ("lactd", "amdgpu-fan", "radeon-profile-daemon"):
        try:
            res = subprocess.run(
                ["systemctl", "is-active", "--quiet", svc],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                active.append(svc)
        except Exception:
            pass
    return active


def discover_amd_gpus() -> List[AmdGpuDevice]:
    """Discover all AMD GPUs exposed under /sys/class/drm/card*."""
    drm_root = Path("/sys/class/drm")
    gpus: List[AmdGpuDevice] = []
    if not drm_root.is_dir():
        return gpus

    ppmask_hex, od_bit = read_ppfeaturemask()

    for card in sorted(drm_root.glob("card[0-9]*")):
        if "-" in card.name:
            continue
        dev = card / "device"
        vendor = _read_text(dev / "vendor")
        if vendor != "0x1002":
            continue
        device_id = _read_text(dev / "device") or "unknown"
        uevent = _read_text(dev / "uevent") or ""
        pci_slot = "unknown"
        for line in uevent.splitlines():
            if line.startswith("PCI_SLOT_NAME="):
                pci_slot = line.split("=", 1)[1].strip()
                break

        display_name, subsystem_name = _lspci_names(pci_slot)
        hwmon = _find_hwmon_dir(dev)
        vbios = _read_text(dev / "vbios_version") or "Unknown"
        vram_vendor = (_read_text(dev / "mem_info_vram_vendor") or "Unknown").capitalize()
        vram_bytes = _read_int(dev / "mem_info_vram_total") or 0
        vram_gb = round(vram_bytes / (1024**3), 1)
        od_file_exists = (dev / "pp_od_clk_voltage").is_file()

        gpus.append(
            AmdGpuDevice(
                card_name=card.name,
                device_path=dev,
                hwmon_path=hwmon,
                pci_slot=pci_slot,
                vendor_id=vendor,
                device_id=device_id,
                display_name=display_name,
                subsystem_name=subsystem_name,
                vbios_version=vbios,
                vram_vendor=vram_vendor,
                vram_total_gb=vram_gb,
                overdrive_enabled=od_bit and od_file_exists,
                ppfeaturemask=ppmask_hex,
            )
        )
    return gpus


def parse_overdrive_state(gpu: AmdGpuDevice) -> OverDriveState:
    """Parse pp_od_clk_voltage into a structured OverDriveState."""
    state = OverDriveState()
    od_path = gpu.device_path / "pp_od_clk_voltage"
    raw = _read_text(od_path)
    if not raw:
        return state

    state.available = True
    state.raw_text = raw

    # Probe any future kernel fast-timing sysfs node
    for candidate in (
        "pp_od_mem_timing",
        "mem_timing_level",
        "gpu_od/mem_ctrl/memory_timing",
    ):
        p = gpu.device_path / candidate
        if p.is_file():
            state.fast_timing_supported = True
            state.fast_timing_sysfs_path = str(p)
            cur = (_read_text(p) or "").lower()
            state.fast_timing_mode = "fast" if ("fast" in cur or cur == "1") else "normal"
            state.fast_timing_reason = f"Supported via sysfs: {candidate}"
            break

    section = ""
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.endswith(":"):
            section = s[:-1].upper()
            continue

        if section == "OD_SCLK_OFFSET":
            m = re.match(r"([+-]?\d+)\s*mhz", s, re.IGNORECASE)
            if m:
                state.sclk_offset_mhz = int(m.group(1))
                state.architecture_mode = "rdna4_offset"

        elif section == "OD_SCLK":
            m = re.match(r"(\d+):\s*(\d+)\s*mhz", s, re.IGNORECASE)
            if m:
                idx, val = int(m.group(1)), int(m.group(2))
                if idx == 0:
                    state.sclk_min_mhz = val
                elif idx == 1:
                    state.sclk_max_mhz = val
                if state.architecture_mode == "unknown":
                    state.architecture_mode = "legacy_minmax"

        elif section == "OD_MCLK":
            m = re.match(r"(\d+):\s*(\d+)\s*mhz", s, re.IGNORECASE)
            if m:
                idx, val = int(m.group(1)), int(m.group(2))
                if idx == 0:
                    state.mclk_min_mhz = val
                elif idx == 1:
                    state.mclk_max_mhz = val

        elif section == "OD_VDDGFX_OFFSET":
            m = re.match(r"([+-]?\d+)\s*mv", s, re.IGNORECASE)
            if m:
                state.vddgfx_offset_mv = int(m.group(1))

        elif section == "OD_RANGE":
            m = re.match(
                r"([A-Z0-9_]+):\s*([+-]?\d+)\s*(?:mhz|mv)\s+([+-]?\d+)\s*(?:mhz|mv)",
                s,
                re.IGNORECASE,
            )
            if m:
                key = m.group(1).upper()
                lo, hi = int(m.group(2)), int(m.group(3))
                if key == "SCLK_OFFSET":
                    state.sclk_offset_range = RangeInt(lo, hi)
                    state.architecture_mode = "rdna4_offset"
                elif key == "SCLK":
                    state.sclk_range = RangeInt(lo, hi)
                elif key == "MCLK":
                    state.mclk_range = RangeInt(lo, hi)
                elif key == "VDDGFX_OFFSET":
                    state.vddgfx_offset_range = RangeInt(lo, hi)

    return state


def read_power_profiles(gpu: AmdGpuDevice) -> PowerProfileInfo:
    """Parse pp_power_profile_mode to list and detect active AMD DPM power profile."""
    info = PowerProfileInfo()
    raw = _read_text(gpu.device_path / "pp_power_profile_mode")
    if not raw:
        return info

    for line in raw.splitlines():
        m = re.match(r"^\s*(\d+)\s+([A-Z0-9_]+)\s*(\*?)\s*:", line)
        if m:
            idx = int(m.group(1))
            name = m.group(2).strip()
            active = m.group(3) == "*"
            info.available.append((idx, name))
            if active:
                info.active_index = idx
                info.active_name = name
    return info


def _parse_single_od_value_and_range(path: Path) -> Tuple[Optional[int], Optional[RangeInt]]:
    raw = _read_text(path)
    if not raw:
        return None, None
    val: Optional[int] = None
    rng: Optional[RangeInt] = None
    in_range = False
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.upper() == "OD_RANGE:":
            in_range = True
            continue
        if s.endswith(":"):
            in_range = False
            continue
        if in_range:
            m = re.search(r":\s*(\d+)\s+(\d+)", s)
            if m:
                rng = RangeInt(int(m.group(1)), int(m.group(2)))
        elif val is None:
            m = re.match(r"^(-?\d+)", s)
            if m:
                val = int(m.group(1))
    return val, rng


def parse_fan_control_state(gpu: AmdGpuDevice) -> FanControlState:
    """Parse RDNA3/4 hardware fan control settings under gpu_od/fan_ctrl/."""
    fc = FanControlState()
    fan_dir = gpu.device_path / "gpu_od" / "fan_ctrl"
    curve_path = fan_dir / "fan_curve"
    raw_curve = _read_text(curve_path)
    if not raw_curve:
        return fc

    fc.available = True
    in_range = False
    for line in raw_curve.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.upper() == "OD_RANGE:":
            in_range = True
            continue
        if s.endswith(":"):
            in_range = False
            continue
        if not in_range:
            m = re.match(r"(\d+):\s*(\d+)C\s+(\d+)%", s, re.IGNORECASE)
            if m:
                fc.points.append(
                    FanCurvePoint(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                )
        else:
            mt = re.search(r"temp\):\s*(\d+)C\s+(\d+)C", s, re.IGNORECASE)
            if mt:
                fc.temp_range = RangeInt(int(mt.group(1)), int(mt.group(2)))
            ms = re.search(r"speed\):\s*(\d+)%\s+(\d+)%", s, re.IGNORECASE)
            if ms:
                fc.speed_range = RangeInt(int(ms.group(1)), int(ms.group(2)))

    fc.using_vbios_default = all(p.temp_c == 0 and p.speed_pct == 0 for p in fc.points)

    z_val, _ = _parse_single_od_value_and_range(fan_dir / "fan_zero_rpm_enable")
    if z_val is not None:
        fc.zero_rpm_enable = bool(z_val)

    zs_val, zs_rng = _parse_single_od_value_and_range(fan_dir / "fan_zero_rpm_stop_temperature")
    if zs_val is not None:
        fc.zero_rpm_stop_temp = zs_val
    if zs_rng is not None:
        fc.zero_rpm_stop_range = zs_rng

    mp_val, mp_rng = _parse_single_od_value_and_range(fan_dir / "fan_minimum_pwm")
    if mp_val is not None:
        fc.minimum_pwm = mp_val
    if mp_rng is not None:
        fc.minimum_pwm_range = mp_rng

    tt_val, tt_rng = _parse_single_od_value_and_range(fan_dir / "fan_target_temperature")
    if tt_val is not None:
        fc.target_temp = tt_val
    if tt_rng is not None:
        fc.target_temp_range = tt_rng

    al_val, al_rng = _parse_single_od_value_and_range(fan_dir / "acoustic_limit_rpm_threshold")
    if al_val is not None:
        fc.acoustic_limit_rpm = al_val
    if al_rng is not None:
        fc.acoustic_limit_range = al_rng

    at_val, at_rng = _parse_single_od_value_and_range(fan_dir / "acoustic_target_rpm_threshold")
    if at_val is not None:
        fc.acoustic_target_rpm = at_val
    if at_rng is not None:
        fc.acoustic_target_range = at_rng

    return fc


def read_gpu_telemetry(gpu: AmdGpuDevice) -> GpuTelemetry:
    """Read live GPU metrics from hwmon and DRM sysfs."""
    t = GpuTelemetry()
    dev = gpu.device_path
    hw = gpu.hwmon_path

    t.gpu_busy_pct = _read_int(dev / "gpu_busy_percent")
    t.mem_busy_pct = _read_int(dev / "mem_busy_percent")
    t.perf_level = _read_text(dev / "power_dpm_force_performance_level") or "auto"

    vram_used = _read_int(dev / "mem_info_vram_used")
    vram_total = _read_int(dev / "mem_info_vram_total")
    if vram_used is not None:
        t.vram_used_mb = round(vram_used / (1024**2), 1)
    if vram_total is not None:
        t.vram_total_mb = round(vram_total / (1024**2), 1)

    if hw is None:
        return t

    # Temperatures by label (edge, junction, mem)
    temp_map: Dict[str, Tuple[Optional[float], Optional[float]]] = {}
    for idx in range(1, 8):
        inp = _read_int(hw / f"temp{idx}_input")
        if inp is None:
            continue
        lbl = (_read_text(hw / f"temp{idx}_label") or f"temp{idx}").lower()
        crit_raw = _read_int(hw / f"temp{idx}_crit")
        temp_map[lbl] = (inp / 1000.0, crit_raw / 1000.0 if crit_raw else None)

    if "edge" in temp_map:
        t.temp_edge_c, t.temp_edge_crit_c = temp_map["edge"]
    if "junction" in temp_map:
        t.temp_junction_c, t.temp_junction_crit_c = temp_map["junction"]
    if "mem" in temp_map:
        t.temp_mem_c, t.temp_mem_crit_c = temp_map["mem"]

    # Frequencies by label
    for idx in (1, 2, 3):
        f_hz = _read_int(hw / f"freq{idx}_input")
        if f_hz is None:
            continue
        flbl = (_read_text(hw / f"freq{idx}_label") or "").lower()
        mhz = round(f_hz / 1_000_000)
        if flbl == "sclk" or (flbl == "" and idx == 1):
            t.sclk_mhz = mhz
        elif flbl == "mclk" or (flbl == "" and idx == 2):
            t.mclk_mhz = mhz

    # Voltage (mV)
    t.vddgfx_mv = _read_int(hw / "in0_input")

    # Power (microwatts -> Watts)
    p_avg = _read_int(hw / "power1_average")
    if p_avg is None:
        p_avg = _read_int(hw / "power1_input")
    if p_avg is not None:
        t.power_draw_w = round(p_avg / 1_000_000.0, 1)

    for attr, fname in (
        ("power_cap_w", "power1_cap"),
        ("power_cap_default_w", "power1_cap_default"),
        ("power_cap_min_w", "power1_cap_min"),
        ("power_cap_max_w", "power1_cap_max"),
    ):
        val = _read_int(hw / fname)
        if val is not None:
            setattr(t, attr, round(val / 1_000_000.0, 1))

    # Fan
    t.fan_rpm = _read_int(hw / "fan1_input")
    t.fan_max_rpm = _read_int(hw / "fan1_max")
    pwm = _read_int(hw / "pwm1")
    pwm_max = _read_int(hw / "pwm1_max") or 255
    if pwm is not None and pwm_max > 0:
        t.fan_pwm_pct = round((pwm / pwm_max) * 100)

    return t
