"""Wrapper around RadeonForge's native headless EGL/GLES 3.1 GPU stress binary
with real-time thermal watchdog, kernel GPU reset detection, and OD state verification.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from .sysfs_backend import AmdGpuDevice, parse_overdrive_state, read_gpu_telemetry

GPU_CRASH_RE = re.compile(
    r"(GPU reset|ring\s+\S+\s+timeout|device wedged|amdgpu_job_timedout|"
    r"GPU recovery|ring\s+\S+\s+reset|Failed to reset|soft recovery)",
    re.IGNORECASE,
)


def check_kernel_gpu_crash(pci_slot: str, since_epoch: float) -> Optional[str]:
    """Query systemd kernel journal since `since_epoch` for any amdgpu crash/reset."""
    ts_str = f"@{int(since_epoch)}"
    try:
        out = subprocess.check_output(
            ["journalctl", "-k", "--since", ts_str, "--no-pager", "-q"],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
    except Exception:
        return None

    for line in reversed(out.splitlines()):
        if "amdgpu" not in line.lower():
            continue
        if pci_slot and pci_slot != "unknown" and pci_slot not in line:
            # Still match generic amdgpu reset lines if slot isn't printed
            if "gpu reset" not in line.lower() and "wedged" not in line.lower():
                continue
        if GPU_CRASH_RE.search(line):
            return line.strip()
    return None


@dataclass
class StressResult:
    ok: bool
    mode: str
    score: float = 0.0
    unit: str = ""
    valid: bool = False
    mismatches: int = 0
    elapsed_s: float = 0.0
    peak_edge_c: float = 0.0
    peak_junction_c: float = 0.0
    peak_mem_c: float = 0.0
    peak_sclk_mhz: int = 0
    avg_sclk_mhz: int = 0
    peak_mclk_mhz: int = 0
    peak_power_w: float = 0.0
    avg_power_w: float = 0.0
    thermal_aborted: bool = False
    driver_crash: bool = False
    cancelled: bool = False
    error: Optional[str] = None
    renderer: str = ""


class GpuStressRunner:
    """Runs headless compute or VRAM stress passes with thermal & amdgpu crash watchdogs."""

    def __init__(self) -> None:
        self.project_root = Path(__file__).resolve().parent.parent
        candidates = [
            self.project_root / "gpu_stress",
            self.project_root / "native" / "gpu_stress",
            Path("/usr/lib/radeon-forge/gpu_stress"),
        ]
        self.binary_path = next((p for p in candidates if p.is_file()), candidates[1])
        self.source_path = self.project_root / "native" / "gpu_stress.c"

    def ensure_built(self) -> tuple[bool, str]:
        if self.binary_path.is_file():
            return True, str(self.binary_path)
        if not self.source_path.is_file():
            return False, f"Missing source: {self.source_path}"
        try:
            subprocess.check_output(
                [
                    "gcc",
                    "-O2",
                    str(self.source_path),
                    "-o",
                    str(self.binary_path),
                    "-lEGL",
                    "-lGLESv2",
                    "-lm",
                ],
                stderr=subprocess.STDOUT,
                text=True,
                timeout=20,
            )
            return True, str(self.binary_path)
        except Exception as exc:
            return False, f"Failed to compile gpu_stress: {exc}"

    def run(
        self,
        gpu: AmdGpuDevice,
        mode: str = "compute",
        seconds: float = 5.0,
        max_edge_c: float = 88.0,
        max_junction_c: float = 95.0,
        max_mem_c: float = 96.0,
        expected_vddgfx_mv: Optional[int] = None,
        expected_sclk_offset_mhz: Optional[int] = None,
        check_od_integrity: bool = False,
        cancel_event: Optional[threading.Event] = None,
        on_sample: Optional[Callable[[dict], None]] = None,
    ) -> StressResult:
        built, msg = self.ensure_built()
        if not built:
            return StressResult(ok=False, mode=mode, error=msg)

        cmd = [str(self.binary_path), "--mode", mode, "--seconds", f"{seconds:.1f}"]
        if mode == "vram":
            cmd.extend(["--mb", "128"])

        res = StressResult(ok=False, mode=mode)
        # Capture wall-clock timestamp slightly before launch to catch immediate GPU hangs
        wall_start = time.time() - 0.5

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
        except Exception as exc:
            res.error = f"Failed to launch stress tool: {exc}"
            return res

        start = time.monotonic()
        hard_timeout = max(seconds + 12.0, 18.0)
        power_samples: List[float] = []
        sclk_samples: List[int] = []
        last_journal_check = 0.0

        while proc.poll() is None:
            if cancel_event and cancel_event.is_set():
                proc.terminate()
                res.cancelled = True
                res.error = "Cancelled by user"
                break

            now_m = time.monotonic()
            if (now_m - start) > hard_timeout:
                proc.kill()
                res.driver_crash = True
                res.error = "GPU stress timed out (likely amdgpu hang/reset)"
                break

            # Live kernel journal crash monitor every 0.75s
            if (now_m - last_journal_check) >= 0.75:
                last_journal_check = now_m
                crash_line = check_kernel_gpu_crash(gpu.pci_slot, wall_start)
                if crash_line:
                    proc.terminate()
                    res.driver_crash = True
                    res.error = f"AMD GPU driver crash/reset detected: {crash_line}"
                    break

            telem = read_gpu_telemetry(gpu)
            if telem.temp_edge_c is not None:
                res.peak_edge_c = max(res.peak_edge_c, telem.temp_edge_c)
            if telem.temp_junction_c is not None:
                res.peak_junction_c = max(res.peak_junction_c, telem.temp_junction_c)
            if telem.temp_mem_c is not None:
                res.peak_mem_c = max(res.peak_mem_c, telem.temp_mem_c)
            if telem.sclk_mhz is not None:
                res.peak_sclk_mhz = max(res.peak_sclk_mhz, telem.sclk_mhz)
                sclk_samples.append(telem.sclk_mhz)
            if telem.mclk_mhz is not None:
                res.peak_mclk_mhz = max(res.peak_mclk_mhz, telem.mclk_mhz)
            if telem.power_draw_w is not None:
                res.peak_power_w = max(res.peak_power_w, telem.power_draw_w)
                power_samples.append(telem.power_draw_w)

            if on_sample:
                on_sample(
                    {
                        "edge_c": telem.temp_edge_c,
                        "junction_c": telem.temp_junction_c,
                        "mem_c": telem.temp_mem_c,
                        "sclk_mhz": telem.sclk_mhz,
                        "mclk_mhz": telem.mclk_mhz,
                        "power_w": telem.power_draw_w,
                    }
                )

            if (
                (telem.temp_edge_c is not None and telem.temp_edge_c >= max_edge_c)
                or (telem.temp_junction_c is not None and telem.temp_junction_c >= max_junction_c)
                or (telem.temp_mem_c is not None and telem.temp_mem_c >= max_mem_c)
            ):
                proc.terminate()
                res.thermal_aborted = True
                res.error = (
                    f"Thermal ceiling reached (Edge {telem.temp_edge_c}°C, "
                    f"Junction {telem.temp_junction_c}°C, VRAM {telem.temp_mem_c}°C)"
                )
                break

            time.sleep(0.25)

        try:
            stdout_txt, stderr_txt = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            stdout_txt, stderr_txt = proc.communicate()

        if power_samples:
            # Skip first warmup sample if we have enough samples
            trimmed = power_samples[1:] if len(power_samples) > 3 else power_samples
            res.avg_power_w = round(sum(trimmed) / len(trimmed), 1)
        if sclk_samples:
            trimmed_s = sclk_samples[1:] if len(sclk_samples) > 3 else sclk_samples
            res.avg_sclk_mhz = round(sum(trimmed_s) / len(trimmed_s))

        if res.cancelled or res.thermal_aborted or res.driver_crash or res.error:
            return res

        # Post-run kernel journal check (catches resets right at exit)
        crash_line = check_kernel_gpu_crash(gpu.pci_slot, wall_start)
        if crash_line:
            res.driver_crash = True
            res.error = f"AMD GPU driver crash/reset detected: {crash_line}"
            return res

        # Post-run OverDrive readback check (amdgpu resets often wipe OD values back to 0)
        if check_od_integrity:
            od_after = parse_overdrive_state(gpu)
            if (
                expected_vddgfx_mv is not None
                and od_after.vddgfx_offset_mv is not None
                and od_after.vddgfx_offset_mv != expected_vddgfx_mv
            ):
                res.driver_crash = True
                res.error = (
                    f"OverDrive voltage offset unexpectedly reset by driver "
                    f"(expected {expected_vddgfx_mv:+d} mV, read {od_after.vddgfx_offset_mv:+d} mV)"
                )
                return res
            if (
                expected_sclk_offset_mhz is not None
                and od_after.sclk_offset_mhz is not None
                and od_after.sclk_offset_mhz != expected_sclk_offset_mhz
            ):
                res.driver_crash = True
                res.error = (
                    f"OverDrive core offset unexpectedly reset by driver "
                    f"(expected {expected_sclk_offset_mhz:+d} MHz, read {od_after.sclk_offset_mhz:+d} MHz)"
                )
                return res

        parsed = None
        for line in reversed(stdout_txt.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    parsed = json.loads(line)
                    break
                except json.JSONDecodeError:
                    pass

        if parsed is None:
            res.driver_crash = proc.returncode != 0
            res.error = f"Stress exited ({proc.returncode}): {stderr_txt.strip() or stdout_txt.strip()}"
            return res

        res.ok = bool(parsed.get("ok")) and proc.returncode == 0
        res.valid = bool(parsed.get("valid", False))
        res.driver_crash = bool(parsed.get("gpu_reset", False))
        res.score = float(parsed.get("score", 0.0))
        res.unit = str(parsed.get("unit", ""))
        res.mismatches = int(parsed.get("mismatches", 0))
        res.elapsed_s = float(parsed.get("elapsed_s", 0.0))
        res.renderer = str(parsed.get("renderer", ""))
        if not res.ok:
            res.error = str(
                parsed.get("error") or f"Validation failed (rc={proc.returncode}, mismatches={res.mismatches})"
            )
        return res
