"""PyInstaller giriş noktası: çift tıklayınca doğrudan `harness desktop` çalıştırır.

`harness.cli.app:main`, Typer uygulamasını `sys.argv`'deki alt komuta göre
çalıştırır; burada argümanları elle sabitleyip doğrudan `desktop` komutuna
yönlendiriyoruz, böylece üretilen exe hiçbir argüman gerektirmeden açılır.
"""

import sys

sys.argv = ["harness", "desktop"]

from harness.cli.app import main  # noqa: E402

main()
