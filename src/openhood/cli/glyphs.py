"""Durum simgeleri: bütün ön yüzler (TUI, sade akış, canlı panel, rapor) aynı sözlüğü kullanır.

Bilgi yalnız renkle verilmez (WCAG 1.4.1): her durumun bir simgesi vardır ve renk körü temada
da ayırt edilir. Simge değiştirmek = burayı değiştirmek; başka dosyada simge yazılmaz
(tests/test_themes.py bekçisi). Web sayfalarına `glyphs_json()` ile aktarılır.
"""

import json

OK = "✓"  # başarılı araç, tamamlanan adım
FAIL = "✗"  # hata
WARN = "!"  # uyarı (araç hatası değil ama dikkat)
INTERVENTION = "⚑"  # Openhood'un modele müdahalesi (katman)
RUNNING = "●"  # sürüyor
STEER = "↪"  # kullanıcının tur sürerken araya girişi
ASK = "?"  # izin ya da soru bekleniyor
CURRENT = "▸"  # planın şu anki adımı
PENDING = "·"  # bekleyen plan adımı
SELECTED = "●"  # listede şu anki seçim
SEPARATOR = "│"  # durum satırı bölüm ayracı

ALL = {
    "ok": OK,
    "fail": FAIL,
    "warn": WARN,
    "intervention": INTERVENTION,
    "running": RUNNING,
    "steer": STEER,
    "ask": ASK,
    "current": CURRENT,
    "pending": PENDING,
    "selected": SELECTED,
    "separator": SEPARATOR,
}


def glyphs_json() -> str:
    return json.dumps(ALL, ensure_ascii=False)
