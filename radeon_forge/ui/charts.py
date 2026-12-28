"""Custom Cairo real-time rolling temperature chart for RadeonForge."""

from __future__ import annotations

from collections import deque
from typing import Callable, Deque, Dict, List, Optional, Tuple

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


class FanCurveCanvas(Gtk.DrawingArea):
    """Interactive AMD Black & Red 5-point draggable GPU Fan Curve graph (Hotspot °C vs Fan %)."""

    def __init__(
        self,
        on_points_changed: Optional[Callable[[List[Tuple[int, int]]], None]] = None,
    ) -> None:
        super().__init__()
        self.set_content_height(250)
        self.set_hexpand(True)
        self.temp_min = 25
        self.temp_max = 100
        self.speed_min = 15
        self.speed_max = 100
        self.points: List[Tuple[int, int]] = [
            (35, 25),
            (55, 40),
            (70, 58),
            (82, 78),
            (92, 100),
        ]
        self.live_temp_c: Optional[float] = None
        self.live_pwm_pct: Optional[int] = None
        self._drag_idx: Optional[int] = None
        self._drag_origin: Tuple[float, float] = (0.0, 0.0)
        self._on_points_changed = on_points_changed

        self.set_draw_func(self._on_draw)

        drag = Gtk.GestureDrag.new()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.add_controller(drag)

    def set_ranges(self, t_min: int, t_max: int, s_min: int, s_max: int) -> None:
        self.temp_min = t_min
        self.temp_max = t_max
        self.speed_min = s_min
        self.speed_max = s_max
        self.queue_draw()

    def set_points(self, pts: List[Tuple[int, int]]) -> None:
        self.points = list(pts)
        self.queue_draw()

    def set_live_state(self, temp_c: Optional[float], pwm_pct: Optional[int]) -> None:
        self.live_temp_c = temp_c
        self.live_pwm_pct = pwm_pct
        self.queue_draw()

    def _plot_rect(self) -> Tuple[float, float, float, float]:
        w = max(200, self.get_width())
        h = max(160, self.get_height())
        pad_l, pad_r, pad_t, pad_b = 48.0, 20.0, 24.0, 32.0
        return pad_l, pad_t, max(10.0, w - pad_l - pad_r), max(10.0, h - pad_t - pad_b)

    def _val_to_xy(self, temp_c: float, speed_pct: float) -> Tuple[float, float]:
        pl, pt, pw, ph = self._plot_rect()
        tx = (temp_c - 20.0) / 85.0  # Display 20°C..105°C on X axis
        sy = speed_pct / 100.0       # Display 0%..100% on Y axis
        return pl + tx * pw, pt + (1.0 - sy) * ph

    def _xy_to_val(self, x: float, y: float) -> Tuple[int, int]:
        pl, pt, pw, ph = self._plot_rect()
        tx = (x - pl) / pw
        sy = 1.0 - (y - pt) / ph
        temp = int(round(20.0 + tx * 85.0))
        speed = int(round(sy * 100.0))
        return temp, speed

    def _on_drag_begin(self, _gesture, start_x: float, start_y: float) -> None:
        self._drag_origin = (start_x, start_y)
        best_idx = None
        best_dist = 22.0
        for idx, (t, s) in enumerate(self.points):
            px, py = self._val_to_xy(t, s)
            dist = ((px - start_x) ** 2 + (py - start_y) ** 2) ** 0.5
            if dist < best_dist:
                best_dist = dist
                best_idx = idx
        self._drag_idx = best_idx

    def _on_drag_update(self, _gesture, offset_x: float, offset_y: float) -> None:
        if self._drag_idx is None:
            return
        idx = self._drag_idx
        cur_x = self._drag_origin[0] + offset_x
        cur_y = self._drag_origin[1] + offset_y
        t, s = self._xy_to_val(cur_x, cur_y)

        lo_t = self.points[idx - 1][0] if idx > 0 else self.temp_min
        hi_t = self.points[idx + 1][0] if idx + 1 < len(self.points) else self.temp_max
        lo_s = self.points[idx - 1][1] if idx > 0 else self.speed_min
        hi_s = self.points[idx + 1][1] if idx + 1 < len(self.points) else self.speed_max

        t = max(lo_t, min(hi_t, t))
        s = max(lo_s, min(hi_s, s))
        self.points[idx] = (t, s)
        self.queue_draw()
        if self._on_points_changed:
            self._on_points_changed(list(self.points))

    def _on_drag_end(self, *_args) -> None:
        self._drag_idx = None

    def _on_draw(self, _area: Gtk.DrawingArea, cr, width: int, height: int) -> None:
        # Dark obsidian canvas
        cr.set_source_rgb(0.055, 0.055, 0.075)
        cr.rectangle(0, 0, width, height)
        cr.fill()

        pl, pt, pw, ph = self._plot_rect()
        cr.select_font_face("monospace", 0, 0)
        cr.set_font_size(10.5)

        # Horizontal grid (0%..100%)
        cr.set_line_width(1.0)
        for pct in (0, 20, 40, 60, 80, 100):
            _, y = self._val_to_xy(20, pct)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.08)
            cr.move_to(pl, y)
            cr.line_to(pl + pw, y)
            cr.stroke()
            cr.set_source_rgba(0.62, 0.65, 0.72, 0.9)
            cr.move_to(8, y + 3.5)
            cr.show_text(f"{pct:3d}%")

        # Vertical grid (20°C..100°C)
        for deg in (20, 35, 50, 65, 80, 95, 105):
            x, _ = self._val_to_xy(deg, 0)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.07)
            cr.move_to(x, pt)
            cr.line_to(x, pt + ph)
            cr.stroke()
            cr.set_source_rgba(0.62, 0.65, 0.72, 0.9)
            cr.move_to(x - 13, pt + ph + 16)
            cr.show_text(f"{deg}°C")

        if not self.points:
            return

        # Shaded red gradient fill beneath fan curve
        coords = [self._val_to_xy(t, s) for t, s in self.points]
        x_end, y_end = self._val_to_xy(105, self.points[-1][1])
        x_start, y_start = self._val_to_xy(20, self.points[0][1])

        cr.set_source_rgba(0.93, 0.11, 0.14, 0.14)
        cr.move_to(x_start, pt + ph)
        cr.line_to(x_start, y_start)
        for px, py in coords:
            cr.line_to(px, py)
        cr.line_to(x_end, y_end)
        cr.line_to(x_end, pt + ph)
        cr.close_path()
        cr.fill()

        # Crimson fan curve line
        cr.set_source_rgb(0.93, 0.11, 0.14)
        cr.set_line_width(2.5)
        cr.move_to(x_start, y_start)
        for px, py in coords:
            cr.line_to(px, py)
        cr.line_to(x_end, y_end)
        cr.stroke()

        # Live GPU Junction / Fan PWM crosshair marker
        if self.live_temp_c is not None and self.live_pwm_pct is not None:
            lx, ly = self._val_to_xy(
                max(20.0, min(105.0, self.live_temp_c)),
                max(0.0, min(100.0, float(self.live_pwm_pct))),
            )
            cr.set_source_rgba(0.22, 0.74, 0.97, 0.35)
            cr.set_line_width(1.2)
            cr.move_to(lx, pt)
            cr.line_to(lx, pt + ph)
            cr.stroke()
            cr.set_source_rgb(0.22, 0.74, 0.97)
            cr.arc(lx, ly, 5.0, 0, 6.28318)
            cr.fill()

        # Draggable control nodes
        for idx, ((t, s), (px, py)) in enumerate(zip(self.points, coords)):
            active = idx == self._drag_idx
            # Outer glow
            cr.set_source_rgba(0.93, 0.11, 0.14, 0.40 if active else 0.22)
            cr.arc(px, py, 11.0 if active else 8.5, 0, 6.28318)
            cr.fill()
            # Node circle
            cr.set_source_rgb(1.0, 1.0, 1.0)
            cr.arc(px, py, 5.5, 0, 6.28318)
            cr.fill()
            cr.set_source_rgb(0.93, 0.11, 0.14)
            cr.set_line_width(2.2)
            cr.arc(px, py, 5.5, 0, 6.28318)
            cr.stroke()
            # Label above point
            cr.set_source_rgb(0.95, 0.96, 0.98)
            cr.move_to(px - 22, max(14, py - 11))
            cr.show_text(f"{t}°/{s}%")

