"""python -m openhood."""

import os
import sys

# `python -m` puts the current folder first on the import path. That is the project: a `json.py`
# there must not run. It stays when openhood itself is started from its own source folder.
_source = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if not sys.flags.safe_path and os.path.abspath(sys.path[0]) == os.getcwd() != _source:
    del sys.path[0]

from openhood.cli.app import main  # noqa: E402

if __name__ == "__main__":
    main()
