#!/usr/bin/env python3
"""Application entrypoint for RadeonForge."""

from __future__ import annotations

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk

from . import __app_id__
from .ui.window import RadeonForgeWindow


def _register_icon_theme() -> None:
    """Ensure the bundled RF icon is found whether running from source or /usr/lib."""
    display = Gdk.Display.get_default()
    if display is None:
        return
    theme = Gtk.IconTheme.get_for_display(display)
    project_root = Path(__file__).resolve().parent.parent
    for candidate in (
        project_root / "assets" / "icons",
        Path("/usr/share/icons"),
    ):
        if candidate.is_dir():
            theme.add_search_path(str(candidate))
    Gtk.Window.set_default_icon_name("org.cachyos.RadeonForge")


class RadeonForgeApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=__app_id__)
        self.connect("activate", self._on_activate)

    def _on_activate(self, app: Adw.Application) -> None:
        style_mgr = Adw.StyleManager.get_default()
        style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        _register_icon_theme()
        win = self.props.active_window
        if not win:
            win = RadeonForgeWindow(app)
        win.present()


def main() -> int:
    app = RadeonForgeApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
