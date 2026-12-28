#!/usr/bin/env python3
"""Application entrypoint for RadeonForge."""

from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw

from . import __app_id__
from .ui.window import RadeonForgeWindow


class RadeonForgeApp(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=__app_id__)
        self.connect("activate", self._on_activate)

    def _on_activate(self, app: Adw.Application) -> None:
        style_mgr = Adw.StyleManager.get_default()
        style_mgr.set_color_scheme(Adw.ColorScheme.FORCE_DARK)
        win = self.props.active_window
        if not win:
            win = RadeonForgeWindow(app)
        win.present()


def main() -> int:
    app = RadeonForgeApp()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
