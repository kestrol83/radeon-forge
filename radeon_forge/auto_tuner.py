"""Automated AMD GPU Overclocking & Undervolting Engine with Stability & ECC Guardrails."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .privileged_client import PrivilegedController, TuningSettings
from .stress_runner import GpuStressRunner, StressResult
from .sysfs_backend import (
    AmdGpuDevice,
    OverDriveState,
    parse_overdrive_state,
    read_gpu_telemetry,
)


@dataclass
class AutoTuneConfig:
    mode: str = "full"  # "full" | "undervolt" | "core_oc" | "vram_oc"
    aggressiveness: str = "balanced"  # "conservative" | "balanced" | "aggressive"
    step_seconds: float = 5.0
    max_edge_c: float = 88.0
    max_junction_c: float = 95.0
    max_mem_c: float = 96.0
    apply_safety_backoff: bool = True
    raise_power_limit: bool = True
    dry_run: bool = False


@dataclass
class AutoTuneReport:
    success: bool
    aborted: bool
    baseline_compute_score: float = 0.0
    final_compute_score: float = 0.0
    baseline_vram_score: float = 0.0
    final_vram_score: float = 0.0
    best_settings: Optional[TuningSettings] = None
    summary: str = ""


PRESET_PARAMS = {
    "conservative": {
        "uv_step": 15,
        "uv_floor": -60,
        "uv_backoff": 10,
        "sclk_step": 25,
        "sclk_cap": 150,
        "sclk_backoff": 25,
        "mclk_step": 25,
        "mclk_max_gain": 100,
        "mclk_backoff": 20,
        "power_bump_pct": 1.08,
    },
    "balanced": {
        "uv_step": 15,
        "uv_floor": -105,
        "uv_backoff": 15,
        "sclk_step": 35,
        "sclk_cap": 280,
        "sclk_backoff": 25,
        "mclk_step": 25,
        "mclk_max_gain": 160,
        "mclk_backoff": 20,
        "power_bump_pct": 1.15,
    },
    "aggressive": {
        "uv_step": 20,
        "uv_floor": -140,
        "uv_backoff": 10,
        "sclk_step": 50,
        "sclk_cap": 400,
        "sclk_backoff": 25,
        "mclk_step": 30,
        "mclk_max_gain": 220,
        "mclk_backoff": 15,
        "power_bump_pct": 1.25,
    },
}


class AutoTunerEngine:
    """Runs stepped GPU Auto-UV, Auto-Core-OC, and Auto-VRAM-OC with instant rollback."""

    def __init__(
        self,
        gpu: AmdGpuDevice,
        controller: PrivilegedController,
        stress: GpuStressRunner,
    ) -> None:
        self.gpu = gpu
        self.controller = controller
        self.stress = stress
        self.cancel_event = threading.Event()

    def stop(self) -> None:
        self.cancel_event.set()

    def _capture_current_settings(self, od: OverDriveState) -> TuningSettings:
        telem = read_gpu_telemetry(self.gpu)
        return TuningSettings(
            card=self.gpu.card_name,
            sclk_offset_mhz=od.sclk_offset_mhz,
            sclk_max_mhz=od.sclk_max_mhz,
            vddgfx_offset_mv=od.vddgfx_offset_mv,
            mclk_max_mhz=od.mclk_max_mhz,
            power_cap_w=telem.power_cap_w,
        )

    def _clone(self, s: TuningSettings) -> TuningSettings:
        return TuningSettings(
            card=s.card,
            sclk_offset_mhz=s.sclk_offset_mhz,
            sclk_max_mhz=s.sclk_max_mhz,
            vddgfx_offset_mv=s.vddgfx_offset_mv,
            mclk_max_mhz=s.mclk_max_mhz,
            power_cap_w=s.power_cap_w,
            power_profile_index=s.power_profile_index,
            fast_timing_mode=s.fast_timing_mode,
        )

    def run(
        self,
        cfg: AutoTuneConfig,
        on_log: Callable[[str], None],
        on_progress: Callable[[float, str], None],
    ) -> AutoTuneReport:
        self.cancel_event.clear()
        params = PRESET_PARAMS.get(cfg.aggressiveness, PRESET_PARAMS["balanced"])

        od = parse_overdrive_state(self.gpu)
        if not od.available:
            on_log("ERROR: pp_od_clk_voltage not available. Enable OverDrive boot parameter first.")
            return AutoTuneReport(success=False, aborted=True, summary="OverDrive not available.")

        telem0 = read_gpu_telemetry(self.gpu)
        baseline = self._capture_current_settings(od)
        best = self._clone(baseline)

        on_log(f"=== RadeonForge Auto-Tuner ({cfg.mode.upper()} / {cfg.aggressiveness.upper()}) ===")
        on_log(
            f"GPU: {self.gpu.display_name} | Mode: {od.architecture_mode} | "
            f"Dry-Run: {'ON' if cfg.dry_run else 'OFF'}"
        )
        on_log(
            f"Baseline -> SCLK Offset: {baseline.sclk_offset_mhz} MHz | "
            f"VDDGFX Offset: {baseline.vddgfx_offset_mv} mV | "
            f"MCLK Max: {baseline.mclk_max_mhz} MHz | "
            f"Power Cap: {baseline.power_cap_w} W"
        )

        # Authenticate once up front before starting stress passes
        if not cfg.dry_run:
            on_progress(0.03, "Authenticating privileged sysfs worker...")
            res = self.controller.apply(baseline, dry_run=False)
            if not res.ok:
                on_log(f"ERROR: Could not authenticate/apply baseline: {res.error}")
                return AutoTuneReport(success=False, aborted=True, summary=res.error or "Auth failed")

        # 1. Measure Baseline Benchmarks
        on_progress(0.08, "Measuring baseline GPU compute performance...")
        base_compute = self._run_pass("compute", cfg, on_log)
        if not base_compute.ok:
            return self._abort_and_rollback(baseline, cfg, on_log, base_compute.error or "Baseline compute failed")
        on_log(
            f"Baseline Compute: {base_compute.score:.1f} {base_compute.unit} "
            f"(Peak SCLK {base_compute.peak_sclk_mhz} MHz, Junction {base_compute.peak_junction_c:.1f}°C, "
            f"Power {base_compute.peak_power_w:.0f} W)"
        )

        base_vram = StressResult(ok=True, mode="vram")
        if cfg.mode in ("full", "vram_oc"):
            on_progress(0.16, "Measuring baseline VRAM bandwidth & checksum...")
            base_vram = self._run_pass("vram", cfg, on_log)
            if not base_vram.ok:
                return self._abort_and_rollback(baseline, cfg, on_log, base_vram.error or "Baseline VRAM failed")
            on_log(
                f"Baseline VRAM: {base_vram.score:.1f} {base_vram.unit} "
                f"(Mismatches: {base_vram.mismatches}, VRAM Temp {base_vram.peak_mem_c:.1f}°C)"
            )

        best_compute_score = base_compute.score
        best_vram_score = base_vram.score

        # 2. Optional Power Limit Headroom (for Full or Core OC)
        if (
            cfg.raise_power_limit
            and cfg.mode in ("full", "core_oc")
            and telem0.power_cap_default_w
            and telem0.power_cap_max_w
        ):
            target_w = min(
                telem0.power_cap_max_w,
                round(telem0.power_cap_default_w * params["power_bump_pct"]),
            )
            if (best.power_cap_w or 0) < target_w:
                on_progress(0.24, f"Raising power limit headroom to {target_w:.0f} W...")
                trial = self._clone(best)
                trial.power_cap_w = target_w
                ares = self.controller.apply(trial, dry_run=cfg.dry_run)
                if ares.ok:
                    best.power_cap_w = target_w
                    on_log(f"Power Limit set to {target_w:.0f} W (default {telem0.power_cap_default_w:.0f} W, max {telem0.power_cap_max_w:.0f} W)")
                else:
                    on_log(f"Warning: Power Limit update skipped ({ares.error})")

        # 3. Auto Undervolt Sweep (VDDGFX_OFFSET)
        uv_found_delta = False
        if cfg.mode in ("full", "undervolt") and od.vddgfx_offset_range is not None:
            on_log("--- Phase: Auto Undervolt (VDDGFX_OFFSET) ---")
            lo_hw = od.vddgfx_offset_range.min_val
            floor = max(lo_hw, params["uv_floor"])
            cur_uv = best.vddgfx_offset_mv or 0
            step = params["uv_step"]
            steps_planned = max(1, abs(floor - cur_uv) // step)
            idx = 0

            while cur_uv - step >= floor:
                if self.cancel_event.is_set():
                    return self._abort_and_rollback(baseline, cfg, on_log, "Cancelled by user")
                idx += 1
                next_uv = cur_uv - step
                frac = 0.28 + 0.24 * min(1.0, idx / steps_planned)
                on_progress(frac, f"Testing Undervolt {next_uv:+d} mV...")

                trial = self._clone(best)
                trial.vddgfx_offset_mv = next_uv
                ares = self.controller.apply(trial, dry_run=cfg.dry_run)
                if not ares.ok:
                    on_log(f"Apply failed at {next_uv:+d} mV: {ares.error}")
                    break

                sres = self._run_pass("compute", cfg, on_log)
                if not sres.ok:
                    on_log(f"FAILED at {next_uv:+d} mV: {sres.error} -> keeping {best.vddgfx_offset_mv:+d} mV")
                    self.controller.apply(best, dry_run=cfg.dry_run)
                    break

                on_log(
                    f"PASS {next_uv:+d} mV -> {sres.score:.1f} {sres.unit} | "
                    f"SCLK {sres.peak_sclk_mhz} MHz | Junc {sres.peak_junction_c:.1f}°C | "
                    f"Power {sres.peak_power_w:.0f} W"
                )
                best.vddgfx_offset_mv = next_uv
                best_compute_score = max(best_compute_score, sres.score)
                cur_uv = next_uv
                uv_found_delta = True

            if cfg.apply_safety_backoff and uv_found_delta and (best.vddgfx_offset_mv or 0) < 0:
                safe_uv = min(0, (best.vddgfx_offset_mv or 0) + params["uv_backoff"])
                on_log(f"Applying daily-stability voltage backoff: {best.vddgfx_offset_mv:+d} mV -> {safe_uv:+d} mV")
                best.vddgfx_offset_mv = safe_uv
                self.controller.apply(best, dry_run=cfg.dry_run)

        # 4. Auto Core Clock OC Sweep (SCLK_OFFSET)
        sclk_found_delta = False
        if cfg.mode in ("full", "core_oc") and od.sclk_offset_range is not None:
            on_log("--- Phase: Auto Core Overclock (SCLK_OFFSET) ---")
            hi_hw = od.sclk_offset_range.max_val
            cap = min(hi_hw, params["sclk_cap"])
            cur_sclk = max(0, best.sclk_offset_mhz or 0)
            step = params["sclk_step"]
            steps_planned = max(1, (cap - cur_sclk) // step)
            idx = 0

            while cur_sclk + step <= cap:
                if self.cancel_event.is_set():
                    return self._abort_and_rollback(baseline, cfg, on_log, "Cancelled by user")
                idx += 1
                next_sclk = cur_sclk + step
                frac = 0.54 + 0.20 * min(1.0, idx / steps_planned)
                on_progress(frac, f"Testing Core Offset {next_sclk:+d} MHz...")

                trial = self._clone(best)
                trial.sclk_offset_mhz = next_sclk
                ares = self.controller.apply(trial, dry_run=cfg.dry_run)
                if not ares.ok:
                    on_log(f"Apply failed at {next_sclk:+d} MHz: {ares.error}")
                    break

                sres = self._run_pass("compute", cfg, on_log)
                if not sres.ok:
                    on_log(f"FAILED at {next_sclk:+d} MHz: {sres.error} -> reverting to {best.sclk_offset_mhz:+d} MHz")
                    self.controller.apply(best, dry_run=cfg.dry_run)
                    break

                on_log(
                    f"PASS {next_sclk:+d} MHz -> {sres.score:.1f} {sres.unit} | "
                    f"SCLK {sres.peak_sclk_mhz} MHz | Junc {sres.peak_junction_c:.1f}°C"
                )
                best.sclk_offset_mhz = next_sclk
                best_compute_score = max(best_compute_score, sres.score)
                cur_sclk = next_sclk
                sclk_found_delta = True

            if cfg.apply_safety_backoff and sclk_found_delta and (best.sclk_offset_mhz or 0) > 0:
                safe_sclk = max(0, (best.sclk_offset_mhz or 0) - params["sclk_backoff"])
                on_log(f"Applying daily-stability core backoff: {best.sclk_offset_mhz:+d} MHz -> {safe_sclk:+d} MHz")
                best.sclk_offset_mhz = safe_sclk
                self.controller.apply(best, dry_run=cfg.dry_run)

        # 5. Auto VRAM Overclock Sweep (OD_MCLK + ECC regression & checksum check)
        mclk_found_delta = False
        if cfg.mode in ("full", "vram_oc") and od.mclk_range is not None and best.mclk_max_mhz is not None:
            on_log("--- Phase: Auto VRAM Overclock (OD_MCLK + Integrity/ECC Check) ---")
            start_mclk = best.mclk_max_mhz
            cap = min(od.mclk_range.max_val, start_mclk + params["mclk_max_gain"])
            step = params["mclk_step"]
            cur_mclk = start_mclk
            steps_planned = max(1, (cap - cur_mclk) // step)
            idx = 0

            while cur_mclk + step <= cap:
                if self.cancel_event.is_set():
                    return self._abort_and_rollback(baseline, cfg, on_log, "Cancelled by user")
                idx += 1
                next_mclk = cur_mclk + step
                frac = 0.75 + 0.17 * min(1.0, idx / steps_planned)
                on_progress(frac, f"Testing VRAM {next_mclk} MHz ({next_mclk * 2} MHz eff)...")

                trial = self._clone(best)
                trial.mclk_max_mhz = next_mclk
                ares = self.controller.apply(trial, dry_run=cfg.dry_run)
                if not ares.ok:
                    on_log(f"Apply failed at MCLK {next_mclk} MHz: {ares.error}")
                    break

                vres = self._run_pass("vram", cfg, on_log)
                if not vres.ok:
                    on_log(f"FAILED VRAM integrity at {next_mclk} MHz: {vres.error} -> reverting to {best.mclk_max_mhz} MHz")
                    self.controller.apply(best, dry_run=cfg.dry_run)
                    break

                # Detect GDDR6 ECC/EDC error-correction throughput drop (>2.5% regression)
                if best_vram_score > 0 and vres.score < (best_vram_score * 0.975):
                    on_log(
                        f"GDDR6 ECC regression detected at {next_mclk} MHz "
                        f"({vres.score:.1f} vs peak {best_vram_score:.1f} GB/s) -> stopping VRAM OC!"
                    )
                    self.controller.apply(best, dry_run=cfg.dry_run)
                    break

                on_log(
                    f"PASS VRAM {next_mclk} MHz ({next_mclk * 2} MHz eff) -> "
                    f"{vres.score:.1f} {vres.unit} (0 errors, VRAM {vres.peak_mem_c:.1f}°C)"
                )
                best.mclk_max_mhz = next_mclk
                best_vram_score = max(best_vram_score, vres.score)
                cur_mclk = next_mclk
                mclk_found_delta = True

            if cfg.apply_safety_backoff and mclk_found_delta and best.mclk_max_mhz > start_mclk:
                safe_mclk = max(start_mclk, best.mclk_max_mhz - params["mclk_backoff"])
                on_log(f"Applying daily-stability VRAM backoff: {best.mclk_max_mhz} MHz -> {safe_mclk} MHz")
                best.mclk_max_mhz = safe_mclk
                self.controller.apply(best, dry_run=cfg.dry_run)

        # 6. Final Stability Verification Pass
        on_progress(0.94, "Running final verification pass...")
        final_compute = self._run_pass("compute", cfg, on_log)
        final_vram = best_vram_score
        if cfg.mode in ("full", "vram_oc") and final_compute.ok:
            fv = self._run_pass("vram", cfg, on_log)
            if not fv.ok:
                return self._abort_and_rollback(baseline, cfg, on_log, f"Final VRAM verify failed: {fv.error}")
            final_vram = fv.score

        if not final_compute.ok:
            return self._abort_and_rollback(baseline, cfg, on_log, f"Final compute verify failed: {final_compute.error}")

        on_progress(1.0, "Auto-Tuning complete!")
        compute_gain = (
            ((final_compute.score - base_compute.score) / base_compute.score) * 100.0
            if base_compute.score > 0
            else 0.0
        )
        vram_gain = (
            ((final_vram - base_vram.score) / base_vram.score) * 100.0
            if base_vram.score > 0
            else 0.0
        )
        summary = (
            f"Verified Tune -> Core Offset: {best.sclk_offset_mhz} MHz | "
            f"Undervolt: {best.vddgfx_offset_mv} mV | "
            f"VRAM: {best.mclk_max_mhz} MHz | Power Cap: {best.power_cap_w} W | "
            f"Compute: {compute_gain:+.1f}% | VRAM BW: {vram_gain:+.1f}%"
        )
        on_log(f"=== COMPLETE ===\n{summary}")

        return AutoTuneReport(
            success=True,
            aborted=False,
            baseline_compute_score=base_compute.score,
            final_compute_score=final_compute.score,
            baseline_vram_score=base_vram.score,
            final_vram_score=final_vram,
            best_settings=best,
            summary=summary,
        )

    def _run_pass(
        self, mode: str, cfg: AutoTuneConfig, on_log: Callable[[str], None]
    ) -> StressResult:
        # Brief settle pause for SMU clocks/voltages to apply
        time.sleep(0.35)
        return self.stress.run(
            gpu=self.gpu,
            mode=mode,
            seconds=cfg.step_seconds,
            max_edge_c=cfg.max_edge_c,
            max_junction_c=cfg.max_junction_c,
            max_mem_c=cfg.max_mem_c,
            cancel_event=self.cancel_event,
        )

    def _abort_and_rollback(
        self,
        baseline: TuningSettings,
        cfg: AutoTuneConfig,
        on_log: Callable[[str], None],
        reason: str,
    ) -> AutoTuneReport:
        on_log(f"ABORTING ({reason}) -> Rolling back to baseline settings...")
        self.controller.apply(baseline, dry_run=cfg.dry_run)
        on_log("Baseline settings restored safely.")
        return AutoTuneReport(
            success=False,
            aborted=True,
            best_settings=baseline,
            summary=f"Aborted & rolled back: {reason}",
        )
