"""Client wrapper managing a persistent pkexec root worker session (single password prompt)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class TuningSettings:
    card: str
    sclk_offset_mhz: Optional[int] = None
    sclk_max_mhz: Optional[int] = None
    vddgfx_offset_mv: Optional[int] = None
    mclk_max_mhz: Optional[int] = None
    power_cap_w: Optional[float] = None
    power_profile_index: Optional[int] = None
    fast_timing_mode: Optional[str] = None  # "normal" | "fast"


@dataclass
class FanControlSettings:
    card: str
    points: List[Dict[str, int]]  # [{"temp_c": 35, "speed_pct": 25}, ...]
    zero_rpm_enable: Optional[bool] = None
    zero_rpm_stop_temp: Optional[int] = None
    minimum_pwm: Optional[int] = None
    acoustic_limit_rpm: Optional[int] = None


@dataclass
class ApplyResult:
    ok: bool
    applied: List[str]
    warnings: List[str]
    error: Optional[str] = None


class PrivilegedController:
    """Keeps a single authenticated root_worker process alive across applies & Auto-OC steps."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen[str]] = None
        self._lock = threading.Lock()
        self._worker_path = Path(__file__).resolve().parent / "root_worker.py"
        self._installed_worker = Path("/usr/lib/radeon-forge/radeon-forge-worker")

    def is_connected(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _ensure_started(self) -> None:
        if self.is_connected():
            return
        if os.geteuid() == 0:
            cmd = [sys.executable, "-u", str(self._worker_path)]
        elif self._installed_worker.is_file() and os.access(self._installed_worker, os.X_OK):
            cmd = ["pkexec", str(self._installed_worker)]
        else:
            cmd = ["pkexec", sys.executable, "-u", str(self._worker_path)]

        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        # Verify auth succeeded via ping
        resp = self._send_raw({"action": "ping"})
        if not resp.get("ok"):
            self.close()
            raise RuntimeError(resp.get("error") or "Root authentication was cancelled or failed.")

    def _send_raw(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            return {"ok": False, "error": "Root worker process not started."}
        try:
            self._proc.stdin.write(json.dumps(payload) + "\n")
            self._proc.stdin.flush()
            line = self._proc.stdout.readline()
            if not line:
                stderr_txt = ""
                if self._proc.stderr:
                    try:
                        stderr_txt = self._proc.stderr.read().strip()
                    except Exception:
                        pass
                return {
                    "ok": False,
                    "error": stderr_txt or "Authentication dismissed or worker exited.",
                }
            return json.loads(line)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def apply(self, settings: TuningSettings, dry_run: bool = False) -> ApplyResult:
        if dry_run:
            parts = []
            if settings.power_cap_w is not None:
                parts.append(f"power_cap={settings.power_cap_w:.0f}W")
            if settings.sclk_offset_mhz is not None:
                parts.append(f"sclk_offset={settings.sclk_offset_mhz:+d}MHz")
            if settings.vddgfx_offset_mv is not None:
                parts.append(f"vddgfx_offset={settings.vddgfx_offset_mv:+d}mV")
            if settings.mclk_max_mhz is not None:
                parts.append(f"mclk_max={settings.mclk_max_mhz}MHz")
            return ApplyResult(ok=True, applied=[f"[DRY-RUN] {', '.join(parts)}"], warnings=[])

        with self._lock:
            try:
                self._ensure_started()
                payload = {"action": "apply", **asdict(settings)}
                resp = self._send_raw(payload)
                if not resp.get("ok"):
                    if self._proc and self._proc.poll() is not None:
                        self._proc = None
                    return ApplyResult(
                        ok=False,
                        applied=[],
                        warnings=[],
                        error=resp.get("error", "Unknown apply error"),
                    )
                return ApplyResult(
                    ok=True,
                    applied=list(resp.get("applied", [])),
                    warnings=list(resp.get("warnings", [])),
                )
            except Exception as exc:
                self.close()
                return ApplyResult(ok=False, applied=[], warnings=[], error=str(exc))

    def reset(self, card: str, dry_run: bool = False) -> ApplyResult:
        if dry_run:
            return ApplyResult(ok=True, applied=["[DRY-RUN] reset to stock"], warnings=[])

        with self._lock:
            try:
                self._ensure_started()
                resp = self._send_raw({"action": "reset", "card": card})
                if not resp.get("ok"):
                    return ApplyResult(
                        ok=False,
                        applied=[],
                        warnings=[],
                        error=resp.get("error", "Reset failed"),
                    )
                return ApplyResult(
                    ok=True,
                    applied=list(resp.get("applied", [])),
                    warnings=list(resp.get("warnings", [])),
                )
            except Exception as exc:
                self.close()
                return ApplyResult(ok=False, applied=[], warnings=[], error=str(exc))

    def apply_fan(self, fan: FanControlSettings, dry_run: bool = False) -> ApplyResult:
        if dry_run:
            pts = ", ".join(f"{p['temp_c']}°C:{p['speed_pct']}%" for p in fan.points)
            return ApplyResult(ok=True, applied=[f"[DRY-RUN] fan_curve=[{pts}]"], warnings=[])

        with self._lock:
            try:
                self._ensure_started()
                payload = {"action": "apply_fan", **asdict(fan)}
                resp = self._send_raw(payload)
                if not resp.get("ok"):
                    return ApplyResult(
                        ok=False,
                        applied=[],
                        warnings=[],
                        error=resp.get("error", "Fan curve apply failed"),
                    )
                return ApplyResult(
                    ok=True,
                    applied=list(resp.get("applied", [])),
                    warnings=list(resp.get("warnings", [])),
                )
            except Exception as exc:
                self.close()
                return ApplyResult(ok=False, applied=[], warnings=[], error=str(exc))

    def reset_fan(self, card: str, dry_run: bool = False) -> ApplyResult:
        if dry_run:
            return ApplyResult(ok=True, applied=["[DRY-RUN] fan reset to VBIOS Auto"], warnings=[])

        with self._lock:
            try:
                self._ensure_started()
                resp = self._send_raw({"action": "reset_fan", "card": card})
                if not resp.get("ok"):
                    return ApplyResult(
                        ok=False,
                        applied=[],
                        warnings=[],
                        error=resp.get("error", "Fan reset failed"),
                    )
                return ApplyResult(
                    ok=True,
                    applied=list(resp.get("applied", [])),
                    warnings=list(resp.get("warnings", [])),
                )
            except Exception as exc:
                self.close()
                return ApplyResult(ok=False, applied=[], warnings=[], error=str(exc))

    def install_boot_service(
        self,
        settings: TuningSettings,
        fan: Optional[FanControlSettings] = None,
        dry_run: bool = False,
    ) -> ApplyResult:
        if dry_run:
            return ApplyResult(ok=True, applied=["[DRY-RUN] boot service enabled"], warnings=[])

        with self._lock:
            try:
                self._ensure_started()
                payload: Dict[str, Any] = {
                    "action": "install_boot_service",
                    "tuning": asdict(settings),
                }
                if fan is not None:
                    payload["fan"] = asdict(fan)
                resp = self._send_raw(payload)
                if not resp.get("ok"):
                    return ApplyResult(
                        ok=False,
                        applied=[],
                        warnings=[],
                        error=resp.get("error", "Failed to enable boot service"),
                    )
                return ApplyResult(
                    ok=True,
                    applied=list(resp.get("applied", [])),
                    warnings=list(resp.get("warnings", [])),
                )
            except Exception as exc:
                self.close()
                return ApplyResult(ok=False, applied=[], warnings=[], error=str(exc))

    def remove_boot_service(self, dry_run: bool = False) -> ApplyResult:
        if dry_run:
            return ApplyResult(ok=True, applied=["[DRY-RUN] boot service disabled"], warnings=[])

        with self._lock:
            try:
                self._ensure_started()
                resp = self._send_raw({"action": "remove_boot_service"})
                if not resp.get("ok"):
                    return ApplyResult(
                        ok=False,
                        applied=[],
                        warnings=[],
                        error=resp.get("error", "Failed to disable boot service"),
                    )
                return ApplyResult(
                    ok=True,
                    applied=list(resp.get("applied", [])),
                    warnings=list(resp.get("warnings", [])),
                )
            except Exception as exc:
                self.close()
                return ApplyResult(ok=False, applied=[], warnings=[], error=str(exc))

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin:
                proc.stdin.write(json.dumps({"action": "quit"}) + "\n")
                proc.stdin.flush()
                proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
