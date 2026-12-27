"""Finding a helper program (rg, git, bash, claude, ctx) on PATH.

On Windows `shutil.which` looks in the current folder first. That folder is the project, so a file
the agent wrote there (`rg.cmd`) would run without anybody being asked. Only absolute PATH
entries count here."""

import os
import shutil


def find_program(name: str, path: str | None = None) -> str | None:
    """The program's full path; `path`: folders to search instead of PATH."""
    folders = (os.environ.get("PATH", os.defpath) if path is None else path).split(os.pathsep)
    for folder in folders:
        folder = folder.strip('"')
        if not os.path.isabs(folder):
            continue
        # A name with a folder is looked up there and nowhere else.
        if found := shutil.which(os.path.join(folder, name)):
            return found
    return None
