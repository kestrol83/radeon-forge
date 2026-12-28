"""Custom Cairo real-time rolling temperature chart for RadeonForge."""

from __future__ import annotations

from collections import deque
from typing import Deque, Dict, List, Optional, Tuple

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk


SERIES_SPEC: List[Tuple[str, str, Tuple[float, float, float]]] = [
    ("gpu_edge", "GPU Edge", (0.93, 0.11, 0.14)),       # AMD Crimson Red
    ("gpu_junc", "GPU Hotspot", (1.00, 0.48, 0.10)),    # Ember Orange
    ("gpu_mem", "GPU VRAM", (0.96, 0.30, 0.56)),        # Neon Magenta-Red
    ("cpu_tctl", "CPU Tctl", (0.22, 0.74, 0.97)),       # Ice Cyan
    ("mb_chip", "Motherboard", (0.20, 0.83, 0.60)),     # Emerald
]


class LiveThermalChart(Gtk.DrawingArea):
    """60-sample smooth live temperature graph rendered with Cairo."""

    def __init__(self, max_points: int = 60) -> None:
        super().__init__()
        self.max_points = max_points
        self.set_content_height(190)
        self.set_hexpand(True)
        self.history: Dict[str, Deque[Optional[float]]] = {
            key: deque(maxlen=max_points) for key, _, _ in SERIES_SPEC
        }
        self.set_draw_func(self._on_draw)

    def push_sample(
        self,
        gpu_edge: Optional[float],
        gpu_junc: Optional[float],
        gpu_mem: Optional[float],
        cpu_tctl: Optional[float],
        mb_chip: Optional[float],
    ) -> None:
        self.history["gpu_edge"].append(gpu_edge)
        self.history["gpu_junc"].append(gpu_junc)
        self.history["gpu_mem"].append(gpu_mem)
        self.history["cpu_tctl"].append(cpu_tctl)
        self.history["mb_chip"].append(mb_chip)
        self.queue_draw()

    def _on_draw(self, area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        # Background
        cr.set_source_rgb(0.055, 0.055, 0.075)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        pad_l, pad_r, pad_t, pad_b = 44, 14, 26, 20
        plot_w = max(10, width - pad_l - pad_r)
        plot_h = max(10, height - pad_t - pad_b)

        y_min, y_max = 20.0, 105.0

        # Horizontal grid lines (20, 40, 60, 80, 100 C)
        cr.set_line_width(1.0)
        cr.select_font_face("monospace", 0, 0)
        cr.set_font_size(10.5)
        for deg in (20, 40, 60, 80, 100):
            frac = (deg - y_min) / (y_max - y_min)
            y = pad_t + plot_h * (1.0 - frac)
            if deg == 100:
                cr.set_source_rgba(0.93, 0.11, 0.14, 0.35)
            else:
                cr.set_source_rgba(1.0, 1.0, 1.0, 0.08)
            cr.move_to(pad_l, y)
            cr.line_to(pad_l + plot_w, y)
            cr.stroke()

            cr.set_source_rgba(0.62, 0.65, 0.72, 0.9)
            cr.move_to(6, y + 3.5)
            cr.show_text(f"{deg}°C")

        # Vertical grid lines
        for i in range(1, 6):
            x = pad_l + (plot_w * i) / 6.0
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.05)
            cr.move_to(x, pad_t)
            cr.line_to(x, pad_t + plot_h)
            cr.stroke()

        # Plot each series
        for key, _label, (r, g, b) in SERIES_SPEC:
            pts = list(self.history[key])
            if len(pts) < 2:
                continue

            # Subtle area fill for GPU Edge / Hotspot
            coords: List[Tuple[float, float]] = []
            n = self.max_points
            offset = n - len(pts)
            for idx, val in enumerate(pts):
                if val is None:
                    continue
                clamped = max(y_min, min(y_max, val))
                x = pad_l + ((offset + idx) / max(1, n - 1)) * plot_w
                y = pad_t + plot_h * (1.0 - (clamped - y_min) / (y_max - y_min))
                coords.append((x, y))

            if len(coords) < 2:
                continue

            if key == "gpu_junc":
                cr.set_source_rgba(r, g, b, 0.08)
                cr.move_to(coords[0][0], pad_t + plot_h)
                for x, y in coords:
                    cr.line_to(x, y)
                cr.line_to(coords[-1][0], pad_t + plot_h)
                cr.close_path()
                cr.fill()

            cr.set_source_rgb(r, g, b)
            cr.set_line_width(2.0 if key.startswith("gpu_") else 1.7)
            cr.move_to(coords[0][0], coords[0][1])
            for x, y in coords[1:]:
                cr.line_to(x, y)
            cr.stroke()

        # Top legend bar
        lx = pad_l
        cr.set_font_size(11.0)
        for key, label, (r, g, b) in SERIES_SPEC:
            vals = self.history[key]
            latest = next((v for v in reversed(vals) if v is not None), None)
            val_txt = f"{latest:.0f}°C" if latest is not None else "--"
            cr.set_source_rgb(r, g, b)
            cr.rectangle(lx, 8, 9, 9)
            cr.fill()
            cr.set_source_rgb(0.88, 0.90, 0.93)
            txt = f"{label}: {val_txt}"
            cr.move_to(lx + 13, 16)
            cr.show_text(txt)
            lx += max(112, len(txt) * 7 + 20)
            if lx > width - 80:
                break
