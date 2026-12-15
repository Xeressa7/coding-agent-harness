"""PyInstaller entry of the desktop shell's sidecar: runs `openhood sidecar` with the arguments the
Electron shell passes (host, port, token, --watch-parent, ...).

It is a console program on purpose: the shell talks to it through pipes (it watches its stdin to
know when the shell is gone), and a windowed program has no stdin. The shell starts it hidden, so
no console window shows."""

import sys

sys.argv = ["openhood", "sidecar", *sys.argv[1:]]

from openhood.cli.app import main  # noqa: E402

main()
