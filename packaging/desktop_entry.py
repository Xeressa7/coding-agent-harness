"""PyInstaller giriş noktası: çift tıklayınca doğrudan `openhood desktop` çalıştırır.

`openhood.cli.app:main`, Typer uygulamasını `sys.argv`'deki alt komuta göre
çalıştırır; burada alt komutu `desktop` olarak sabitliyoruz, böylece üretilen exe
argümansız açılır. Komut satırından verilen seçenekler (`Openhood.exe --demo`) aynen geçer.

Exe konsolsuzdur: açılışta bir şey çökerse ekranda hiçbir şey görünmez. Bu yüzden hata
`~/.openhood/desktop-crash.log`'a yazılır ve Windows'ta bir iletişim kutusuyla söylenir.
"""

import sys
import traceback
from pathlib import Path

sys.argv = ["openhood", "desktop", *sys.argv[1:]]


def report(error: BaseException) -> None:
    log = Path.home() / ".openhood" / "desktop-crash.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("".join(traceback.format_exception(error)), encoding="utf-8")
    except OSError:
        pass
    if sys.platform == "win32":
        import ctypes

        text = f"Openhood açılamadı.\n\n{type(error).__name__}: {error}\n\nAyrıntı: {log}"
        ctypes.windll.user32.MessageBoxW(0, text, "Openhood", 0x10)  # type: ignore[attr-defined]


try:
    from openhood.cli.app import main

    main()
except SystemExit:
    raise
except Exception as error:  # noqa: BLE001 (giriş noktası: her hata kullanıcıya söylenmeli)
    report(error)
    raise
