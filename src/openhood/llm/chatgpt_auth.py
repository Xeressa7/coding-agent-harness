"""ChatGPT ile giriş (Sign in with ChatGPT): OAuth 2.0 + PKCE.

Kullanıcı tarayıcıda ChatGPT hesabıyla girer; harness parolayı hiç görmez.
OpenAI karşılığında kısa ömürlü bir erişim belirteci (access token, 1 saat)
ve onu yenilemeye yarayan bir yenileme belirteci (refresh token) verir. Bu
belirteçlerle Responses API'ye, kullanımı kullanıcının ChatGPT planından
düşecek şekilde istek atılır.

Akış (developers.openai.com/siwc, "token sharing for open source"):
1. Hazırlık: kalıcı host ID, tek kullanımlık state/nonce ve PKCE çifti
2. Tarayıcı: authorize adresi açılır, kullanıcı girer ve izin verir
3. Geri dönüş: OpenAI tarayıcıyı 127.0.0.1'deki yerel dinleyiciye yollar
4. Takas: gelen kod, PKCE doğrulayıcısıyla belirteçlere çevrilir
5. Kontrol: ID token'ın imzası, yayıncısı, alıcısı ve nonce'u doğrulanır

Belirteçler kullanıcı klasöründe (~/.openhood/chatgpt.json) durur; repoya,
loga ve sohbete asla girmez.

Yenileme belirteci her kullanımda değişir (rotasyon): iki istek aynı anda yenilerse ikincisi
eskiyi kullanır ve reddedilir. Bu yüzden yenileme bir `asyncio.Lock` ve bir dosya kilidiyle
(aynı makinedeki öteki süreçler ya da `ChatGPTTokens` örnekleri için) sıraya girer ve kilit
içinde dosya yeniden okunur: bekleyen, öncekinin yenilediği belirteci doğrudan kullanır.
"""

import asyncio
import base64
import hashlib
import os
import secrets
import sys
import time
import uuid
import webbrowser
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx
import jwt
from pydantic import BaseModel, ValidationError

from openhood.llm.base import RETRYABLE_STATUS, LLMError, retry_after_from_headers
from openhood.llm.credentials import ensure_private_dir, write_private

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = f"{ISSUER}/api/accounts/authorize"
TOKEN_URL = f"{ISSUER}/api/accounts/oauth/token"
JWKS_URL = f"{ISSUER}/.well-known/jwks.json"
RESOURCE = "https://api.openai.com/v1"

# İlk ikisi kimlik; sonrakiler planla model kullanma izni.
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"

# İlk girişte kullanılan genel kimlik; OpenAI karşılığında bu kuruluma özel client_id verir.
DYNAMIC_CLIENT = "dynamic_agent_client"
APP_NAME = "coding-agent-harness"

CALLBACK_PORT = 1455
CALLBACK_PATH = "/auth/callback"
LOGIN_TIMEOUT_SECONDS = 300

DEFAULT_PATH = Path.home() / ".openhood" / "chatgpt.json"


class AuthError(LLMError):
    """Giriş ya da yenileme başarısız; mesaj kullanıcıya gösterilebilir.

    Bir LLMError'dır: model çağrısı sırasında (belirteç yenileme) fırlayınca çekirdek ve yeniden
    deneme katmanı onu başka hatalar gibi yakalar. Geçici olanlar (bağlantı, 429/5xx)
    `retryable`; geçersiz belirteç ve bozuk dosya değildir.
    `refused_code`: giriş takasında OpenAI'ın izni reddettiği durumda hata kodu (invalid_grant...);
    kullanıcıya gösterilen açıklama cli/copy.py'de kurulur."""

    def __init__(self, message: str, *, refused_code: str | None = None, **kwargs: Any) -> None:
        super().__init__(message, **kwargs)
        self.refused_code = refused_code


class Credentials(BaseModel):
    """Diske yazılan giriş bilgisi."""

    host_id: str
    client_id: str | None = None
    email: str | None = None
    id_token: str | None = None
    access_token: str | None = None
    refresh_token: str | None = None
    expires_at: float = 0.0
    scopes: list[str] = []


# --- Saklama ---------------------------------------------------------------


def load_credentials(path: Path = DEFAULT_PATH) -> Credentials:
    """Kayıtlı bilgiyi okur; yoksa bu bilgisayar için yeni bir host ID üretir.

    Dosya varsa ama okunamıyor ya da bozuksa AuthError (yeniden giriş gerekir)."""
    if path.exists():
        try:
            return Credentials.model_validate_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, ValidationError) as e:
            raise AuthError(
                f"Kayıtlı ChatGPT girişi ({path}) okunamıyor ya da bozuk · "
                "yeniden giriş: `/connect` ya da `openhood login`"
            ) from e
    # Host ID kişisel bilgi taşımaz: rastgele bir UUID, bu kurulumu tanıtır.
    return Credentials(host_id=f"urn:uuid:{uuid.uuid4()}")


def save_credentials(credentials: Credentials, path: Path = DEFAULT_PATH) -> None:
    """Atomik ve 0600 yazar (geçici dosya + os.replace; bkz. credentials.write_private)."""
    write_private(path, credentials.model_dump_json(indent=2))


# --- Hazırlık ve tarayıcı ----------------------------------------------------


def pkce_challenge(verifier: str) -> str:
    """PKCE: doğrulayıcının SHA-256 özeti, base64url, dolgusuz (RFC 7636)."""
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def authorize_url(
    credentials: Credentials, redirect_uri: str, state: str, nonce: str, challenge: str
) -> str:
    first_time = credentials.client_id is None
    params = {
        "client_id": DYNAMIC_CLIENT if first_time else credentials.client_id,
        "ext_agent_host_id": credentials.host_id,
        "response_type": "code",
        "redirect_uri": redirect_uri,
        "scope": SCOPES,
        "resource": RESOURCE,
        "state": state,
        "nonce": nonce,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
    }
    if first_time:
        params["agent_name_hint"] = APP_NAME
    elif credentials.id_token:
        params["id_token_hint"] = credentials.id_token
    if credentials.email:
        params["login_hint"] = credentials.email
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


# --- Geri dönüş --------------------------------------------------------------


def parse_callback(
    params: dict[str, str], expected_state: str, credentials: Credentials
) -> tuple[str, str]:
    """Tarayıcının getirdiği parametreleri denetler; (kod, client_id) döner."""
    if params.get("state") != expected_state:
        raise AuthError("Geri dönüşteki state eşleşmedi; giriş iptal edildi.")
    if "error" in params:
        reason = params.get("error_description") or params["error"]
        raise AuthError(f"Giriş reddedildi: {reason}")
    code = params.get("code")
    if not code:
        raise AuthError("Geri dönüşte yetkilendirme kodu yok.")

    returned = params.get("client_id")
    saved = credentials.client_id
    if saved is None:
        if not returned or returned == DYNAMIC_CLIENT:
            raise AuthError("İlk girişte OpenAI bu kuruluma client_id vermedi.")
        return code, returned
    if returned and returned != saved:
        raise AuthError("Geri dönen client_id kayıtlı olanla aynı değil; giriş reddedildi.")
    return code, saved


def wait_for_callback(server: HTTPServer, timeout: float = LOGIN_TIMEOUT_SECONDS) -> dict[str, str]:
    """Yerel dinleyicide, tarayıcı geri dönene kadar bekler."""
    received: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            url = urlsplit(self.path)
            if url.path != CALLBACK_PATH:
                self.send_error(404)
                return
            received.update(parse_qsl(url.query))
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            page = "<h2>Giriş tamamlandı.</h2><p>Bu sekmeyi kapatıp terminale dönebilirsiniz.</p>"
            self.wfile.write(page.encode("utf-8"))

        def log_message(self, format: str, *args: Any) -> None:
            pass  # Tarayıcı isteklerini terminale yazma; URL kod içerir.

    server.RequestHandlerClass = Handler
    server.timeout = 1
    deadline = time.monotonic() + timeout
    while not received and time.monotonic() < deadline:
        server.handle_request()
    if not received:
        raise AuthError("Tarayıcıdan geri dönüş gelmedi (zaman aşımı).")
    return received


def open_callback_server() -> HTTPServer:
    """127.0.0.1 üzerinde dinleyici açar; 1455 doluysa boş bir port seçer."""
    try:
        return HTTPServer(("127.0.0.1", CALLBACK_PORT), BaseHTTPRequestHandler)
    except OSError:
        return HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)


# --- Takas ve kontrol --------------------------------------------------------


def validate_id_token(id_token: str, key: Any, client_id: str, nonce: str) -> dict[str, Any]:
    """İmza, yayıncı, alıcı, süre ve nonce kontrolü; geçerse içindeki bilgileri döner."""
    try:
        claims: dict[str, Any] = jwt.decode(
            id_token, key, algorithms=["RS256"], audience=client_id, issuer=ISSUER
        )
    except jwt.InvalidTokenError as e:
        raise AuthError(f"ID token doğrulanamadı: {e}") from e
    if claims.get("nonce") != nonce:
        raise AuthError("ID token'daki nonce bu girişe ait değil.")
    return claims


def signing_key_for(id_token: str) -> Any:
    """ID token'ı imzalayan anahtarı OpenAI'ın yayımladığı listeden (JWKS) bulur."""
    return jwt.PyJWKClient(JWKS_URL).get_signing_key_from_jwt(id_token).key


def plan_type(path: Path = DEFAULT_PATH) -> str | None:
    """ChatGPT plan type (plus, pro, team...) from the saved ID token's claims
    (`https://api.openai.com/auth` -> `chatgpt_plan_type`); None when it is not there.
    The token was verified at login: it is only read here, so the signature is not checked."""
    try:
        token = load_credentials(path).id_token
        if not token:
            return None
        claims: dict[str, Any] = jwt.decode(token, options={"verify_signature": False})
    except (AuthError, jwt.InvalidTokenError):
        return None
    auth: Any = claims.get("https://api.openai.com/auth")
    found: Any = (
        cast(dict[str, Any], auth).get("chatgpt_plan_type") if isinstance(auth, dict) else None
    )
    return found.lower() if isinstance(found, str) and found else None


def apply_token_response(credentials: Credentials, data: dict[str, Any]) -> Credentials:
    """Token yanıtını kayda işler. Plan kullanım izni verilmediyse reddeder."""
    scopes = str(data.get("scope", "")).split()
    if PLAN_SCOPE not in scopes:
        raise AuthError(
            "ChatGPT planıyla model kullanma izni verilmedi. "
            "Planınız uygun değil ya da izin ekranında reddedilmiş olabilir."
        )
    return credentials.model_copy(
        update={
            "access_token": data["access_token"],
            # Yenileme belirteci her kullanımda değişir; yenisi gelmediyse eskisi kalır.
            "refresh_token": data.get("refresh_token", credentials.refresh_token),
            "id_token": data.get("id_token", credentials.id_token),
            "expires_at": time.time() + float(data.get("expires_in", 3600)),
            "scopes": scopes,
        }
    )


_REFUSED_CODES = {"invalid_grant", "invalid_scope", "access_denied", "unauthorized_client"}


def _token_error(response: httpx.Response, *, login: bool = False) -> AuthError:
    code = ""
    try:
        body: dict[str, Any] = response.json()
        detail = body.get("error_description") or body.get("error") or response.text
        code = str(body.get("error") or "")
    except ValueError:
        detail = response.text
    refused = login and response.status_code in {400, 401, 403} and code in _REFUSED_CODES
    return AuthError(
        f"Token isteği başarısız (HTTP {response.status_code}): {detail}",
        refused_code=code if refused else None,
        # Only a server-side hiccup is worth retrying; a rejected grant never is.
        status=response.status_code if response.status_code in RETRYABLE_STATUS else None,
        retry_after=retry_after_from_headers(response.headers),
    )


def login(
    path: Path = DEFAULT_PATH,
    open_browser: Callable[[str], object] = webbrowser.open,
    on_url: Callable[[str], None] = lambda url: None,
) -> Credentials:
    """Tarayıcıyla girişin tamamı. Başarılıysa bilgiyi diske yazar ve döner."""
    try:
        credentials = load_credentials(path)
    except AuthError:
        credentials = Credentials(host_id=f"urn:uuid:{uuid.uuid4()}")  # corrupt file: start over
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)

    with open_callback_server() as server:
        redirect_uri = f"http://127.0.0.1:{server.server_port}{CALLBACK_PATH}"
        url = authorize_url(credentials, redirect_uri, state, nonce, pkce_challenge(verifier))
        # Adres yalnız tarayıcı açılamazsa gösterilir: içinde kimlik bilgisi (id_token_hint) var.
        if not open_browser(url):
            on_url(url)
        params = wait_for_callback(server)

    code, client_id = parse_callback(params, state, credentials)
    response = httpx.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "client_id": client_id,
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "resource": RESOURCE,
        },
        timeout=30,
    )
    if response.status_code != 200:
        raise _token_error(response, login=True)
    data: dict[str, Any] = response.json()

    claims = validate_id_token(
        data["id_token"], signing_key_for(data["id_token"]), client_id, nonce
    )
    credentials = credentials.model_copy(
        update={"client_id": client_id, "email": claims.get("email")}
    )
    credentials = apply_token_response(credentials, data)
    save_credentials(credentials, path)
    return credentials


# --- Kullanım sırasında: geçerli belirteç ------------------------------------


_LOCK_WAIT_SECONDS = 60.0


def _try_lock(descriptor: int) -> bool:
    """One non-blocking attempt to take an exclusive lock on the open file."""
    try:
        if sys.platform == "win32":
            import msvcrt

            os.lseek(descriptor, 0, os.SEEK_SET)
            msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(descriptor: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(descriptor, 0, os.SEEK_SET)
        msvcrt.locking(descriptor, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(descriptor, fcntl.LOCK_UN)


@asynccontextmanager
async def _file_lock(path: Path) -> AsyncGenerator[None, None]:
    """Cross-process lock next to the credentials file. It is polled (not blocked on) so a
    cancelled task never leaves a thread holding it; the OS drops it if the process dies."""
    lock_path = path.with_name(path.name + ".lock")
    ensure_private_dir(lock_path.parent)
    descriptor = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        deadline = time.monotonic() + _LOCK_WAIT_SECONDS
        while not _try_lock(descriptor):
            if time.monotonic() > deadline:
                raise AuthError("Timed out waiting for another process refreshing the login.")
            await asyncio.sleep(0.05)
        try:
            yield
        finally:
            _unlock(descriptor)
    finally:
        os.close(descriptor)


class ChatGPTTokens:
    """Model adaptörüne her istekte geçerli bir erişim belirteci verir.

    Süresi dolmak üzereyse (son 1 dakika) önce yeniler ve yenisini diske yazar. Yenileme
    kilit altındadır ve kilit içinde dosya yeniden okunur (bkz. modül açıklaması).
    """

    def __init__(self, http: httpx.AsyncClient, path: Path = DEFAULT_PATH) -> None:
        self._http = http
        self._path = path
        self._lock = asyncio.Lock()

    def _fresh(self) -> tuple[Credentials, str | None]:
        """The saved login and its access token if that is still valid for a minute."""
        credentials = load_credentials(self._path)
        if credentials.access_token is None or credentials.client_id is None:
            raise AuthError("ChatGPT girişi yok · sohbette `/connect`, terminalde `openhood login`")
        valid = credentials.expires_at - 60 > time.time()
        return credentials, credentials.access_token if valid else None

    async def access_token(self) -> str:
        credentials, token = self._fresh()
        if token is not None:
            return token
        async with self._lock, _file_lock(self._path):
            # Someone else may have refreshed while this call waited for the locks.
            credentials, token = self._fresh()
            if token is not None:
                return token
            token = (await self._refresh(credentials)).access_token
            if not token:
                raise AuthError(
                    "Belirteç yenilenemedi · yeniden giriş: `/connect` ya da `openhood login`"
                )
            return token

    async def _refresh(self, credentials: Credentials) -> Credentials:
        if credentials.refresh_token is None:
            raise AuthError(
                "Oturumun süresi doldu · yeniden giriş: `/connect` ya da `openhood login`"
            )
        try:
            response = await self._http.post(
                TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "client_id": credentials.client_id or "",
                    "refresh_token": credentials.refresh_token,
                    "resource": RESOURCE,
                },
            )
        except httpx.TransportError as e:
            raise AuthError(
                f"Could not reach the token endpoint ({type(e).__name__}: {e}).", transient=True
            ) from e
        if response.status_code != 200:
            error = _token_error(response)
            if response.status_code in {400, 401}:
                # Yenileme belirteci geçersiz/eskimiş: tek çare yeniden giriş.
                raise AuthError(
                    f"{error} — oturum doldu · yeniden giriş: `/connect` ya da `openhood login`"
                )
            raise error
        credentials = apply_token_response(credentials, response.json())
        save_credentials(credentials, self._path)
        return credentials
