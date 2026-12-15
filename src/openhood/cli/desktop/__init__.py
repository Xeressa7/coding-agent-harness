"""The desktop app: a multi-pane AI coding workspace on top of the same event stream.

`viewmodel` and `runner` are plain Python (no Qt) and are tested without a display; `window` is
the only module that imports PySide6 (lazily, inside functions)."""
