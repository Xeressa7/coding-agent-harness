"""fetch_url: bir web sayfasını indirir ve okunur metne çevirir.

Yalnız http/https. HTML'den script/stil atılır, etiketler kaldırılır, boşluklar
sadeleşir. Diğer araçlardan farklı olarak bir üst sınır vardır: bir sayfa
megabaytlarca olabilir ve bu araç belleği korumak zorunda; kesildiyse sonuç
bunu açıkça söyler. Ağ isteği dışarıya veri taşıyabileceği için izin katmanı
her çağrıyı sorar.
"""

import asyncio
import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urlparse

import httpx
from pydantic import Field

from openhood.tools.base import StrictParams, Tool, ToolError, ToolOutput, short

_DEFAULT_CHARS = 20_000
_MAX_CHARS = 100_000
_MAX_BYTES = 2_000_000  # indirme sınırı: HTML çok büyük olsa da metni bundan çıkarılır
_MAX_REDIRECTS = 5


class FetchUrlParams(StrictParams):
    url: str = Field(description="An http or https URL")
    max_chars: int = Field(
        default=_DEFAULT_CHARS,
        ge=500,
        le=_MAX_CHARS,
        description="Maximum number of characters to return",
    )


class FetchUrl(Tool[FetchUrlParams]):
    name = "fetch_url"
    description = (
        "Downloads a web page and returns it as readable text (HTML tags stripped). "
        "Use it to look up documentation, release notes or error messages."
    )
    params_model = FetchUrlParams
    category = "network"

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        # Testler ağa çıkmadan sahte bir taşıyıcı verir.
        self._transport = transport

    def describe(self, params: FetchUrlParams) -> str:
        return short(params.url, 70)

    async def run(self, params: FetchUrlParams) -> ToolOutput:
        parsed = urlparse(params.url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ToolError(f"{params.url}: only http/https URLs can be fetched.")
        url = params.url
        try:
            async with httpx.AsyncClient(
                transport=self._transport, timeout=20, follow_redirects=False
            ) as http:
                for _ in range(_MAX_REDIRECTS + 1):
                    await self._refuse_non_public(url)
                    async with http.stream(
                        "GET", url, headers={"User-Agent": "openhood/0.1"}
                    ) as response:
                        location = response.headers.get("location")
                        if response.is_redirect and location:
                            # Followed by hand: every hop is checked, not only the first URL.
                            url = str(response.url.join(location))
                            continue
                        kind = (
                            response.headers.get("content-type", "").split(";")[0].strip().lower()
                        )
                        if kind and not _is_text(kind):
                            raise ToolError(
                                f"{url}: {kind} is not text (status {response.status_code}); "
                                "fetch_url reads web pages, JSON, XML and other text only. "
                                "Download files with bash (curl -o) instead."
                            )
                        raw = bytearray()
                        clipped = False
                        async for chunk in response.aiter_bytes():  # stop early: no huge body
                            raw += chunk
                            if len(raw) > _MAX_BYTES:
                                del raw[_MAX_BYTES:]
                                clipped = True
                                break
                        status = response.status_code
                        final_url, encoding = response.url, response.encoding
                        break
                else:
                    raise ToolError(
                        f"{params.url}: more than {_MAX_REDIRECTS} redirects, giving up."
                    )
        except httpx.HTTPError as e:
            raise ToolError(f"{params.url}: download failed ({type(e).__name__}: {e}).") from e
        if not kind and b"\x00" in raw[:8192]:
            raise ToolError(f"{params.url}: the response is binary, not text.")
        text = bytes(raw).decode(encoding or "utf-8", errors="replace")
        if "html" in kind:
            text = html_to_text(text)
        cut = len(text) > params.max_chars
        body = text[: params.max_chars]
        header = f"URL: {final_url}\nStatus: {status} · {kind or '?'} · {len(raw)} bytes"
        note = f"\n\n… (+{len(text) - params.max_chars} characters cut)" if cut else ""
        if clipped:
            note += f"\n\n… (download stopped after {_MAX_BYTES:,} bytes)"
        if status >= 400:
            raise ToolError(f"{header}\n\n{body}{note}")
        return ToolOutput(
            f"{header}\n\n{body}{note}",
            summary=f"{status} · {len(body)} karakter" + (" (kesildi)" if cut or clipped else ""),
            details={
                "status": status,
                "content_type": kind or "?",
                "bytes": len(raw),
                "chars": len(body),
                "truncated": cut or clipped,
            },
        )

    async def _refuse_non_public(self, url: str) -> None:
        """Refuses a URL whose host resolves to a private, loopback or link-local address.

        Without this, the model could reach the user's own services (localhost admin
        panels, cloud metadata at 169.254.169.254) through fetch_url. Tests inject a
        transport and skip the lookup (no DNS, no real network); a DNS failure is left
        to the request itself so the tool reports the real download error.
        """
        if self._transport is not None:
            return
        host = urlparse(url).hostname or ""
        blocked = await asyncio.to_thread(_blocked_address, host)
        if blocked:
            raise ToolError(
                f"{url}: {host} resolves to a non-public address ({blocked}); "
                "fetch_url reads public web pages only."
            )


def _blocked_address(host: str) -> str | None:
    """The first non-public IP `host` resolves to; None when it is public (or does not resolve)."""
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return None
    for info in infos:
        try:
            address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
        ):
            return str(address)
    return None


def _is_text(kind: str) -> bool:
    """A content type whose body is text: text/*, JSON, XML, JavaScript and `+json`/`+xml` types."""
    return (
        kind.startswith("text/")
        or kind.endswith(("+json", "+xml", "/json", "/xml"))
        or kind
        in {
            "application/javascript",
            "application/x-javascript",
            "application/ecmascript",
            "application/x-www-form-urlencoded",
            "application/yaml",
            "application/x-yaml",
            "application/toml",
            "application/x-sh",
            "application/xhtml+xml",
        }
    )


class _TextExtractor(HTMLParser):
    """Visible text, one line per block element; <pre> keeps its line breaks and indentation."""

    _SKIP = {"script", "style", "noscript", "svg", "template"}
    _BREAK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "pre", "section"}
    # Tags that may appear inside <head>; the first other tag proves a head was never closed.
    _HEAD = {"head", "title", "meta", "link", "base", "style", "script", "noscript", "template"}

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self._cur: list[tuple[str, bool]] = []  # (text, preformatted) of the line being built
        self._skipping = 0
        self._pre = 0
        self._in_head = False

    def _flush(self) -> None:
        if not self._cur:
            return
        raw = any(pre for _, pre in self._cur)
        if raw:
            line = "".join(text if pre else " ".join(text.split()) for text, pre in self._cur)
            self.lines.append(line.rstrip())
        else:
            line = " ".join(" ".join(text for text, _ in self._cur).split())
            if line:
                self.lines.append(line)
        self._cur = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "head":
            self._in_head = True
        elif self._in_head and tag not in self._HEAD:
            self._in_head = False  # `<head>` without `</head>`: the body started
            self._skipping = 0
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAK:
            self._flush()
            if tag == "pre":
                self._pre += 1

    def handle_endtag(self, tag: str) -> None:
        if tag == "head":
            self._in_head = False
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1
        elif tag in self._BREAK:
            self._flush()
            if tag == "pre" and self._pre:
                self._pre -= 1

    def handle_data(self, data: str) -> None:
        if self._skipping or self._in_head:
            return
        if not self._pre:
            self._cur.append((data, False))
            return
        pieces = data.split("\n")
        for index, piece in enumerate(pieces):
            if index:
                self._flush_pre_line()
            if piece:
                self._cur.append((piece, True))

    def _flush_pre_line(self) -> None:
        """A newline inside <pre>: the line is kept even when empty."""
        self.lines.append("".join(text for text, _ in self._cur).rstrip())
        self._cur = []

    def close(self) -> None:
        super().close()
        self._flush()


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    # A run of blank lines (only <pre> can leave them) collapses to one.
    out: list[str] = []
    for line in parser.lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip("\n")
