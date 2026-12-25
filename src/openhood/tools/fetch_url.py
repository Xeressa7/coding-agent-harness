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
import zlib
from dataclasses import dataclass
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


@dataclass(frozen=True)
class Download:
    """One fetched response: the raw body (cut at `limit` bytes) and how it arrived."""

    url: str
    status: int
    kind: str  # content type without parameters, "" when the server sent none
    body: bytes
    encoding: str | None
    clipped: bool
    limit: int

    @property
    def size(self) -> int:
        return len(self.body)

    @property
    def text(self) -> str:
        return self.body.decode(self.encoding or "utf-8", errors="replace")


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
        got = await self.download(params.url)
        text = got.text
        if "html" in got.kind:
            text = html_to_text(text)
        cut = len(text) > params.max_chars
        body = text[: params.max_chars]
        header = f"URL: {got.url}\nStatus: {got.status} · {got.kind or '?'} · {got.size} bytes"
        note = f"\n\n… (+{len(text) - params.max_chars} characters cut)" if cut else ""
        if got.clipped:
            note += f"\n\n… (download stopped after {got.limit:,} bytes)"
        if got.status >= 400:
            raise ToolError(f"{header}\n\n{body}{note}")
        return ToolOutput(
            f"{header}\n\n{body}{note}",
            summary=f"{got.status} · {len(body)} karakter"
            + (" (kesildi)" if cut or got.clipped else ""),
            details={
                "status": got.status,
                "content_type": got.kind or "?",
                "bytes": got.size,
                "chars": len(body),
                "truncated": cut or got.clipped,
            },
        )

    async def download(self, url: str, max_bytes: int = _MAX_BYTES) -> "Download":
        """GET `url` with every guard of the tool (public addresses only, pinned connection,
        hand-followed redirects, text only, size cap). Raises ToolError."""
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ToolError(f"{url}: only http/https URLs can be fetched.")
        origin = url
        try:
            # trust_env=False: no proxy from the environment (it would reach internal hosts).
            async with httpx.AsyncClient(
                transport=self._transport, timeout=20, follow_redirects=False, trust_env=False
            ) as http:
                for _ in range(_MAX_REDIRECTS + 1):
                    target, headers, extensions = await self._pinned_request(url)
                    headers["User-Agent"] = "openhood/0.1"
                    async with http.stream(
                        "GET", target, headers=headers, extensions=extensions
                    ) as response:
                        location = response.headers.get("location")
                        if response.is_redirect and location:
                            # Followed by hand: every hop is checked, not only the first URL.
                            url = str(httpx.URL(url).join(location))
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
                        content_encoding = (
                            response.headers.get("content-encoding", "").strip().lower()
                        )
                        decoder, codec = _decoder(content_encoding, url)
                        if response.is_stream_consumed:
                            # A pre-read response (test doubles, cached bodies): httpx has already
                            # decoded it, so only the clip applies here.
                            body = response.content
                            clipped = len(body) > max_bytes
                            raw = bytearray(body[:max_bytes])
                        else:
                            raw = bytearray()
                            clipped = False
                            async for chunk in response.aiter_raw():  # stop early: no huge body
                                if decoder is None:
                                    raw += chunk
                                else:
                                    room = max_bytes + 1 - len(raw)
                                    if room <= 0:
                                        clipped = True
                                        break
                                    try:
                                        raw += decoder.decompress(chunk, room)
                                    except zlib.error as e:
                                        raise ToolError(
                                            f"{url}: could not decode the {codec} body ({e})."
                                        ) from e
                                if len(raw) > max_bytes:
                                    del raw[max_bytes:]
                                    clipped = True
                                    break
                            if decoder is not None and not clipped:
                                try:
                                    tail = decoder.flush()
                                except zlib.error as e:
                                    raise ToolError(
                                        f"{url}: could not decode the {codec} body ({e})."
                                    ) from e
                                if len(raw) + len(tail) > max_bytes:
                                    raw += tail[: max_bytes - len(raw)]
                                    clipped = True
                                else:
                                    raw += tail
                                if not decoder.complete:
                                    raise ToolError(
                                        f"{url}: could not decode the {codec} body "
                                        "(truncated or corrupt stream)."
                                    )
                        status = response.status_code
                        final_url, encoding = httpx.URL(url), response.encoding
                        break
                else:
                    raise ToolError(f"{origin}: more than {_MAX_REDIRECTS} redirects, giving up.")
        except httpx.HTTPError as e:
            raise ToolError(f"{origin}: download failed ({type(e).__name__}: {e}).") from e
        if not kind and b"\x00" in raw[:8192]:
            raise ToolError(f"{origin}: the response is binary, not text.")
        return Download(str(final_url), status, kind, bytes(raw), encoding, clipped, max_bytes)

    async def _pinned_request(self, url: str) -> tuple[str, dict[str, str], dict[str, str]]:
        """(URL to connect to, headers, request extensions) for one hop.

        The host is resolved once, every address must be public, and the connection goes to
        that address: the check and the connection cannot see different DNS answers
        (rebinding). Host header and TLS SNI/certificate check keep the real host name.
        Tests inject a transport and skip the lookup (no DNS, no real network)."""
        if self._transport is not None:
            return url, {}, {}
        parsed = httpx.URL(url)
        host = parsed.raw_host.decode("ascii")  # IDN names as punycode: Host and SNI are ASCII
        address = await asyncio.to_thread(_public_address, host, parsed.port or _port(parsed))
        if isinstance(address, _Blocked):
            raise ToolError(
                f"{url}: {host} {address.reason}; fetch_url reads public web pages only."
            )
        authority = host if parsed.port is None else f"{host}:{parsed.port}"
        if ":" in host:
            authority = f"[{host}]" + ("" if parsed.port is None else f":{parsed.port}")
        pinned = parsed.copy_with(host=address)
        extensions = {"sni_hostname": host} if parsed.scheme == "https" else {}
        return str(pinned), {"Host": authority}, extensions


class _Blocked:
    def __init__(self, reason: str) -> None:
        self.reason = reason


def _port(url: httpx.URL) -> int:
    return 443 if url.scheme == "https" else 80


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_6TO4 = ipaddress.ip_network("2002::/16")


def _embedded_ipv4(address: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address an IPv6 one carries: ::ffff:a.b.c.d, NAT64 (64:ff9b::/96), 6to4."""
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address in _NAT64:
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    if address in _6TO4:
        return ipaddress.IPv4Address((int(address) >> 80) & 0xFFFFFFFF)
    return None


def _non_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Not a globally routable unicast address: private, loopback, link-local, CGNAT
    (100.64.0.0/10, Tailscale), reserved, multicast, unspecified."""
    if isinstance(address, ipaddress.IPv6Address):
        embedded = _embedded_ipv4(address)
        if embedded is not None:
            return _non_public(embedded)
    return not address.is_global or address.is_multicast or address.is_unspecified


def _public_address(host: str, port: int) -> str | _Blocked:
    """The address to connect to; a _Blocked when `host` does not resolve or any address it
    resolves to is non-public."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return _Blocked("could not be resolved")
    chosen: str | None = None
    for info in infos:
        try:
            address = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        except ValueError:
            continue
        if _non_public(address):
            return _Blocked(f"resolves to a non-public address ({address})")
        chosen = chosen or str(address)
    return chosen if chosen is not None else _Blocked("could not be resolved")


class _ContentDecoder:
    """Streaming decoder bounded by the caller's output limit.

    Gzip bodies may concatenate several members; every member is decompressed into the same
    output budget. `complete` is true only when at least one stream ended cleanly and no member
    is still open, so a truncated body cannot pass as a finished download.
    """

    def __init__(self, codec: str) -> None:
        self._gzip = codec in {"gzip", "x-gzip"}
        self._wbits = 16 + zlib.MAX_WBITS if self._gzip else zlib.MAX_WBITS
        self._decoder = zlib.decompressobj(self._wbits)
        self._saw_member = False

    def decompress(self, chunk: bytes, limit: int) -> bytes:
        out = bytearray()
        data = chunk
        while data and len(out) < limit:
            if self._decoder is None:
                self._decoder = zlib.decompressobj(self._wbits)
            room = limit - len(out)
            out += self._decoder.decompress(data, room)
            if self._decoder.eof:
                self._saw_member = True
                data = self._decoder.unused_data
                self._decoder = None
                if not self._gzip:
                    break  # a single zlib stream: trailing bytes are not another member
            elif self._decoder.unconsumed_tail:
                data = self._decoder.unconsumed_tail
            else:
                break
        return bytes(out)

    @property
    def complete(self) -> bool:
        return self._saw_member and self._decoder is None

    def flush(self) -> bytes:
        if self._decoder is None:
            return b""
        return self._decoder.flush()


def _decoder(content_encoding: str, url: str) -> tuple[_ContentDecoder | None, str]:
    """A streaming decoder for the response's content encoding; None for identity.

    Unknown encodings (brotli, zstd, a stack of encodings) are refused explicitly: the download
    bound must apply to the decoded bytes, so silently passing compressed bytes through (or
    letting httpx expand them without a limit) is not an option."""
    encodings = [e.strip() for e in content_encoding.split(",") if e.strip()]
    encodings = [e for e in encodings if e != "identity"]
    if not encodings:
        return None, ""
    if len(encodings) > 1 or encodings[0] not in {"gzip", "x-gzip", "deflate"}:
        raise ToolError(f"{url}: unsupported content encoding '{content_encoding}'.")
    codec = encodings[0]
    return _ContentDecoder(codec), codec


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
