"""Community-researched safe daily preset profiles for AMD Radeon GPUs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List

from .privileged_client import TuningSettings
from .sysfs_backend import AmdGpuDevice, GpuTelemetry, OverDriveState


@dataclass
class SafePreset:
    key: str
    title: str
    badge: str
    tagline: str
    description: str
    voltage_mv: int
    power_pct: int
    power_watts: float
    core_offset_mhz: int
    expected_impact: str
    settings: TuningSettings


def _clamp_int(val: int, lo: int, hi: int) -> int:
    return max(lo, min(hi, val))


def _clamp_float(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def build_safe_presets(
    gpu: AmdGpuDevice,
    od: OverDriveState,
    telem: GpuTelemetry,
) -> List[SafePreset]:
    """Generate hardware-clamped universal safe presets tailored to the connected AMD GPU."""
    def_w = telem.power_cap_default_w or telem.power_cap_w or 300.0
    min_w = telem.power_cap_min_w or round(def_w * 0.70)
    max_w = telem.power_cap_max_w or round(def_w * 1.15)

    uv_lo = od.vddgfx_offset_range.min_val if od.vddgfx_offset_range else -70
    uv_hi = od.vddgfx_offset_range.max_val if od.vddgfx_offset_range else 0

    sclk_lo = od.sclk_offset_range.min_val if od.sclk_offset_range else -500
    sclk_hi = od.sclk_offset_range.max_val if od.sclk_offset_range else 1000
    use_offset = od.sclk_offset_range is not None

    def make_preset(
        key: str,
        title: str,
        badge: str,
        tagline: str,
        description: str,
        uv_mv: int,
        pwr_pct: int,
        core_mhz: int,
        impact: str,
    ) -> SafePreset:
        clamped_uv = _clamp_int(uv_mv, uv_lo, uv_hi) if od.vddgfx_offset_range else 0
        target_w = round(_clamp_float(def_w * (1.0 + pwr_pct / 100.0), min_w, max_w))
        actual_pct = round(((target_w - def_w) / def_w) * 100) if def_w else 0
        clamped_core = _clamp_int(core_mhz, sclk_lo, sclk_hi) if use_offset else 0

        settings = TuningSettings(
            card=gpu.card_name,
            sclk_offset_mhz=clamped_core if use_offset else None,
            vddgfx_offset_mv=clamped_uv if od.vddgfx_offset_range else None,
            power_cap_w=float(target_w),
            power_profile_index=0,
        )
        return SafePreset(
            key=key,
            title=title,
            badge=badge,
            tagline=tagline,
            description=description,
            voltage_mv=clamped_uv,
            power_pct=actual_pct,
            power_watts=float(target_w),
            core_offset_mhz=clamped_core,
            expected_impact=impact,
            settings=settings,
        )

    return [
        make_preset(
            key="efficiency",
            title="Efficiency",
            badge="RECOMMENDED DAILY",
            tagline="Stock performance with lower heat, wattage, and fan noise.",
            description=(
                "Combines a mild, universally stable undervolt with a -10% power limit "
                "and a gentle -50 MHz boost ceiling to eliminate voltage overshoot while "
                "keeping full gaming performance."
            ),
            uv_mv=-45,
            pwr_pct=-10,
            core_mhz=-50,
            impact="~99–101% stock perf · ~30 W cooler · Quieter fans",
        ),
        make_preset(
            key="oc",
            title="Safe Overclock",
            badge="PERFORMANCE",
            tagline="Extra sustained boost clocks with conservative daily stability.",
            description=(
                "Pairs a safe -40 mV undervolt with +10% power headroom and a +100 MHz "
                "core clock offset so your GPU sustains higher boost clocks without "
                "pushing into unstable silicon-lottery territory."
            ),
            uv_mv=-40,
            pwr_pct=+10,
            core_mhz=+100,
            impact="+4–8% higher boost · Safe daily voltage · Higher cooling load",
        ),
        make_preset(
            key="low_power",
            title="Low Power",
            badge="ECO & QUIET",
            tagline="Maximum power & heat reduction with whisper-quiet operation.",
            description=(
                "Drops power limit by 20% alongside a -50 mV undervolt and -150 MHz "
                "core offset to lock the GPU into its peak efficiency curve — ideal for "
                "cool rooms, quiet gaming, and long sessions."
            ),
            uv_mv=-50,
            pwr_pct=-20,
            core_mhz=-150,
            impact="~60 W+ power saved · Much lower temps · ~94–97% stock perf",
        ),
        make_preset(
            key="stock",
            title="Stock Defaults",
            badge="BASELINE",
            tagline="Factory AMD clocks, voltage curve, and default board power.",
            description=(
                "Restores 0 mV voltage offset, 0 MHz core offset, and factory default "
                "TDP power limit for clean baseline comparisons."
            ),
            uv_mv=0,
            pwr_pct=0,
            core_mhz=0,
            impact="100% factory behavior",
        ),
    ]
