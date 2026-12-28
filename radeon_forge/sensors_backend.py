"""System-wide thermal sensor reader for GPU, CPU, Motherboard, Chipset, RAM, and NVMe."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


@dataclass
class TempReading:
    category: str  # "gpu" | "cpu" | "motherboard" | "system"
    chip: str
    label: str
    temp_c: float
    crit_c: Optional[float] = None
    max_c: Optional[float] = None


@dataclass
class SystemThermalSnapshot:
    cpu_model: str = "Unknown CPU"
    board_vendor: str = ""
    board_name: str = "Unknown Motherboard"
    bios_version: str = ""
    gpu_temps: List[TempReading] = field(default_factory=list)
    cpu_temps: List[TempReading] = field(default_factory=list)
    motherboard_temps: List[TempReading] = field(default_factory=list)
    system_temps: List[TempReading] = field(default_factory=list)
    has_superio_driver: bool = False
    superio_hint: Optional[str] = None


CPU_CHIPS = {"k10temp", "zenpower", "zenergy", "coretemp", "fam15h_power"}
SUPERIO_MB_CHIPS = {
    "nct6775",
    "nct6776",
    "nct6779",
    "nct6791",
    "nct6792",
    "nct6793",
    "nct6795",
    "nct6796",
    "nct6797",
    "nct6798",
    "nct6799",
    "nct6687",
    "nct6683",
    "it87",
    "it8688",
    "it8689",
    "it8665",
    "it8728",
    "asus-ec-sensors",
    "gigabyte_wmi",
    "msi-ec",
    "asusec",
}
CHIPSET_MB_CHIPS = {"prom21_xhci", "acpitz", "amd_pmc", "pch_cannonlake", "pch_skylake"}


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


def get_cpu_model() -> str:
    txt = _read_text(Path("/proc/cpuinfo"))
    if txt:
        for line in txt.splitlines():
            if line.lower().startswith("model name"):
                parts = line.split(":", 1)
                if len(parts) == 2:
                    return parts[1].strip()
    return "Unknown CPU"


def get_board_info() -> tuple[str, str, str]:
    dmi = Path("/sys/class/dmi/id")
    vendor = _read_text(dmi / "board_vendor") or ""
    name = _read_text(dmi / "board_name") or "Unknown Motherboard"
    bios = _read_text(dmi / "bios_version") or ""
    return vendor, name, bios


def _pretty_label(chip: str, raw_label: str, idx: int) -> str:
    if chip == "amdgpu":
        mapping = {
            "edge": "GPU Edge",
            "junction": "GPU Hotspot (Junction)",
            "mem": "GPU VRAM",
        }
        return mapping.get(raw_label.lower(), f"GPU {raw_label}")
    if chip in ("k10temp", "zenpower"):
        mapping = {
            "tctl": "CPU Package (Tctl)",
            "tdie": "CPU Die (Tdie)",
            "tccd1": "CPU CCD1",
            "tccd2": "CPU CCD2",
        }
        return mapping.get(raw_label.lower(), raw_label or f"CPU Temp {idx}")
    if chip == "prom21_xhci":
        return "Motherboard Chipset (AMD Promontory)"
    if chip == "acpitz":
        return f"Motherboard ACPI Zone {idx}"
    if chip == "spd5118":
        return f"DDR5 DIMM ({raw_label or f'Slot {idx}'})"
    if chip == "nvme":
        return f"NVMe {raw_label or f'Sensor {idx}'}"
    if chip.startswith("r8169"):
        return "Motherboard LAN (Realtek)"
    if chip.startswith("mt7921") or chip.startswith("iwlwifi"):
        return "Motherboard Wi-Fi"
    if raw_label:
        return raw_label
    return f"{chip} Temp {idx}"


def read_system_thermals() -> SystemThermalSnapshot:
    """Scan all /sys/class/hwmon devices and categorize GPU, CPU, Motherboard, and System temps."""
    snap = SystemThermalSnapshot()
    snap.cpu_model = get_cpu_model()
    snap.board_vendor, snap.board_name, snap.bios_version = get_board_info()

    hwmon_root = Path("/sys/class/hwmon")
    if not hwmon_root.is_dir():
        return snap

    dimm_counter = 0

    for hdir in sorted(hwmon_root.glob("hwmon*")):
        chip = (_read_text(hdir / "name") or "").strip()
        if not chip:
            continue
        chip_lo = chip.lower()

        # Skip batteries
        if "battery" in chip_lo or "hidpp" in chip_lo:
            continue

        if chip_lo in SUPERIO_MB_CHIPS or chip_lo.startswith(("nct67", "nct66", "it86", "it87")):
            snap.has_superio_driver = True
            category = "motherboard"
        elif chip_lo == "amdgpu":
            category = "gpu"
        elif chip_lo in CPU_CHIPS:
            category = "cpu"
        elif chip_lo in CHIPSET_MB_CHIPS or chip_lo.startswith("pch_"):
            category = "motherboard"
        elif chip_lo.startswith(("r8169", "mt7921", "iwlwifi", "igc", "e1000e")):
            category = "motherboard"
        else:
            category = "system"

        for temp_file in sorted(hdir.glob("temp*_input")):
            stem = temp_file.name.replace("_input", "")  # temp1
            idx_str = stem.replace("temp", "")
            idx = int(idx_str) if idx_str.isdigit() else 1

            raw_val = _read_int(temp_file)
            if raw_val is None:
                continue
            temp_c = raw_val / 1000.0
            # Filter clearly bogus/unconnected Super-I/O pins (-40..150 C valid)
            if temp_c < -20.0 or temp_c > 150.0:
                continue

            raw_label = _read_text(hdir / f"{stem}_label") or ""
            crit_raw = _read_int(hdir / f"{stem}_crit")
            max_raw = _read_int(hdir / f"{stem}_max")
            crit_c = (crit_raw / 1000.0) if (crit_raw and 20000 <= crit_raw <= 150000) else None
            max_c = (max_raw / 1000.0) if (max_raw and 20000 <= max_raw <= 150000) else None

            if chip_lo == "spd5118":
                dimm_counter += 1
                label = f"DDR5 DIMM #{dimm_counter}"
            else:
                label = _pretty_label(chip_lo, raw_label, idx)

            reading = TempReading(
                category=category,
                chip=chip,
                label=label,
                temp_c=round(temp_c, 1),
                crit_c=round(crit_c, 1) if crit_c else None,
                max_c=round(max_c, 1) if max_c else None,
            )

            if category == "gpu":
                snap.gpu_temps.append(reading)
            elif category == "cpu":
                snap.cpu_temps.append(reading)
            elif category == "motherboard":
                snap.motherboard_temps.append(reading)
            else:
                snap.system_temps.append(reading)

    if not snap.has_superio_driver:
        vendor_lo = snap.board_vendor.lower()
        if "asrock" in vendor_lo or "asus" in vendor_lo:
            snap.superio_hint = (
                "Showing Chipset & Onboard sensors. For full VRM/Motherboard fan & temp pins "
                "on ASRock/ASUS boards, load Nuvoton Super-I/O: sudo modprobe nct6775"
            )
        elif "gigabyte" in vendor_lo:
            snap.superio_hint = (
                "Showing Chipset & Onboard sensors. For full VRM/Motherboard sensors on "
                "Gigabyte boards, load: sudo modprobe it87 or gigabyte_wmi"
            )
        else:
            snap.superio_hint = (
                "Showing Chipset & Onboard sensors. Run 'sudo sensors-detect' or load "
                "your board's Super-I/O module (nct6775 / it87) for extra VRM sensors."
            )

    return snap
