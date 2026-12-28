"""Main GTK4 + Libadwaita window for RadeonForge (AMD Black & Red theme)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Dict, List, Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk

from .. import __app_name__, __version__
from ..auto_tuner import AutoTuneConfig, AutoTuneReport, AutoTunerEngine
from ..driver_info import DriverInfo, collect_driver_info
from ..privileged_client import FanControlSettings, PrivilegedController, TuningSettings
from ..profiles import (
    delete_profile,
    generate_systemd_service,
    load_profiles,
    save_profile,
)
from ..sensors_backend import SystemThermalSnapshot, TempReading, read_system_thermals
from ..stress_runner import GpuStressRunner
from ..sysfs_backend import (
    AmdGpuDevice,
    FanControlState,
    GpuTelemetry,
    OverDriveState,
    PowerProfileInfo,
    check_conflicting_daemons,
    discover_amd_gpus,
    parse_fan_control_state,
    parse_overdrive_state,
    read_gpu_telemetry,
    read_power_profiles,
)
from .charts import FanCurveCanvas, LiveThermalChart


def _load_css() -> None:
    css_path = Path(__file__).resolve().parent / "theme.css"
    provider = Gtk.CssProvider()
    provider.load_from_path(str(css_path))
    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )


def _temp_css_class(temp_c: float) -> str:
    if temp_c >= 82.0:
        return "temp-hot"
    if temp_c >= 65.0:
        return "temp-warm"
    return "temp-cool"


class RadeonForgeWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app)
        _load_css()

        self.set_title(f"{__app_name__} — AMD GPU Auto-OC Suite")
        self.set_default_size(1160, 760)
        self.set_size_request(940, 620)

        self.gpus: List[AmdGpuDevice] = discover_amd_gpus()
        self.gpu: Optional[AmdGpuDevice] = self.gpus[0] if self.gpus else None
        self.od_state: OverDriveState = (
            parse_overdrive_state(self.gpu) if self.gpu else OverDriveState()
        )
        self.power_profiles: PowerProfileInfo = (
            read_power_profiles(self.gpu) if self.gpu else PowerProfileInfo()
        )
        self.fan_state: FanControlState = (
            parse_fan_control_state(self.gpu) if self.gpu else FanControlState()
        )
        self.controller = PrivilegedController()
        self.stress_runner = GpuStressRunner()
        self.active_tuner: Optional[AutoTunerEngine] = None
        self.tuning_thread: Optional[threading.Thread] = None
        self._last_tune_report: Optional[AutoTuneReport] = None

        self.nav_buttons: Dict[str, Gtk.Button] = {}
        self._syncing_sliders = False
        self._syncing_fan = False

        self._build_ui()
        self._sync_tuning_controls_from_hardware()
        self._sync_fan_controls_from_hardware()
        self._refresh_driver_info_async()
        self._poll_telemetry()

        # Poll telemetry every 1 second
        self._timer_id = GLib.timeout_add(1000, self._poll_telemetry)
        self.connect("close-request", self._on_close_request)

    def _on_close_request(self, *_args) -> bool:
        if self.active_tuner:
            self.active_tuner.stop()
        self.controller.close()
        return False

    # ------------------------------------------------------------------ Layout
    def _build_ui(self) -> None:
        root_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.set_content(root_box)

        # Headerbar
        header = Adw.HeaderBar()
        title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        logo = Gtk.Label()
        logo.set_markup(
            '<span weight="900" foreground="#ED1C24">RADEON</span>'
            '<span weight="800" foreground="#FFFFFF">FORGE</span>'
        )
        ver = Gtk.Label(label=f"v{__version__} · CachyOS")
        ver.add_css_class("brand-subtitle")
        title_box.append(logo)
        title_box.append(ver)
        header.set_title_widget(title_box)

        # Header OverDrive badge
        self.hdr_od_badge = Gtk.Label()
        if self.gpu and self.gpu.overdrive_enabled:
            self.hdr_od_badge.set_text("OVERDRIVE UNLOCKED")
            self.hdr_od_badge.add_css_class("badge-ok")
        else:
            self.hdr_od_badge.set_text("OVERDRIVE LOCKED")
            self.hdr_od_badge.add_css_class("badge-warn")
        header.pack_end(self.hdr_od_badge)

        # Toast overlay
        self.toast_overlay = Adw.ToastOverlay()
        root_box.append(header)
        root_box.append(self.toast_overlay)

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        body.set_vexpand(True)
        self.toast_overlay.set_child(body)

        # Left AMD Black & Red Sidebar
        sidebar = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        sidebar.add_css_class("rf-sidebar")
        sidebar.set_size_request(215, -1)

        sec = Gtk.Label(label="PERFORMANCE SUITE", xalign=0)
        sec.add_css_class("section-title")
        sec.set_margin_start(8)
        sec.set_margin_bottom(6)
        sidebar.append(sec)

        nav_items = [
            ("dashboard", "Dashboard & Temps"),
            ("tuning", "Manual Tuning"),
            ("fan", "Fan Curve"),
            ("auto", "Auto Overclock"),
            ("drivers", "Linux Drivers & Info"),
        ]
        for key, label in nav_items:
            btn = Gtk.Button(label=label)
            btn.add_css_class("nav-btn")
            child_lbl = btn.get_child()
            if isinstance(child_lbl, Gtk.Label):
                child_lbl.set_xalign(0.0)
            btn.connect("clicked", self._on_nav_clicked, key)
            sidebar.append(btn)
            self.nav_buttons[key] = btn

        spacer = Gtk.Box()
        spacer.set_vexpand(True)
        sidebar.append(spacer)

        # Sidebar mini live status card
        mini = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        mini.add_css_class("rf-subcard")
        gpu_lbl = Gtk.Label(
            label=self.gpu.display_name if self.gpu else "No AMD GPU Found",
            xalign=0,
            wrap=True,
        )
        gpu_lbl.add_css_class("card-title")
        self.sidebar_stat_lbl = Gtk.Label(label="Reading sensors...", xalign=0)
        self.sidebar_stat_lbl.add_css_class("muted-label")
        mini.append(gpu_lbl)
        mini.append(self.sidebar_stat_lbl)
        sidebar.append(mini)

        body.append(sidebar)

        # Main Stack
        self.stack = Gtk.Stack()
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(140)
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        body.append(self.stack)

        self.stack.add_named(self._build_dashboard_page(), "dashboard")
        self.stack.add_named(self._build_tuning_page(), "tuning")
        self.stack.add_named(self._build_fan_page(), "fan")
        self.stack.add_named(self._build_auto_page(), "auto")
        self.stack.add_named(self._build_drivers_page(), "drivers")

        self._select_page("dashboard")

    def _on_nav_clicked(self, _btn: Gtk.Button, key: str) -> None:
        self._select_page(key)

    def _select_page(self, key: str) -> None:
        self.stack.set_visible_child_name(key)
        for k, btn in self.nav_buttons.items():
            if k == key:
                btn.add_css_class("active")
            else:
                btn.remove_css_class("active")

    def _show_toast(self, message: str, timeout: int = 3) -> None:
        toast = Adw.Toast.new(message)
        toast.set_timeout(timeout)
        self.toast_overlay.add_toast(toast)

    # ---------------------------------------------------------- Page 1: Dashboard
    def _build_dashboard_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)
        scroll.set_child(box)

        # Hero GPU Banner
        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hero.add_css_class("rf-card-hero")

        top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        left_info = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        title = Gtk.Label(
            label=self.gpu.display_name if self.gpu else "No AMD Radeon GPU Detected",
            xalign=0,
        )
        title.set_markup(
            f'<span size="16000" weight="800" foreground="#FFFFFF">'
            f'{GLib.markup_escape_text(self.gpu.display_name if self.gpu else "No AMD GPU Detected")}'
            f"</span>"
        )
        sub_txt = (
            f"PCI {self.gpu.pci_slot} · {self.gpu.vram_total_gb:.0f} GB {self.gpu.vram_vendor} VRAM · "
            f"VBIOS {self.gpu.vbios_version} · ppfeaturemask {self.gpu.ppfeaturemask}"
            if self.gpu
            else "Check that the amdgpu kernel module is loaded."
        )
        sub = Gtk.Label(label=sub_txt, xalign=0)
        sub.add_css_class("muted-label")
        left_info.append(title)
        left_info.append(sub)
        left_info.set_hexpand(True)
        top_row.append(left_info)

        quick_auto = Gtk.Button(label="Launch Auto-OC")
        quick_auto.add_css_class("btn-amd-primary")
        quick_auto.connect("clicked", lambda *_: self._select_page("auto"))
        top_row.append(quick_auto)
        hero.append(top_row)

        # 6 Live KPI tiles
        kpi_grid = Gtk.Grid(column_spacing=10, row_spacing=10)
        kpi_grid.set_column_homogeneous(True)
        self.kpi_labels: Dict[str, Gtk.Label] = {}
        kpi_defs = [
            ("sclk", "CORE CLOCK"),
            ("mclk", "VRAM CLOCK"),
            ("vddgfx", "CORE VOLTAGE"),
            ("power", "GPU POWER (PPT)"),
            ("util", "GPU LOAD"),
            ("fan", "FAN / VRAM USED"),
        ]
        for idx, (k, lbl) in enumerate(kpi_defs):
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            tile.add_css_class("rf-subcard")
            kl = Gtk.Label(label=lbl, xalign=0)
            kl.add_css_class("kpi-label")
            kv = Gtk.Label(label="--", xalign=0)
            kv.add_css_class("kpi-value")
            tile.append(kl)
            tile.append(kv)
            kpi_grid.attach(tile, idx % 3, idx // 3, 1, 1)
            self.kpi_labels[k] = kv
        hero.append(kpi_grid)
        box.append(hero)

        # Live Rolling Temperature Chart
        chart_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        chart_card.add_css_class("rf-card")
        ch_lbl = Gtk.Label(label="LIVE THERMAL TELEMETRY (60s)", xalign=0)
        ch_lbl.add_css_class("section-title")
        chart_card.append(ch_lbl)
        self.thermal_chart = LiveThermalChart(max_points=60)
        chart_card.append(self.thermal_chart)
        box.append(chart_card)

        # 3-Column Thermal Cards: GPU | CPU | Motherboard & System
        temp_grid = Gtk.Grid(column_spacing=12, row_spacing=12)
        temp_grid.set_column_homogeneous(True)

        self.gpu_temp_box = self._make_thermal_card("GPU TEMPERATURES", "AMD Radeon Sensors")
        self.cpu_temp_box = self._make_thermal_card("CPU TEMPERATURES", "Detecting CPU...")
        self.mb_temp_box = self._make_thermal_card("MOTHERBOARD & SYSTEM", "Detecting Board...")

        temp_grid.attach(self.gpu_temp_box["card"], 0, 0, 1, 1)
        temp_grid.attach(self.cpu_temp_box["card"], 1, 0, 1, 1)
        temp_grid.attach(self.mb_temp_box["card"], 2, 0, 1, 1)
        box.append(temp_grid)

        return scroll

    def _make_thermal_card(self, section: str, subtitle: str) -> Dict[str, Gtk.Widget]:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("rf-card")
        sec = Gtk.Label(label=section, xalign=0)
        sec.add_css_class("section-title")
        sub = Gtk.Label(label=subtitle, xalign=0, wrap=True)
        sub.add_css_class("muted-label")
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        hint = Gtk.Label(xalign=0, wrap=True)
        hint.add_css_class("info-banner")
        hint.set_visible(False)

        card.append(sec)
        card.append(sub)
        card.append(rows)
        card.append(hint)
        return {"card": card, "subtitle": sub, "rows": rows, "hint": hint}

    def _populate_thermal_rows(
        self, container: Gtk.Box, readings: List[TempReading]
    ) -> None:
        child = container.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            container.remove(child)
            child = nxt

        if not readings:
            empty = Gtk.Label(label="No sensors reported", xalign=0)
            empty.add_css_class("muted-label")
            container.append(empty)
            return

        for r in readings:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
            top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            lbl = Gtk.Label(label=r.label, xalign=0, ellipsize=3)
            lbl.set_hexpand(True)
            val_txt = f"{r.temp_c:.1f} °C"
            if r.crit_c:
                val_txt += f"  (crit {r.crit_c:.0f}°)"
            val = Gtk.Label(label=val_txt, xalign=1)
            val.add_css_class("mono-val")
            top.append(lbl)
            top.append(val)

            bar = Gtk.ProgressBar()
            ceil = r.crit_c if (r.crit_c and r.crit_c > 50) else 100.0
            bar.set_fraction(max(0.0, min(1.0, r.temp_c / ceil)))
            bar.add_css_class(_temp_css_class(r.temp_c))
            row.append(top)
            row.append(bar)
            container.append(row)

    # ------------------------------------------------------- Page 2: Manual Tuning
    def _build_tuning_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)
        scroll.set_child(box)

        # Warning if OverDrive disabled or conflicting daemon detected
        self.tuning_warn_banner = Gtk.Label(xalign=0, wrap=True)
        self.tuning_warn_banner.add_css_class("red-banner")
        self.tuning_warn_banner.set_visible(False)
        box.append(self.tuning_warn_banner)

        # Profile Bar
        prof_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        prof_card.add_css_class("rf-card")
        plbl = Gtk.Label(label="PROFILES", xalign=0)
        plbl.add_css_class("section-title")
        self.profile_dropdown = Gtk.DropDown.new_from_strings(["(No saved profiles)"])
        self.profile_dropdown.set_hexpand(True)
        btn_load_prof = Gtk.Button(label="Load")
        btn_load_prof.add_css_class("btn-amd-secondary")
        btn_load_prof.connect("clicked", self._on_load_profile)
        btn_del_prof = Gtk.Button(label="Delete")
        btn_del_prof.add_css_class("btn-amd-secondary")
        btn_del_prof.connect("clicked", self._on_delete_profile)
        btn_save_prof = Gtk.Button(label="Save Current...")
        btn_save_prof.add_css_class("btn-amd-secondary")
        btn_save_prof.connect("clicked", self._on_save_profile_dialog)
        btn_systemd = Gtk.Button(label="Boot Service")
        btn_systemd.add_css_class("btn-amd-secondary")
        btn_systemd.set_tooltip_text("Generate CachyOS systemd service to apply on boot")
        btn_systemd.connect("clicked", self._on_export_systemd)

        for w in (plbl, self.profile_dropdown, btn_load_prof, btn_del_prof, btn_save_prof, btn_systemd):
            prof_card.append(w)
        box.append(prof_card)

        # Core Overclock & Undervolt Card
        core_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        core_card.add_css_class("rf-card")
        core_sec = Gtk.Label(label="GPU CORE OVERCLOCK & UNDERVOLT", xalign=0)
        core_sec.add_css_class("section-title")
        core_card.append(core_sec)

        # SCLK Offset / Max slider
        sclk_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.sclk_title_lbl = Gtk.Label(label="Core Clock Offset (SCLK_OFFSET)", xalign=0)
        self.sclk_title_lbl.add_css_class("card-title")
        self.sclk_title_lbl.set_hexpand(True)
        self.sclk_val_lbl = Gtk.Label(label="0 MHz", xalign=1)
        self.sclk_val_lbl.add_css_class("mono-val")
        sclk_row.append(self.sclk_title_lbl)
        sclk_row.append(self.sclk_val_lbl)
        self.sclk_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -500, 1000, 5)
        self.sclk_scale.set_draw_value(False)
        self.sclk_scale.connect("value-changed", self._on_slider_changed)
        core_card.append(sclk_row)
        core_card.append(self.sclk_scale)

        # Voltage Offset (Undervolt) slider
        uv_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        uv_title = Gtk.Label(label="Voltage Offset / Undervolt (VDDGFX_OFFSET)", xalign=0)
        uv_title.add_css_class("card-title")
        uv_title.set_hexpand(True)
        self.uv_val_lbl = Gtk.Label(label="0 mV", xalign=1)
        self.uv_val_lbl.add_css_class("mono-val")
        uv_row.append(uv_title)
        uv_row.append(self.uv_val_lbl)
        self.uv_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -200, 0, 5)
        self.uv_scale.set_draw_value(False)
        self.uv_scale.connect("value-changed", self._on_slider_changed)
        uv_hint = Gtk.Label(
            label="Negative mV lowers voltage curve -> reduces heat & power while boosting higher (typical sweet spot on RDNA 4: -40 to -85 mV).",
            xalign=0,
            wrap=True,
        )
        uv_hint.add_css_class("muted-label")
        core_card.append(uv_row)
        core_card.append(self.uv_scale)
        core_card.append(uv_hint)
        box.append(core_card)

        # Memory Tuning Card (Frequency + Normal / Fast Memory Timing toggle)
        mem_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        mem_card.add_css_class("rf-card")
        mem_sec = Gtk.Label(label="VRAM FREQUENCY & MEMORY TIMING", xalign=0)
        mem_sec.add_css_class("section-title")
        mem_card.append(mem_sec)

        mclk_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        mclk_title = Gtk.Label(label="Max Memory Frequency (OD_MCLK)", xalign=0)
        mclk_title.add_css_class("card-title")
        mclk_title.set_hexpand(True)
        self.mclk_val_lbl = Gtk.Label(label="1259 MHz", xalign=1)
        self.mclk_val_lbl.add_css_class("mono-val")
        mclk_row.append(mclk_title)
        mclk_row.append(self.mclk_val_lbl)
        self.mclk_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 97, 1500, 5)
        self.mclk_scale.set_draw_value(False)
        self.mclk_scale.connect("value-changed", self._on_slider_changed)
        mem_card.append(mclk_row)
        mem_card.append(self.mclk_scale)

        # Adrenalin-style Normal vs Fast Memory Timing Toggle
        timing_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        timing_left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        t_lbl = Gtk.Label(label="Memory Timing Mode (Adrenalin Style)", xalign=0)
        t_lbl.add_css_class("card-title")
        self.timing_status_lbl = Gtk.Label(xalign=0, wrap=True)
        self.timing_status_lbl.add_css_class("muted-label")
        timing_left.append(t_lbl)
        timing_left.append(self.timing_status_lbl)
        timing_left.set_hexpand(True)

        seg_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        seg_box.add_css_class("seg-box")
        self.btn_timing_normal = Gtk.ToggleButton(label="Default (Normal)")
        self.btn_timing_normal.add_css_class("seg-btn")
        self.btn_timing_normal.set_active(True)
        self.btn_timing_fast = Gtk.ToggleButton(label="Fast Timing")
        self.btn_timing_fast.add_css_class("seg-btn")
        self.btn_timing_fast.set_group(self.btn_timing_normal)
        seg_box.append(self.btn_timing_normal)
        seg_box.append(self.btn_timing_fast)

        timing_row.append(timing_left)
        timing_row.append(seg_box)
        mem_card.append(timing_row)

        self.timing_kernel_banner = Gtk.Label(xalign=0, wrap=True)
        self.timing_kernel_banner.add_css_class("info-banner")
        mem_card.append(self.timing_kernel_banner)
        box.append(mem_card)

        # Power Limit & DPM Power Profile Card
        pwr_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        pwr_card.add_css_class("rf-card")
        pwr_sec = Gtk.Label(label="POWER LIMIT & DPM PROFILE", xalign=0)
        pwr_sec.add_css_class("section-title")
        pwr_card.append(pwr_sec)

        pwr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        pwr_title = Gtk.Label(label="Total Board Power Limit (PPT Cap)", xalign=0)
        pwr_title.add_css_class("card-title")
        pwr_title.set_hexpand(True)
        self.pwr_val_lbl = Gtk.Label(label="304 W (0%)", xalign=1)
        self.pwr_val_lbl.add_css_class("mono-val")
        pwr_row.append(pwr_title)
        pwr_row.append(self.pwr_val_lbl)
        self.pwr_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 150, 400, 1)
        self.pwr_scale.set_draw_value(False)
        self.pwr_scale.connect("value-changed", self._on_slider_changed)
        pwr_card.append(pwr_row)
        pwr_card.append(self.pwr_scale)

        # Power Profile Dropdown
        dpm_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        dpm_lbl = Gtk.Label(label="AMDGPU Power Profile Mode (pp_power_profile_mode)", xalign=0)
        dpm_lbl.add_css_class("card-title")
        dpm_lbl.set_hexpand(True)
        profile_names = [f"{idx}: {name}" for idx, name in self.power_profiles.available] or [
            "0: BOOTUP_DEFAULT"
        ]
        self.dpm_dropdown = Gtk.DropDown.new_from_strings(profile_names)
        dpm_row.append(dpm_lbl)
        dpm_row.append(self.dpm_dropdown)
        pwr_card.append(dpm_row)
        box.append(pwr_card)

        # Apply / Reset Action Bar
        act_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.manual_dry_run_switch = Gtk.Switch()
        dry_lbl = Gtk.Label(label="Dry-Run (Simulate)")
        dry_lbl.add_css_class("muted-label")

        sp = Gtk.Box()
        sp.set_hexpand(True)

        btn_reload = Gtk.Button(label="Read Current HW")
        btn_reload.add_css_class("btn-amd-secondary")
        btn_reload.connect("clicked", lambda *_: self._sync_tuning_controls_from_hardware())

        btn_reset = Gtk.Button(label="Reset to Stock")
        btn_reset.add_css_class("btn-amd-danger")
        btn_reset.connect("clicked", self._on_reset_stock)

        btn_apply = Gtk.Button(label="Apply Tuning")
        btn_apply.add_css_class("btn-amd-primary")
        btn_apply.connect("clicked", self._on_apply_manual)

        for w in (self.manual_dry_run_switch, dry_lbl, sp, btn_reload, btn_reset, btn_apply):
            act_bar.append(w)
        box.append(act_bar)

        self._refresh_profile_dropdown()
        return scroll

    # ------------------------------------------------------- Page 2.5: Fan Curve
    def _build_fan_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)
        scroll.set_child(box)

        # Header Card
        hero = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        hero.add_css_class("rf-card-hero")
        hleft = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        hleft.set_hexpand(True)
        htitle = Gtk.Label(label="CUSTOM GPU FAN CURVE & ACOUSTICS", xalign=0)
        htitle.add_css_class("section-title")
        self.fan_mode_status_lbl = Gtk.Label(
            label="Drag any of the 5 crimson points below or pick a preset, then click Apply Fan Curve.",
            xalign=0,
            wrap=True,
        )
        self.fan_mode_status_lbl.add_css_class("muted-label")
        hleft.append(htitle)
        hleft.append(self.fan_mode_status_lbl)

        self.fan_live_lbl = Gtk.Label(label="0 RPM · 0% PWM · Junc --°C", xalign=1)
        self.fan_live_lbl.add_css_class("mono-val")
        hero.append(hleft)
        hero.append(self.fan_live_lbl)
        box.append(hero)

        # Interactive Cairo Curve Card
        curve_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        curve_card.add_css_class("rf-card")

        top_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        clbl = Gtk.Label(label="HOTSPOT TEMPERATURE vs. FAN SPEED CURVE", xalign=0)
        clbl.add_css_class("section-title")
        clbl.set_hexpand(True)

        for pname, pts in (
            ("Quiet", [(35, 20), (55, 30), (70, 45), (82, 65), (95, 85)]),
            ("Balanced", [(35, 25), (55, 40), (70, 58), (82, 78), (92, 100)]),
            ("Aggressive", [(30, 35), (50, 55), (65, 75), (78, 92), (88, 100)]),
        ):
            pb = Gtk.Button(label=pname)
            pb.add_css_class("btn-amd-secondary")
            pb.connect("clicked", self._on_fan_preset_clicked, pts)
            top_bar.append(pb)
        top_bar.prepend(clbl)
        curve_card.append(top_bar)

        self.fan_canvas = FanCurveCanvas(on_points_changed=self._on_fan_canvas_dragged)
        curve_card.append(self.fan_canvas)

        # 5-Point Numeric Spinners Row
        pts_grid = Gtk.Grid(column_spacing=10, row_spacing=6)
        pts_grid.set_column_homogeneous(True)
        self.fan_temp_spins: List[Gtk.SpinButton] = []
        self.fan_speed_spins: List[Gtk.SpinButton] = []
        for i in range(5):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            col.add_css_class("rf-subcard")
            pl = Gtk.Label(label=f"POINT {i + 1}", xalign=0)
            pl.add_css_class("kpi-label")

            t_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            t_lbl = Gtk.Label(label="°C:", xalign=0)
            t_lbl.add_css_class("muted-label")
            t_spin = Gtk.SpinButton.new_with_range(25, 100, 1)
            t_spin.set_hexpand(True)
            t_spin.connect("value-changed", self._on_fan_spin_changed, i)
            t_row.append(t_lbl)
            t_row.append(t_spin)

            s_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
            s_lbl = Gtk.Label(label="%:", xalign=0)
            s_lbl.add_css_class("muted-label")
            s_spin = Gtk.SpinButton.new_with_range(15, 100, 1)
            s_spin.set_hexpand(True)
            s_spin.connect("value-changed", self._on_fan_spin_changed, i)
            s_row.append(s_lbl)
            s_row.append(s_spin)

            col.append(pl)
            col.append(t_row)
            col.append(s_row)
            pts_grid.attach(col, i, 0, 1, 1)
            self.fan_temp_spins.append(t_spin)
            self.fan_speed_spins.append(s_spin)
        curve_card.append(pts_grid)
        box.append(curve_card)

        # Hardware Fan Settings Card (Zero RPM, Stop Temp, Min PWM, Acoustic Limit)
        hw_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hw_card.add_css_class("rf-card")
        hw_sec = Gtk.Label(label="HARDWARE FAN FEATURES (RDNA 3 / RDNA 4)", xalign=0)
        hw_sec.add_css_class("section-title")
        hw_card.append(hw_sec)

        z_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        zl = Gtk.Label(label="Zero RPM Mode (Stop fans when cool/idle)", xalign=0)
        zl.add_css_class("card-title")
        zl.set_hexpand(True)
        self.sw_zero_rpm = Gtk.Switch()
        z_row.append(zl)
        z_row.append(self.sw_zero_rpm)
        hw_card.append(z_row)

        opt_grid = Gtk.Grid(column_spacing=18, row_spacing=10)
        self.spin_zero_rpm_temp = Gtk.SpinButton.new_with_range(30, 80, 1)
        self.spin_min_pwm = Gtk.SpinButton.new_with_range(15, 100, 1)
        self.spin_acoustic_limit = Gtk.SpinButton.new_with_range(500, 5000, 50)

        opt_grid.attach(Gtk.Label(label="Zero RPM Stop Temp (°C):", xalign=0), 0, 0, 1, 1)
        opt_grid.attach(self.spin_zero_rpm_temp, 1, 0, 1, 1)
        opt_grid.attach(Gtk.Label(label="Minimum Fan PWM (%):", xalign=0), 2, 0, 1, 1)
        opt_grid.attach(self.spin_min_pwm, 3, 0, 1, 1)
        opt_grid.attach(Gtk.Label(label="Acoustic Max Limit (RPM):", xalign=0), 4, 0, 1, 1)
        opt_grid.attach(self.spin_acoustic_limit, 5, 0, 1, 1)
        hw_card.append(opt_grid)
        box.append(hw_card)

        # Action Bar
        f_act = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.fan_dry_run_switch = Gtk.Switch()
        fdry_lbl = Gtk.Label(label="Dry-Run (Simulate)")
        fdry_lbl.add_css_class("muted-label")
        fsp = Gtk.Box()
        fsp.set_hexpand(True)

        btn_fan_read = Gtk.Button(label="Read Current HW")
        btn_fan_read.add_css_class("btn-amd-secondary")
        btn_fan_read.connect("clicked", lambda *_: self._sync_fan_controls_from_hardware())

        btn_fan_reset = Gtk.Button(label="Reset to VBIOS Auto")
        btn_fan_reset.add_css_class("btn-amd-danger")
        btn_fan_reset.connect("clicked", self._on_reset_fan)

        btn_fan_apply = Gtk.Button(label="Apply Fan Curve")
        btn_fan_apply.add_css_class("btn-amd-primary")
        btn_fan_apply.connect("clicked", self._on_apply_fan)

        for w in (self.fan_dry_run_switch, fdry_lbl, fsp, btn_fan_read, btn_fan_reset, btn_fan_apply):
            f_act.append(w)
        box.append(f_act)

        return scroll

    # ------------------------------------------------------- Page 3: Auto Overclock
    def _build_auto_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)
        scroll.set_child(box)

        # Header intro
        intro = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        intro.add_css_class("rf-card-hero")
        ititle = Gtk.Label(label="AUTOMATED AMD GPU OVERCLOCK & UNDERVOLT ENGINE", xalign=0)
        ititle.add_css_class("section-title")
        idesc = Gtk.Label(
            label=(
                "Stepped hardware tuner using RadeonForge's headless EGL/GLES 3.1 compute & VRAM "
                "integrity benchmarker. Automatically monitors Junction/VRAM thermals, verifies "
                "bit-exact VRAM checksums, catches GDDR6 ECC slowdown, backs off for daily stability, "
                "and rolls back instantly on any failure."
            ),
            xalign=0,
            wrap=True,
        )
        idesc.add_css_class("muted-label")
        intro.append(ititle)
        intro.append(idesc)
        box.append(intro)

        # Mode & Preset Configuration Card
        cfg_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        cfg_card.add_css_class("rf-card")

        # Mode segmented buttons
        m_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        ml = Gtk.Label(label="Auto-Tune Mode", xalign=0)
        ml.add_css_class("card-title")
        ml.set_hexpand(True)
        m_seg = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        m_seg.add_css_class("seg-box")
        self.auto_mode_btns: Dict[str, Gtk.ToggleButton] = {}
        first_m = None
        for key, label in (
            ("full", "Full Auto Tune"),
            ("efficiency_uv", "Efficiency UV (Low Power)"),
            ("undervolt", "Auto Undervolt"),
            ("core_oc", "Auto Core OC"),
            ("vram_oc", "Auto VRAM OC"),
        ):
            tb = Gtk.ToggleButton(label=label)
            tb.add_css_class("seg-btn")
            if first_m is None:
                first_m = tb
                tb.set_active(True)
            else:
                tb.set_group(first_m)
            tb.connect("toggled", self._on_auto_mode_toggled)
            m_seg.append(tb)
            self.auto_mode_btns[key] = tb
        m_row.append(ml)
        m_row.append(m_seg)
        cfg_card.append(m_row)

        self.auto_mode_desc_lbl = Gtk.Label(
            label="Full Auto Tune: Raises power headroom, finds stable undervolt, boosts Core Offset & VRAM with ECC/crash checks.",
            xalign=0,
            wrap=True,
        )
        self.auto_mode_desc_lbl.add_css_class("muted-label")
        cfg_card.append(self.auto_mode_desc_lbl)

        # Preset aggressiveness segmented buttons
        p_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        pl = Gtk.Label(label="Tuning Aggressiveness", xalign=0)
        pl.add_css_class("card-title")
        pl.set_hexpand(True)
        p_seg = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        p_seg.add_css_class("seg-box")
        self.auto_preset_btns: Dict[str, Gtk.ToggleButton] = {}
        first_p = None
        for key, label in (
            ("conservative", "Conservative"),
            ("balanced", "Balanced"),
            ("aggressive", "Aggressive"),
        ):
            tb = Gtk.ToggleButton(label=label)
            tb.add_css_class("seg-btn")
            if first_p is None:
                first_p = tb
            else:
                tb.set_group(first_p)
            if key == "balanced":
                tb.set_active(True)
            p_seg.append(tb)
            self.auto_preset_btns[key] = tb
        p_row.append(pl)
        p_row.append(p_seg)
        cfg_card.append(p_row)

        # Safety Guardrails Grid
        g_grid = Gtk.Grid(column_spacing=18, row_spacing=10)
        self.spin_step_sec = Gtk.SpinButton.new_with_range(2, 30, 1)
        self.spin_step_sec.set_value(5)
        self.spin_max_junc = Gtk.SpinButton.new_with_range(70, 108, 1)
        self.spin_max_junc.set_value(95)
        self.spin_max_mem = Gtk.SpinButton.new_with_range(70, 105, 1)
        self.spin_max_mem.set_value(96)
        self.spin_perf_tol = Gtk.SpinButton.new_with_range(0.5, 10.0, 0.5)
        self.spin_perf_tol.set_digits(1)
        self.spin_perf_tol.set_value(1.5)
        self.spin_perf_tol.set_tooltip_text(
            "For Efficiency UV: how close to stock performance to stay while cutting Power Limit (e.g. 1.5% = keep >= 98.5% stock perf)."
        )

        g_grid.attach(Gtk.Label(label="Stress Pass Duration (sec):", xalign=0), 0, 0, 1, 1)
        g_grid.attach(self.spin_step_sec, 1, 0, 1, 1)
        g_grid.attach(Gtk.Label(label="Max Junction Abort (°C):", xalign=0), 2, 0, 1, 1)
        g_grid.attach(self.spin_max_junc, 3, 0, 1, 1)
        g_grid.attach(Gtk.Label(label="Max VRAM Abort (°C):", xalign=0), 4, 0, 1, 1)
        g_grid.attach(self.spin_max_mem, 5, 0, 1, 1)
        g_grid.attach(Gtk.Label(label="Efficiency UV Stock Tolerance (%):", xalign=0), 0, 1, 2, 1)
        g_grid.attach(self.spin_perf_tol, 2, 1, 1, 1)

        self.sw_backoff = Gtk.Switch(active=True)
        self.sw_power_bump = Gtk.Switch(active=True)
        self.sw_auto_dry = Gtk.Switch(active=False)

        sw_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18)
        for sw, txt in (
            (self.sw_backoff, "Daily-Stability Backoff"),
            (self.sw_power_bump, "Raise Power Limit Headroom"),
            (self.sw_auto_dry, "Dry-Run (Simulate Only)"),
        ):
            item = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            item.append(sw)
            lbl = Gtk.Label(label=txt)
            lbl.add_css_class("muted-label")
            item.append(lbl)
            sw_row.append(item)

        cfg_card.append(g_grid)
        cfg_card.append(sw_row)

        # Control buttons
        ctrl = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.btn_start_auto = Gtk.Button(label="Start Auto-Tune")
        self.btn_start_auto.add_css_class("btn-amd-primary")
        self.btn_start_auto.connect("clicked", self._on_start_auto_tune)

        self.btn_stop_auto = Gtk.Button(label="Emergency Stop & Rollback")
        self.btn_stop_auto.add_css_class("btn-amd-danger")
        self.btn_stop_auto.set_sensitive(False)
        self.btn_stop_auto.connect("clicked", self._on_stop_auto_tune)

        self.btn_save_auto = Gtk.Button(label="Save Auto-Tune Profile")
        self.btn_save_auto.add_css_class("btn-amd-secondary")
        self.btn_save_auto.set_sensitive(False)
        self.btn_save_auto.connect("clicked", self._on_save_auto_result)

        ctrl.append(self.btn_start_auto)
        ctrl.append(self.btn_stop_auto)
        ctrl.append(self.btn_save_auto)
        cfg_card.append(ctrl)
        box.append(cfg_card)

        # Progress & Live Log Console
        log_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        log_card.add_css_class("rf-card")
        self.auto_status_lbl = Gtk.Label(label="Ready. Choose a mode and press Start Auto-Tune.", xalign=0)
        self.auto_status_lbl.add_css_class("card-title")
        self.auto_progress = Gtk.ProgressBar()
        self.auto_progress.add_css_class("rf-progress")

        self.auto_log_buf = Gtk.TextBuffer()
        tv = Gtk.TextView(buffer=self.auto_log_buf)
        tv.set_editable(False)
        tv.set_monospace(True)
        tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        tv.add_css_class("rf-console")
        tv_scroll = Gtk.ScrolledWindow()
        tv_scroll.set_min_content_height(250)
        tv_scroll.set_vexpand(True)
        tv_scroll.set_child(tv)

        log_card.append(self.auto_status_lbl)
        log_card.append(self.auto_progress)
        log_card.append(tv_scroll)
        box.append(log_card)

        return scroll

    # ------------------------------------------------------- Page 4: Linux Drivers
    def _build_drivers_page(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)
        scroll.set_child(box)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        hdr = Gtk.Label(label="LINUX AMD GPU DRIVER & FIRMWARE STACK", xalign=0)
        hdr.add_css_class("section-title")
        hdr.set_hexpand(True)
        btn_ref = Gtk.Button(label="Refresh Info")
        btn_ref.add_css_class("btn-amd-secondary")
        btn_ref.connect("clicked", lambda *_: self._refresh_driver_info_async())
        top.append(hdr)
        top.append(btn_ref)
        box.append(top)

        self.drv_stack_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.drv_stack_card.add_css_class("rf-card")
        box.append(self.drv_stack_card)

        self.drv_pkg_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.drv_pkg_card.add_css_class("rf-card")
        box.append(self.drv_pkg_card)

        self.drv_fw_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.drv_fw_card.add_css_class("rf-card")
        box.append(self.drv_fw_card)

        return scroll

    def _clear_box(self, box: Gtk.Box) -> None:
        ch = box.get_first_child()
        while ch is not None:
            nxt = ch.get_next_sibling()
            box.remove(ch)
            ch = nxt

    def _add_kv_row(self, parent: Gtk.Box, k: str, v: str) -> None:
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        kl = Gtk.Label(label=k, xalign=0)
        kl.add_css_class("muted-label")
        kl.set_size_request(230, -1)
        vl = Gtk.Label(label=v, xalign=0, selectable=True, wrap=True)
        vl.add_css_class("mono-val")
        vl.set_hexpand(True)
        row.append(kl)
        row.append(vl)
        parent.append(row)

    def _refresh_driver_info_async(self) -> None:
        def worker() -> None:
            info = collect_driver_info(self.gpu)
            GLib.idle_add(self._render_driver_info, info)

        threading.Thread(target=worker, daemon=True).start()

    def _render_driver_info(self, info: DriverInfo) -> bool:
        # Stack Card
        self._clear_box(self.drv_stack_card)
        t1 = Gtk.Label(label="KERNEL, MESA & VULKAN STACK", xalign=0)
        t1.add_css_class("section-title")
        self.drv_stack_card.append(t1)

        self._add_kv_row(self.drv_stack_card, "Distribution", info.distro_name)
        self._add_kv_row(self.drv_stack_card, "Linux Kernel", info.kernel_release)
        self._add_kv_row(self.drv_stack_card, "Kernel GPU Driver", info.kernel_driver)
        self._add_kv_row(
            self.drv_stack_card,
            "amdgpu.ppfeaturemask",
            f"{info.ppfeaturemask} ({'OverDrive ENABLED' if info.overdrive_bit_enabled else 'OverDrive LOCKED'})",
        )
        if self.gpu:
            self._add_kv_row(self.drv_stack_card, "GPU Device", f"{self.gpu.display_name} [{self.gpu.vendor_id}:{self.gpu.device_id}]")
            self._add_kv_row(self.drv_stack_card, "VBIOS Version", self.gpu.vbios_version)
            self._add_kv_row(self.drv_stack_card, "VRAM", f"{self.gpu.vram_total_gb:.1f} GB ({self.gpu.vram_vendor})")
        self._add_kv_row(self.drv_stack_card, "Mesa Package", info.mesa_package)
        self._add_kv_row(self.drv_stack_card, "OpenGL Renderer", info.opengl_renderer)
        self._add_kv_row(self.drv_stack_card, "OpenGL Version", info.opengl_version)
        self._add_kv_row(self.drv_stack_card, "Vulkan API", info.vulkan_api_version)
        self._add_kv_row(self.drv_stack_card, "Vulkan Driver", f"{info.vulkan_driver_info} ({info.vulkan_driver_pkg})")
        self._add_kv_row(
            self.drv_stack_card,
            "Active OC Daemons",
            ", ".join(info.conflicting_daemons) if info.conflicting_daemons else "None detected",
        )

        if not info.overdrive_bit_enabled:
            hint = Gtk.Label(
                label=(
                    "To unlock OverDrive on CachyOS, add 'amdgpu.ppfeaturemask=0xfff7ffff' to your "
                    "bootloader kernel options (systemd-boot: /boot/loader/entries/*.conf, GRUB: /etc/default/grub, "
                    "Limine: /boot/limine.conf) and reboot."
                ),
                xalign=0,
                wrap=True,
            )
            hint.add_css_class("red-banner")
            self.drv_stack_card.append(hint)

        # Packages Card
        self._clear_box(self.drv_pkg_card)
        t2 = Gtk.Label(label="INSTALLED CACHYOS / ARCH GRAPHICS PACKAGES", xalign=0)
        t2.add_css_class("section-title")
        self.drv_pkg_card.append(t2)
        if info.packages:
            for pkg, ver in info.packages:
                self._add_kv_row(self.drv_pkg_card, pkg, ver)
        else:
            self._add_kv_row(self.drv_pkg_card, "Packages", "pacman query unavailable")

        # Firmware Card
        self._clear_box(self.drv_fw_card)
        t3 = Gtk.Label(label=f"GPU FIRMWARE VERSIONS ({len(info.firmware_versions)} MODULES)", xalign=0)
        t3.add_css_class("section-title")
        self.drv_fw_card.append(t3)
        fw_grid = Gtk.Grid(column_spacing=18, row_spacing=6)
        fw_grid.set_column_homogeneous(True)
        for idx, (k, v) in enumerate(info.firmware_versions.items()):
            cell = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            cell.add_css_class("rf-subcard")
            kl = Gtk.Label(label=k, xalign=0)
            kl.add_css_class("muted-label")
            kl.set_hexpand(True)
            vl = Gtk.Label(label=v, xalign=1, selectable=True)
            vl.add_css_class("mono-val")
            cell.append(kl)
            cell.append(vl)
            fw_grid.attach(cell, idx % 3, idx // 3, 1, 1)
        self.drv_fw_card.append(fw_grid)
        return False

    # ----------------------------------------------------------- Live Polling
    def _poll_telemetry(self) -> bool:
        telem = read_gpu_telemetry(self.gpu) if self.gpu else GpuTelemetry()
        thermals: SystemThermalSnapshot = read_system_thermals()

        # KPI Tiles
        self.kpi_labels["sclk"].set_text(
            f"{telem.sclk_mhz} MHz" if telem.sclk_mhz is not None else "--"
        )
        if telem.mclk_mhz is not None:
            self.kpi_labels["mclk"].set_text(
                f"{telem.mclk_mhz} MHz ({telem.effective_vram_gbps} Gbps)"
            )
        else:
            self.kpi_labels["mclk"].set_text("--")
        self.kpi_labels["vddgfx"].set_text(
            f"{telem.vddgfx_mv} mV" if telem.vddgfx_mv is not None else "--"
        )
        if telem.power_draw_w is not None:
            cap_str = f" / {telem.power_cap_w:.0f}W" if telem.power_cap_w else ""
            self.kpi_labels["power"].set_text(f"{telem.power_draw_w:.0f} W{cap_str}")
        else:
            self.kpi_labels["power"].set_text("--")
        self.kpi_labels["util"].set_text(
            f"{telem.gpu_busy_pct}%" if telem.gpu_busy_pct is not None else "--"
        )
        fan_part = f"{telem.fan_rpm} RPM" if telem.fan_rpm is not None else "--"
        vram_part = (
            f"{telem.vram_used_mb / 1024:.1f}/{telem.vram_total_mb / 1024:.0f} GB"
            if (telem.vram_used_mb is not None and telem.vram_total_mb)
            else ""
        )
        self.kpi_labels["fan"].set_text(f"{fan_part} · {vram_part}" if vram_part else fan_part)

        # Sidebar mini summary
        e_txt = f"{telem.temp_edge_c:.0f}°C" if telem.temp_edge_c is not None else "--"
        j_txt = f"{telem.temp_junction_c:.0f}°C" if telem.temp_junction_c is not None else "--"
        p_txt = f"{telem.power_draw_w:.0f}W" if telem.power_draw_w is not None else "--"
        self.sidebar_stat_lbl.set_text(f"Edge {e_txt} · Junc {j_txt} · {p_txt}")

        # Thermal Cards
        self.cpu_temp_box["subtitle"].set_text(thermals.cpu_model)
        board_sub = f"{thermals.board_vendor} {thermals.board_name}".strip()
        if thermals.bios_version:
            board_sub += f" (BIOS {thermals.bios_version})"
        self.mb_temp_box["subtitle"].set_text(board_sub)

        self._populate_thermal_rows(self.gpu_temp_box["rows"], thermals.gpu_temps)
        self._populate_thermal_rows(self.cpu_temp_box["rows"], thermals.cpu_temps)
        self._populate_thermal_rows(
            self.mb_temp_box["rows"], thermals.motherboard_temps + thermals.system_temps
        )

        if thermals.superio_hint:
            self.mb_temp_box["hint"].set_text(thermals.superio_hint)
            self.mb_temp_box["hint"].set_visible(True)
        else:
            self.mb_temp_box["hint"].set_visible(False)

        # Chart sample
        cpu_t = thermals.cpu_temps[0].temp_c if thermals.cpu_temps else None
        mb_t = thermals.motherboard_temps[0].temp_c if thermals.motherboard_temps else None
        self.thermal_chart.push_sample(
            telem.temp_edge_c,
            telem.temp_junction_c,
            telem.temp_mem_c,
            cpu_t,
            mb_t,
        )

        # Update Fan Curve live crosshair dot & readout
        if hasattr(self, "fan_canvas"):
            self.fan_canvas.set_live_state(telem.temp_junction_c, telem.fan_pwm_pct)
            frpm = f"{telem.fan_rpm} RPM" if telem.fan_rpm is not None else "-- RPM"
            fpwm = f"{telem.fan_pwm_pct}% PWM" if telem.fan_pwm_pct is not None else "--%"
            fj = f"{telem.temp_junction_c:.0f}°C" if telem.temp_junction_c is not None else "--°C"
            self.fan_live_lbl.set_text(f"{frpm} · {fpwm} · Junc {fj}")
        return True

    # ----------------------------------------------------- Tuning Controls Sync
    def _sync_tuning_controls_from_hardware(self) -> None:
        if not self.gpu:
            return
        self._syncing_sliders = True
        self.od_state = parse_overdrive_state(self.gpu)
        self.power_profiles = read_power_profiles(self.gpu)
        telem = read_gpu_telemetry(self.gpu)

        warnings: List[str] = []
        if not self.od_state.available:
            warnings.append(
                "OverDrive (pp_od_clk_voltage) is locked. Add amdgpu.ppfeaturemask=0xfff7ffff to boot parameters."
            )
        daemons = check_conflicting_daemons()
        if daemons:
            warnings.append(
                f"Active GPU tuning service detected ({', '.join(daemons)}). It may overwrite settings if it also manages clocks."
            )
        if warnings:
            self.tuning_warn_banner.set_text(" ".join(warnings))
            self.tuning_warn_banner.set_visible(True)
        else:
            self.tuning_warn_banner.set_visible(False)

        # Core clock slider
        if self.od_state.sclk_offset_range is not None:
            r = self.od_state.sclk_offset_range
            self.sclk_title_lbl.set_text("Core Clock Offset (OD_SCLK_OFFSET)")
            self.sclk_scale.set_range(r.min_val, r.max_val)
            self.sclk_scale.set_value(self.od_state.sclk_offset_mhz or 0)
            self.sclk_scale.set_sensitive(True)
        elif self.od_state.sclk_range is not None:
            r = self.od_state.sclk_range
            self.sclk_title_lbl.set_text("Max Core Clock (OD_SCLK)")
            self.sclk_scale.set_range(r.min_val, r.max_val)
            self.sclk_scale.set_value(self.od_state.sclk_max_mhz or r.max_val)
            self.sclk_scale.set_sensitive(True)
        else:
            self.sclk_scale.set_sensitive(False)

        # Undervolt slider
        if self.od_state.vddgfx_offset_range is not None:
            r = self.od_state.vddgfx_offset_range
            self.uv_scale.set_range(r.min_val, r.max_val)
            self.uv_scale.set_value(self.od_state.vddgfx_offset_mv or 0)
            self.uv_scale.set_sensitive(True)
        else:
            self.uv_scale.set_sensitive(False)

        # MCLK slider
        if self.od_state.mclk_range is not None:
            r = self.od_state.mclk_range
            self.mclk_scale.set_range(r.min_val, r.max_val)
            self.mclk_scale.set_value(self.od_state.mclk_max_mhz or r.min_val)
            self.mclk_scale.set_sensitive(True)
        else:
            self.mclk_scale.set_sensitive(False)

        # Fast Memory Timing toggle status
        if self.od_state.fast_timing_supported:
            self.btn_timing_fast.set_sensitive(True)
            self.timing_status_lbl.set_text("Kernel sysfs memory timing switching is supported.")
            self.timing_kernel_banner.set_visible(False)
            if self.od_state.fast_timing_mode == "fast":
                self.btn_timing_fast.set_active(True)
            else:
                self.btn_timing_normal.set_active(True)
        else:
            self.btn_timing_normal.set_active(True)
            self.btn_timing_fast.set_sensitive(False)
            self.timing_status_lbl.set_text("Status: Default (Normal) — Fast Timing not exposed by Linux amdgpu")
            self.timing_kernel_banner.set_text(self.od_state.fast_timing_reason)
            self.timing_kernel_banner.set_visible(True)

        # Power cap slider
        self._default_pwr_w = telem.power_cap_default_w or 300.0
        if telem.power_cap_min_w is not None and telem.power_cap_max_w is not None:
            self.pwr_scale.set_range(telem.power_cap_min_w, telem.power_cap_max_w)
            self.pwr_scale.set_value(telem.power_cap_w or self._default_pwr_w)
            self.pwr_scale.set_sensitive(True)
        else:
            self.pwr_scale.set_sensitive(False)

        # DPM Power profile selection
        for i, (pidx, _pname) in enumerate(self.power_profiles.available):
            if pidx == self.power_profiles.active_index:
                self.dpm_dropdown.set_selected(i)
                break

        self._syncing_sliders = False
        self._update_slider_labels()

    def _on_slider_changed(self, *_args) -> None:
        if not self._syncing_sliders:
            self._update_slider_labels()

    def _update_slider_labels(self) -> None:
        sclk_v = int(round(self.sclk_scale.get_value()))
        if self.od_state.sclk_offset_range is not None:
            self.sclk_val_lbl.set_text(f"{sclk_v:+d} MHz")
        else:
            self.sclk_val_lbl.set_text(f"{sclk_v} MHz")

        uv_v = int(round(self.uv_scale.get_value()))
        self.uv_val_lbl.set_text(f"{uv_v:+d} mV")

        mclk_v = int(round(self.mclk_scale.get_value()))
        eff_mhz = mclk_v * 2
        gbps = (mclk_v * 16.0) / 1000.0
        self.mclk_val_lbl.set_text(f"{mclk_v} MHz  ({eff_mhz} MHz eff · {gbps:.1f} Gbps)")

        pwr_v = round(self.pwr_scale.get_value())
        def_w = getattr(self, "_default_pwr_w", 300.0)
        pct = ((pwr_v - def_w) / def_w) * 100.0 if def_w else 0.0
        self.pwr_val_lbl.set_text(f"{pwr_v} W  ({pct:+.0f}% vs {def_w:.0f}W stock)")

    def _gather_manual_settings(self) -> Optional[TuningSettings]:
        if not self.gpu:
            return None
        sclk_offset = None
        sclk_max = None
        if self.od_state.sclk_offset_range is not None:
            sclk_offset = int(round(self.sclk_scale.get_value()))
        elif self.od_state.sclk_range is not None:
            sclk_max = int(round(self.sclk_scale.get_value()))

        p_sel = self.dpm_dropdown.get_selected()
        pidx = (
            self.power_profiles.available[p_sel][0]
            if (self.power_profiles.available and p_sel < len(self.power_profiles.available))
            else None
        )

        return TuningSettings(
            card=self.gpu.card_name,
            sclk_offset_mhz=sclk_offset,
            sclk_max_mhz=sclk_max,
            vddgfx_offset_mv=int(round(self.uv_scale.get_value()))
            if self.od_state.vddgfx_offset_range
            else None,
            mclk_max_mhz=int(round(self.mclk_scale.get_value()))
            if self.od_state.mclk_range
            else None,
            power_cap_w=float(round(self.pwr_scale.get_value())),
            power_profile_index=pidx,
            fast_timing_mode="fast" if self.btn_timing_fast.get_active() else "normal",
        )

    def _on_apply_manual(self, *_args) -> None:
        settings = self._gather_manual_settings()
        if settings is None:
            return
        dry = self.manual_dry_run_switch.get_active()

        def worker() -> None:
            res = self.controller.apply(settings, dry_run=dry)
            def done() -> bool:
                if res.ok:
                    self._show_toast("Applied: " + ", ".join(res.applied))
                    if not dry:
                        self._sync_tuning_controls_from_hardware()
                else:
                    self._show_toast(f"Apply failed: {res.error}", timeout=5)
                return False
            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    def _on_reset_stock(self, *_args) -> None:
        if not self.gpu:
            return
        dry = self.manual_dry_run_switch.get_active()

        def worker() -> None:
            res = self.controller.reset(self.gpu.card_name, dry_run=dry)
            def done() -> bool:
                if res.ok:
                    self._show_toast("GPU reset to stock defaults.")
                    if not dry:
                        self._sync_tuning_controls_from_hardware()
                else:
                    self._show_toast(f"Reset failed: {res.error}", timeout=5)
                return False
            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    # --------------------------------------------------------------- Profiles
    def _refresh_profile_dropdown(self) -> None:
        profs = load_profiles()
        self._profile_names = sorted(profs.keys())
        items = self._profile_names if self._profile_names else ["(No saved profiles)"]
        self.profile_dropdown.set_model(Gtk.StringList.new(items))

    def _on_load_profile(self, *_args) -> None:
        if not self._profile_names:
            return
        idx = self.profile_dropdown.get_selected()
        if idx >= len(self._profile_names):
            return
        name = self._profile_names[idx]
        profs = load_profiles()
        s = profs.get(name)
        if not s:
            return
        self._syncing_sliders = True
        if s.sclk_offset_mhz is not None and self.od_state.sclk_offset_range:
            self.sclk_scale.set_value(s.sclk_offset_mhz)
        elif s.sclk_max_mhz is not None and self.od_state.sclk_range:
            self.sclk_scale.set_value(s.sclk_max_mhz)
        if s.vddgfx_offset_mv is not None and self.od_state.vddgfx_offset_range:
            self.uv_scale.set_value(s.vddgfx_offset_mv)
        if s.mclk_max_mhz is not None and self.od_state.mclk_range:
            self.mclk_scale.set_value(s.mclk_max_mhz)
        if s.power_cap_w is not None:
            self.pwr_scale.set_value(s.power_cap_w)
        self._syncing_sliders = False
        self._update_slider_labels()
        self._show_toast(f"Loaded profile '{name}'. Click Apply Tuning to activate.")

    def _on_delete_profile(self, *_args) -> None:
        if not self._profile_names:
            return
        idx = self.profile_dropdown.get_selected()
        if idx >= len(self._profile_names):
            return
        name = self._profile_names[idx]
        delete_profile(name)
        self._refresh_profile_dropdown()
        self._show_toast(f"Deleted profile '{name}'.")

    def _on_save_profile_dialog(self, *_args) -> None:
        settings = self._gather_manual_settings()
        if settings is None:
            return
        self._prompt_save_profile(settings, default_name="RX-9070XT-Daily")

    def _prompt_save_profile(self, settings: TuningSettings, default_name: str) -> None:
        dlg = Adw.MessageDialog(
            transient_for=self,
            heading="Save Overclock Profile",
            body="Enter a name for this tuning profile:",
        )
        entry = Gtk.Entry()
        entry.set_text(default_name)
        dlg.set_extra_child(entry)
        dlg.add_response("cancel", "Cancel")
        dlg.add_response("save", "Save Profile")
        dlg.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

        def on_resp(_d, resp_id: str) -> None:
            if resp_id == "save":
                name = entry.get_text().strip()
                if name:
                    save_profile(name, settings)
                    self._refresh_profile_dropdown()
                    self._show_toast(f"Saved profile '{name}'.")

        dlg.connect("response", on_resp)
        dlg.present()

    def _on_export_systemd(self, *_args) -> None:
        settings = self._gather_manual_settings()
        if settings is None:
            return
        unit_text = generate_systemd_service(settings)
        out_path = Path.home() / ".config" / "radeon-forge" / "radeon-forge-apply.service"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(unit_text, encoding="utf-8")

        dlg = Adw.MessageDialog(
            transient_for=self,
            heading="CachyOS Boot Service Generated",
            body=(
                f"Saved systemd service to:\n{out_path}\n\n"
                f"To enable on boot in CachyOS, run:\n"
                f"sudo cp {out_path} /etc/systemd/system/\n"
                f"sudo systemctl enable --now radeon-forge-apply.service"
            ),
        )
        dlg.add_response("ok", "Got it")
        dlg.present()

    # ----------------------------------------------------------- Auto-OC Flow
    def _append_auto_log(self, msg: str) -> None:
        def _do() -> bool:
            end_it = self.auto_log_buf.get_end_iter()
            self.auto_log_buf.insert(end_it, msg + "\n")
            return False

        GLib.idle_add(_do)

    def _update_auto_progress(self, frac: float, status: str) -> None:
        def _do() -> bool:
            self.auto_progress.set_fraction(max(0.0, min(1.0, frac)))
            self.auto_status_lbl.set_text(status)
            return False

        GLib.idle_add(_do)

    def _on_start_auto_tune(self, *_args) -> None:
        if not self.gpu:
            self._show_toast("No AMD GPU detected.")
            return
        if self.tuning_thread and self.tuning_thread.is_alive():
            return

        mode = next((k for k, b in self.auto_mode_btns.items() if b.get_active()), "full")
        preset = next((k for k, b in self.auto_preset_btns.items() if b.get_active()), "balanced")

        cfg = AutoTuneConfig(
            mode=mode,
            aggressiveness=preset,
            step_seconds=float(self.spin_step_sec.get_value()),
            max_junction_c=float(self.spin_max_junc.get_value()),
            max_mem_c=float(self.spin_max_mem.get_value()),
            perf_tolerance_pct=float(self.spin_perf_tol.get_value()),
            apply_safety_backoff=self.sw_backoff.get_active(),
            raise_power_limit=self.sw_power_bump.get_active(),
            dry_run=self.sw_auto_dry.get_active(),
        )

        self.auto_log_buf.set_text("")
        self.auto_progress.set_fraction(0.0)
        self.btn_start_auto.set_sensitive(False)
        self.btn_stop_auto.set_sensitive(True)
        self.btn_save_auto.set_sensitive(False)
        self._last_tune_report = None

        self.active_tuner = AutoTunerEngine(self.gpu, self.controller, self.stress_runner)

        def worker() -> None:
            report = self.active_tuner.run(
                cfg,
                on_log=self._append_auto_log,
                on_progress=self._update_auto_progress,
            )

            def finish() -> bool:
                self._last_tune_report = report
                self.btn_start_auto.set_sensitive(True)
                self.btn_stop_auto.set_sensitive(False)
                self.btn_save_auto.set_sensitive(bool(report.success and report.best_settings))
                self.auto_status_lbl.set_text(report.summary)
                if not cfg.dry_run:
                    self._sync_tuning_controls_from_hardware()
                self._show_toast(
                    "Auto-Tune finished!" if report.success else "Auto-Tune aborted & rolled back.",
                    timeout=5,
                )
                return False

            GLib.idle_add(finish)

        self.tuning_thread = threading.Thread(target=worker, daemon=True)
        self.tuning_thread.start()

    def _on_stop_auto_tune(self, *_args) -> None:
        if self.active_tuner:
            self.active_tuner.stop()
            self._append_auto_log("Emergency Stop requested — halting stress & rolling back...")

    def _on_save_auto_result(self, *_args) -> None:
        if self._last_tune_report and self._last_tune_report.best_settings:
            self._prompt_save_profile(
                self._last_tune_report.best_settings,
                default_name="Auto-Tuned-Verified",
            )

    def _on_auto_mode_toggled(self, *_args) -> None:
        mode = next((k for k, b in self.auto_mode_btns.items() if b.get_active()), "full")
        descs = {
            "full": "Full Auto Tune: Raises power headroom, finds stable undervolt, boosts Core Offset & VRAM with ECC and kernel crash checks.",
            "efficiency_uv": "Efficiency UV (Stock Perf, Lower Power): Benchmarks true stock speed, finds your lowest stable undervolt, then steps Power Limit down while keeping stock performance (within tolerance) for lower power draw & temps.",
            "undervolt": "Auto Undervolt: Steps VDDGFX_OFFSET downward with real-time amdgpu driver reset detection and automatic safety backoff.",
            "core_oc": "Auto Core OC: Raises power headroom (optional) and steps SCLK_OFFSET upward until stability or thermal limit.",
            "vram_oc": "Auto VRAM OC: Steps OD_MCLK upward while verifying bit-exact VRAM checksums and stopping if GDDR6 ECC slowdown occurs.",
        }
        self.auto_mode_desc_lbl.set_text(descs.get(mode, ""))

    # ----------------------------------------------------------- Fan Curve Sync & Actions
    def _sync_fan_controls_from_hardware(self) -> None:
        if not self.gpu:
            return
        self._syncing_fan = True
        self.fan_state = parse_fan_control_state(self.gpu)

        if not self.fan_state.available:
            self.fan_mode_status_lbl.set_text(
                "Hardware fan curve (gpu_od/fan_ctrl) is not exposed by this GPU/kernel."
            )
            self._syncing_fan = False
            return

        tr = self.fan_state.temp_range
        sr = self.fan_state.speed_range
        self.fan_canvas.set_ranges(tr.min_val, tr.max_val, sr.min_val, sr.max_val)

        if self.fan_state.using_vbios_default or len(self.fan_state.points) < 5:
            self.fan_mode_status_lbl.set_text(
                "Currently using Stock VBIOS Automatic Fan Curve. Drag points or choose a preset and click Apply Fan Curve."
            )
            pts = [(35, 25), (55, 40), (70, 58), (82, 78), (92, 100)]
        else:
            self.fan_mode_status_lbl.set_text(
                "Active Custom Hardware Fan Curve loaded from GPU SMU (gpu_od/fan_ctrl/fan_curve)."
            )
            pts = [(p.temp_c, p.speed_pct) for p in self.fan_state.points[:5]]

        for i, (t, s) in enumerate(pts):
            self.fan_temp_spins[i].set_range(tr.min_val, tr.max_val)
            self.fan_speed_spins[i].set_range(sr.min_val, sr.max_val)
            self.fan_temp_spins[i].set_value(t)
            self.fan_speed_spins[i].set_value(s)
        self.fan_canvas.set_points(pts)

        if self.fan_state.zero_rpm_enable is not None:
            self.sw_zero_rpm.set_active(self.fan_state.zero_rpm_enable)
        self.spin_zero_rpm_temp.set_range(
            self.fan_state.zero_rpm_stop_range.min_val,
            self.fan_state.zero_rpm_stop_range.max_val,
        )
        if self.fan_state.zero_rpm_stop_temp is not None:
            self.spin_zero_rpm_temp.set_value(self.fan_state.zero_rpm_stop_temp)

        self.spin_min_pwm.set_range(
            self.fan_state.minimum_pwm_range.min_val,
            self.fan_state.minimum_pwm_range.max_val,
        )
        if self.fan_state.minimum_pwm is not None:
            self.spin_min_pwm.set_value(self.fan_state.minimum_pwm)

        self.spin_acoustic_limit.set_range(
            self.fan_state.acoustic_limit_range.min_val,
            self.fan_state.acoustic_limit_range.max_val,
        )
        if self.fan_state.acoustic_limit_rpm is not None:
            self.spin_acoustic_limit.set_value(self.fan_state.acoustic_limit_rpm)

        self._syncing_fan = False

    def _on_fan_preset_clicked(self, _btn: Gtk.Button, pts: List[tuple]) -> None:
        self._syncing_fan = True
        for i, (t, s) in enumerate(pts[:5]):
            self.fan_temp_spins[i].set_value(t)
            self.fan_speed_spins[i].set_value(s)
        self.fan_canvas.set_points(list(pts[:5]))
        self._syncing_fan = False

    def _on_fan_canvas_dragged(self, pts: List[tuple]) -> None:
        self._syncing_fan = True
        for i, (t, s) in enumerate(pts[:5]):
            self.fan_temp_spins[i].set_value(t)
            self.fan_speed_spins[i].set_value(s)
        self._syncing_fan = False

    def _on_fan_spin_changed(self, _spin: Gtk.SpinButton, _idx: int) -> None:
        if self._syncing_fan:
            return
        pts = [
            (int(self.fan_temp_spins[i].get_value()), int(self.fan_speed_spins[i].get_value()))
            for i in range(5)
        ]
        # Enforce non-decreasing monotonic points smoothly
        cleaned = []
        prev_t, prev_s = self.fan_state.temp_range.min_val, self.fan_state.speed_range.min_val
        for t, s in pts:
            t = max(prev_t, t)
            s = max(prev_s, s)
            cleaned.append((t, s))
            prev_t, prev_s = t, s
        self.fan_canvas.set_points(cleaned)

    def _on_apply_fan(self, *_args) -> None:
        if not self.gpu:
            return
        pts = [
            {"temp_c": int(t), "speed_pct": int(s)}
            for (t, s) in self.fan_canvas.points[:5]
        ]
        fan_cfg = FanControlSettings(
            card=self.gpu.card_name,
            points=pts,
            zero_rpm_enable=self.sw_zero_rpm.get_active(),
            zero_rpm_stop_temp=int(self.spin_zero_rpm_temp.get_value()),
            minimum_pwm=int(self.spin_min_pwm.get_value()),
            acoustic_limit_rpm=int(self.spin_acoustic_limit.get_value()),
        )
        dry = self.fan_dry_run_switch.get_active()

        def worker() -> None:
            res = self.controller.apply_fan(fan_cfg, dry_run=dry)
            def done() -> bool:
                if res.ok:
                    self._show_toast("Fan curve applied: " + ", ".join(res.applied))
                    if not dry:
                        self._sync_fan_controls_from_hardware()
                else:
                    self._show_toast(f"Fan curve apply failed: {res.error}", timeout=5)
                return False
            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    def _on_reset_fan(self, *_args) -> None:
        if not self.gpu:
            return
        dry = self.fan_dry_run_switch.get_active()

        def worker() -> None:
            res = self.controller.reset_fan(self.gpu.card_name, dry_run=dry)
            def done() -> bool:
                if res.ok:
                    self._show_toast("Fan control reset to VBIOS Auto defaults.")
                    if not dry:
                        self._sync_fan_controls_from_hardware()
                else:
                    self._show_toast(f"Fan reset failed: {res.error}", timeout=5)
                return False
            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()
