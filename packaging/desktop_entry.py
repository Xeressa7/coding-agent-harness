"""PyInstaller giriş noktası: çift tıklayınca doğrudan `openhood desktop` çalıştırır.

`openhood.cli.app:main`, Typer uygulamasını `sys.argv`'deki alt komuta göre
çalıştırır; burada argümanları elle sabitleyip doğrudan `desktop` komutuna
yönlendiriyoruz, böylece üretilen exe hiçbir argüman gerektirmeden açılır.
"""

import sys

sys.argv = ["openhood", "desktop"]

from openhood.cli.app import main  # noqa: E402

main()
