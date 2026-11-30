"""delete_file: çalışma dizinindeki bir dosyayı siler.

Yalnız dosya siler, klasör silmez: geri alınamaz bir işin kapsamı küçük kalsın.
İzin katmanı her silmeyi sorar.
"""

from pathlib import Path

from pydantic import BaseModel, Field

from openhood.tools.base import Tool, ToolError, ToolOutput, resolve_inside
from openhood.tools.hints import missing_path


class DeleteFileParams(BaseModel):
    path: str = Field(description="Path of the file to delete, relative to the working directory")


class DeleteFile(Tool[DeleteFileParams]):
    name = "delete_file"
    description = "Deletes a file (not a folder). Cannot be undone."
    params_model = DeleteFileParams
    category = "write"

    def __init__(self, root: Path) -> None:
        self._root = root.resolve()

    def describe(self, params: DeleteFileParams) -> str:
        return params.path

    async def run(self, params: DeleteFileParams) -> ToolOutput:
        path = resolve_inside(self._root, params.path)
        if path.is_dir():
            raise ToolError(f"{params.path}: bir klasör; delete_file yalnız dosya siler.")
        if not path.is_file():
            raise ToolError(missing_path(self._root, params.path))
        size = path.stat().st_size
        path.unlink()
        return ToolOutput(
            f"{params.path}: silindi.",
            summary=f"silindi · {size} bayt",
            details={"path": params.path, "bytes": size},
        )
