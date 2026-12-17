"""Secret files: atomic 0600 writes, corrupt files are never overwritten, token refresh race."""

import asyncio
import json
import os
import time
import urllib.parse
from pathlib import Path
from typing import Any

import httpx
import pytest

from openhood.llm import chatgpt_auth
from openhood.llm.base import LLMError
from openhood.llm.chatgpt_auth import AuthError, ChatGPTTokens, Credentials, save_credentials
from openhood.llm.credentials import CredentialsError, load_keys, remove_key, save_key

pytestmark = pytest.mark.anyio

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows has no POSIX file modes")


# --- auth.json ------------------------------------------------------------------------------


@posix_only
def test_key_file_and_new_folder_are_private_and_no_temp_file_is_left(tmp_path: Path) -> None:
    path = tmp_path / "fresh" / "auth.json"
    save_key("A_KEY", "secret", path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["auth.json"]


@posix_only
def test_a_wide_existing_folder_is_tightened_on_the_next_write(tmp_path: Path) -> None:
    folder = tmp_path / "openhood"
    folder.mkdir()
    folder.chmod(0o755)  # an install made before the folder was created private
    path = folder / "auth.json"
    save_key("A_KEY", "secret", path)
    assert folder.stat().st_mode & 0o777 == 0o700
    assert path.stat().st_mode & 0o777 == 0o600


@posix_only
def test_the_file_is_never_world_readable_even_while_being_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modes: list[int] = []
    real_replace = os.replace

    def spy(source: str | os.PathLike[str], target: str | os.PathLike[str]) -> None:
        modes.append(Path(source).stat().st_mode & 0o777)  # the temp file, just before the swap
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", spy)
    path = tmp_path / "auth.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o644)
    save_key("A_KEY", "secret", path)
    assert modes == [0o600] and path.stat().st_mode & 0o777 == 0o600


def test_a_corrupt_key_file_refuses_writes_and_keeps_its_content(tmp_path: Path) -> None:
    path = tmp_path / "auth.json"
    path.write_text('{"OTHER_KEY": "keep"', encoding="utf-8")  # truncated JSON
    with pytest.raises(CredentialsError):
        save_key("A_KEY", "new", path)
    with pytest.raises(CredentialsError):
        remove_key("OTHER_KEY", path)
    assert path.read_text(encoding="utf-8") == '{"OTHER_KEY": "keep"'
    assert load_keys(path) == {}  # reading stays forgiving


def test_other_entries_survive_a_save_and_a_remove(tmp_path: Path) -> None:
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"A": "1", "note": {"x": 1}}), encoding="utf-8")
    save_key("B", "2", path)
    assert remove_key("A", path) is True
    assert json.loads(path.read_text(encoding="utf-8")) == {"B": "2", "note": {"x": 1}}
    assert remove_key("missing", path) is False


def test_credentials_error_is_an_llm_error() -> None:
    assert issubclass(CredentialsError, LLMError)


# --- chatgpt.json ---------------------------------------------------------------------------


@posix_only
def test_chatgpt_credentials_are_written_atomically_and_privately(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "chatgpt.json"
    save_credentials(Credentials(host_id="h", access_token="AT"), path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["chatgpt.json"]


def valid_credentials(**changes: object) -> Credentials:
    base = Credentials(
        host_id="h",
        client_id="cid",
        access_token="old",
        refresh_token="R0",
        expires_at=time.time() - 10,
        scopes=[chatgpt_auth.PLAN_SCOPE],
    )
    return base.model_copy(update=changes)


def rotating_server(calls: list[str]) -> httpx.AsyncClient:
    """Token endpoint that, like OpenAI, accepts each refresh token only once."""
    state: dict[str, Any] = {"valid": "R0", "n": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        form = dict(urllib.parse.parse_qsl(request.content.decode()))
        calls.append(form["refresh_token"])
        await asyncio.sleep(0.02)
        if form["refresh_token"] != state["valid"]:
            return httpx.Response(400, json={"error": "invalid_grant"})
        state["n"] += 1
        state["valid"] = f"R{state['n']}"
        return httpx.Response(
            200,
            json={
                "access_token": f"A{state['n']}",
                "refresh_token": state["valid"],
                "expires_in": 3600,
                "scope": chatgpt_auth.PLAN_SCOPE,
            },
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_concurrent_calls_refresh_once(tmp_path: Path) -> None:
    path = tmp_path / "chatgpt.json"
    save_credentials(valid_credentials(), path)
    calls: list[str] = []
    tokens = ChatGPTTokens(rotating_server(calls), path)
    assert await asyncio.gather(tokens.access_token(), tokens.access_token()) == ["A1", "A1"]
    assert calls == ["R0"]


async def test_separate_instances_share_the_file_lock(tmp_path: Path) -> None:
    path = tmp_path / "chatgpt.json"
    save_credentials(valid_credentials(), path)
    calls: list[str] = []
    http = rotating_server(calls)
    first, second = ChatGPTTokens(http, path), ChatGPTTokens(http, path)
    assert await asyncio.gather(first.access_token(), second.access_token()) == ["A1", "A1"]
    assert calls == ["R0"]


async def test_a_valid_token_needs_no_lock_or_request(tmp_path: Path) -> None:
    path = tmp_path / "chatgpt.json"
    save_credentials(valid_credentials(expires_at=time.time() + 3600), path)
    calls: list[str] = []
    assert await ChatGPTTokens(rotating_server(calls), path).access_token() == "old"
    assert calls == []


async def test_a_corrupt_login_file_is_an_auth_error(tmp_path: Path) -> None:
    path = tmp_path / "chatgpt.json"
    path.write_text("{bad", encoding="utf-8")
    with pytest.raises(AuthError, match="openhood login"):
        await ChatGPTTokens(rotating_server([]), path).access_token()


async def test_auth_errors_are_llm_errors_and_only_transient_ones_retry(tmp_path: Path) -> None:
    path = tmp_path / "chatgpt.json"
    save_credentials(valid_credentials(), path)

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("dns", request=request)

    with pytest.raises(AuthError) as offline:
        await ChatGPTTokens(
            httpx.AsyncClient(transport=httpx.MockTransport(refuse)), path
        ).access_token()
    assert isinstance(offline.value, LLMError) and offline.value.retryable

    def server_down(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    with pytest.raises(AuthError) as down:
        await ChatGPTTokens(
            httpx.AsyncClient(transport=httpx.MockTransport(server_down)), path
        ).access_token()
    assert down.value.retryable

    def rejected(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "invalid_grant"})

    with pytest.raises(AuthError) as revoked:
        await ChatGPTTokens(
            httpx.AsyncClient(transport=httpx.MockTransport(rejected)), path
        ).access_token()
    assert not revoked.value.retryable
