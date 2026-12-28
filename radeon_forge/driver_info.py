"""Linux AMD GPU driver, kernel, Mesa, Vulkan, package, and firmware inspector."""

from __future__ import annotations

import platform
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .sysfs_backend import AmdGpuDevice, check_conflicting_daemons, read_ppfeaturemask


@dataclass
class DriverInfo:
    distro_name: str = "Linux"
    kernel_release: str = ""
    kernel_version: str = ""
    kernel_driver: str = "amdgpu"
    ppfeaturemask: str = "unknown"
    overdrive_bit_enabled: bool = False
    boot_cmdline: str = ""
    mesa_package: str = "Not detected"
    vulkan_driver_pkg: str = "Not detected"
    opengl_renderer: str = "Not detected"
    opengl_version: str = "Not detected"
    vulkan_api_version: str = "Not detected"
    vulkan_device_name: str = "Not detected"
    vulkan_driver_info: str = "Not detected"
    packages: List[Tuple[str, str]] = field(default_factory=list)
    firmware_versions: Dict[str, str] = field(default_factory=dict)
    pp_features_enabled: List[str] = field(default_factory=list)
    pp_features_disabled: List[str] = field(default_factory=list)
    conflicting_daemons: List[str] = field(default_factory=list)


def _read_text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _run_cmd(args: List[str], timeout: float = 3.0) -> str:
    try:
        return subprocess.check_output(
            args, text=True, stderr=subprocess.DEVNULL, timeout=timeout
        )
    except Exception:
        return ""


def collect_driver_info(gpu: Optional[AmdGpuDevice]) -> DriverInfo:
    """Gather comprehensive Linux AMD GPU driver, firmware, Mesa, and Vulkan stack info."""
    info = DriverInfo()
    info.kernel_release = platform.release()
    info.kernel_version = platform.version()

    # Distro info (/etc/os-release)
    os_rel = _read_text(Path("/etc/os-release")) or ""
    for line in os_rel.splitlines():
        if line.startswith("PRETTY_NAME="):
            info.distro_name = line.split("=", 1)[1].strip().strip('"')
            break

    info.boot_cmdline = _read_text(Path("/proc/cmdline")) or ""
    info.ppfeaturemask, info.overdrive_bit_enabled = read_ppfeaturemask()
    info.conflicting_daemons = check_conflicting_daemons()

    # Arch / CachyOS packages
    pkg_list = [
        "linux-cachyos",
        "linux-cachyos-headers",
        "mesa",
        "lib32-mesa",
        "vulkan-radeon",
        "lib32-vulkan-radeon",
        "xf86-video-amdgpu",
        "linux-firmware-amdgpu",
        "rocm-opencl-runtime",
        "lact",
        "corectrl",
    ]
    out = _run_cmd(["pacman", "-Q"] + pkg_list)
    if not out:
        # Query individually because pacman -Q exits non-zero if any single package is missing
        for pkg in pkg_list:
            single = _run_cmd(["pacman", "-Q", pkg]).strip()
            if single:
                parts = single.split(None, 1)
                if len(parts) == 2:
                    info.packages.append((parts[0], parts[1]))
    else:
        for line in out.splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2:
                info.packages.append((parts[0], parts[1]))

    pkg_dict = dict(info.packages)
    if "mesa" in pkg_dict:
        info.mesa_package = f"mesa {pkg_dict['mesa']}"
    if "vulkan-radeon" in pkg_dict:
        info.vulkan_driver_pkg = f"vulkan-radeon {pkg_dict['vulkan-radeon']}"

    # OpenGL via glxinfo -B
    glx = _run_cmd(["glxinfo", "-B"], timeout=2.5)
    for line in glx.splitlines():
        s = line.strip()
        if s.startswith("OpenGL renderer string:"):
            info.opengl_renderer = s.split(":", 1)[1].strip()
        elif s.startswith("OpenGL core profile version string:"):
            info.opengl_version = s.split(":", 1)[1].strip()
        elif s.startswith("OpenGL version string:") and info.opengl_version == "Not detected":
            info.opengl_version = s.split(":", 1)[1].strip()

    # Vulkan via vulkaninfo --summary
    vk = _run_cmd(["vulkaninfo", "--summary"], timeout=3.0)
    for line in vk.splitlines():
        s = line.strip()
        if s.startswith("Vulkan Instance Version:"):
            info.vulkan_api_version = s.split(":", 1)[1].strip()
        elif s.startswith("deviceName") and "=" in s and info.vulkan_device_name == "Not detected":
            info.vulkan_device_name = s.split("=", 1)[1].strip()
        elif s.startswith("driverInfo") and "=" in s and info.vulkan_driver_info == "Not detected":
            info.vulkan_driver_info = s.split("=", 1)[1].strip()
        elif s.startswith("driverName") and "=" in s and info.vulkan_driver_info == "Not detected":
            info.vulkan_driver_info = s.split("=", 1)[1].strip()

    # GPU firmware versions & pp_features
    if gpu is not None:
        fw_dir = gpu.device_path / "fw_version"
        if fw_dir.is_dir():
            for fw_file in sorted(fw_dir.iterdir()):
                if fw_file.is_file():
                    val = _read_text(fw_file)
                    if val:
                        nice_name = fw_file.name.replace("_fw_version", "").upper()
                        info.firmware_versions[nice_name] = val

        pp_feat = _read_text(gpu.device_path / "pp_features") or ""
        for line in pp_feat.splitlines():
            m = re.match(r"^\d+\.\s+([A-Z0-9_]+)\s*\(\s*\d+\)\s*:\s*(enabled|disabled)", line.strip())
            if m:
                fname, fstate = m.group(1), m.group(2)
                if fstate == "enabled":
                    info.pp_features_enabled.append(fname)
                else:
                    info.pp_features_disabled.append(fname)

    return info
