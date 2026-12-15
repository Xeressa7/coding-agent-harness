"""The desktop app: a multi-pane AI coding workspace on top of the same event stream.

`viewmodel` and `runner` are plain Python (no Qt) and are tested without a display; the
window, the pages and the widgets import PySide6 at the top level (the `desktop` extra)."""
