"""delete_file: çalışma dizinindeki bir dosyayı siler.

Yalnız dosya siler, klasör silmez: geri alınamaz bir işin kapsamı küçük kalsın.
İzin katmanı her silmeyi sorar.
"""

from pathlib import Path

from pydantic import Field

from openhood.tools.base import StrictParams, Tool, ToolError, ToolOutput, resolve_inside
from openhood.tools.hints import missing_path


class DeleteFileParams(StrictParams):
    path: str = Field(description="Path of the file to delete, relative to the working directory")


class DeleteFile(Tool[DeleteFileParams]):
    name = "delete_file"
    description = (
        "Deletes a file (not a folder); a symbolic link is removed, not its target. "
        "Cannot be undone."
    )
    params_model = DeleteFileParams
    category = "write"

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def describe(self, params: DeleteFileParams) -> str:
        return params.path

    def precheck(self, params: DeleteFileParams) -> str | None:
        try:
            self._check(params)
        except ToolError as e:
            return str(e)
        return None

    def _check(self, params: DeleteFileParams) -> Path:
        """What must hold before anything is deleted; raises ToolError otherwise."""
        path = resolve_inside(self._root, params.path, follow_link=False)
        if path.is_symlink():
            return path
        if path.is_dir():
            raise ToolError(f"{params.path}: is a directory; delete_file removes files only.")
        if not path.is_file():
            raise ToolError(missing_path(self._root, params.path))
        return path

    async def run(self, params: DeleteFileParams) -> ToolOutput:
        path = self._check(params)
        if path.is_symlink():  # remove the link itself, never what it points to
            path.unlink()
            return ToolOutput(
                f"{params.path}: symbolic link deleted (its target was not touched).",
                summary="bağ silindi",
                details={"path": params.path, "bytes": 0, "symlink": True},
            )
        size = path.stat().st_size
        path.unlink()
        return ToolOutput(
            f"{params.path}: deleted.",
            summary=f"silindi · {size} bayt",
            details={"path": params.path, "bytes": size},
        )
