"""design_guide's model-free checks: trigger, card, gaps, answers, question gate, tags, Y1-Y5."""

from pathlib import Path

import pytest

from openhood.core import design_checks as dc
from openhood.tools import skill

SKILL_DIR = Path(skill.__file__).resolve().parent.parent / "skills" / "architecture-docs"
TEMPLATE = (SKILL_DIR / "references" / "arc42-template.md").read_text(encoding="utf-8")

# --- trigger -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "task",
    [
        "Bu projenin mimari dokümanını hazırla.",
        "MİMARİ DOKÜMAN yaz",
        "write the architecture document",
        "bir arc42 belge çıkar",
        "sınıf diyagramı çiz",
        "sequence diagram of the login",
        "proje dokümanı lazım",
        "tasarım şeması hazırla",
        "Write the design doc for this repo",
        "mimari belgeyi güncelle",
    ],
)
def test_should_start_matches_design_requests(task: str) -> None:
    assert dc.should_start(task)


@pytest.mark.parametrize("task", ["testi düzelt", "README'yi güncelle", "fix the parser", "design"])
def test_should_start_ignores_other_tasks(task: str) -> None:
    assert not dc.should_start(task)


# --- story card --------------------------------------------------------------------------

CARD = """HİKÂYE KARTI
Amaç: Dongle'ları toplar (belge: README.md)
Kullanıcı: Çalışanlar (çıkarım: app/core.py)
Ana akış: Çalışan panelden girer, sistem kimliğini doğrular (çıkarım: app/core.py)
Kısıt: Aynı anda tek dongle (belge: README.md)
Tür: device-agent (kod)
Kararlar:
- JSON dosyaları — neden: bilinmiyor
- ThreadingHTTPServer — neden: root servis, küçük yüzey (belge: README.md)
Terimler:
- YDS — bilinmiyor
- ayna — köprü (çıkarım: app/core.py)
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    (tmp_path / "README.md").write_text("# demo\n", encoding="utf-8")
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "core.py").write_text("def main():\n    pass\n", encoding="utf-8")
    return tmp_path


def test_a_valid_card_parses_without_problems(project: Path) -> None:
    card = dc.parse_card(CARD)

    assert card.found and not dc.card_problems(card, project)
    assert card.purpose.kind == "belge" and card.purpose.paths == ("README.md",)
    assert card.type.kind == "kod"
    assert [d.why.kind for d in card.decisions] == ["bilinmiyor", "belge"]
    assert [t.name for t in card.terms] == ["YDS", "ayna"]


def test_card_problems_name_the_bad_field(project: Path) -> None:
    bad = CARD.replace("(belge: README.md)\nKullanıcı", "(belge: docs/yok.md)\nKullanıcı")
    bad = bad.replace("Çalışanlar (çıkarım: app/core.py)", "Çalışanlar")
    bad = bad.replace(
        "Kısıt: Aynı anda tek dongle (belge: README.md)", "Kısıt: " + "x" * 210 + " (kod)"
    )
    problems = dc.card_problems(dc.parse_card(bad), project)

    joined = "\n".join(problems)
    assert "paths not on disk: docs/yok.md" in joined
    assert "Kullanıcı: ends without a tag" in joined
    assert "Kısıt: " in joined
    assert dc.card_problems(dc.parse_card("sadece metin"), project)[0].startswith("no card")


def test_card_needs_every_field_and_at_most_three_items(project: Path) -> None:
    short = "HİKÂYE KARTI\nAmaç: x (bilinmiyor)\n"
    assert "Kullanıcı: missing" in "\n".join(dc.card_problems(dc.parse_card(short), project))
    many = CARD + "- d3 — neden: bilinmiyor\n- d4 — neden: bilinmiyor\n"
    assert any("at most 3" in p for p in dc.card_problems(dc.parse_card(many), project))


def test_sanitize_turns_broken_fields_into_unknown(project: Path) -> None:
    card = dc.parse_card(
        CARD.replace("(belge: README.md)\nKullanıcı", "(belge: yok.md)\nKullanıcı")
    )
    clean = dc.sanitize_card(card, project)

    assert clean.purpose == dc.NOT_FOUND
    assert clean.user.kind == "çıkarım"


# --- gaps --------------------------------------------------------------------------------


def test_gaps_follow_the_slot_order_and_skip_documented_fields(project: Path) -> None:
    card = dc.parse_card(CARD)
    gaps = dc.compute_gaps(card, confirmed=False)

    # purpose has a document, so no [amaç]; user is only inferred; the constraint is documented
    assert [g.slot for g in gaps] == ["paydaş", "kalite", "karar", "terim"]
    assert gaps[2].subject == "JSON dosyaları" and gaps[3].subject == "YDS"


def test_a_confirmed_card_answers_purpose_and_stakeholders() -> None:
    card = dc.parse_card(
        CARD.replace("(belge: README.md)\nKullanıcı", "(çıkarım: app/core.py)\nKullanıcı")
    )

    assert [g.slot for g in dc.compute_gaps(card, confirmed=False)][:2] == ["amaç", "paydaş"]
    assert [g.slot for g in dc.compute_gaps(card, confirmed=True)][0] == "kalite"


def test_the_quality_gap_always_exists() -> None:
    assert [g.slot for g in dc.compute_gaps(dc.Card(found=True), confirmed=True)] == [
        "kalite",
        "kısıt",
    ]


# --- answers -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [None, "", "  ", "Bilmiyorum", "bilmiyorum.", "BİLMEM", "emin değilim", "Fikrim yok", "atla",
     "Geç", "pas", "skip", "sonra", "-", "?", "Bilmiyorum / atla", "I don't know / skip", "yeter",
     "sorma", "bu kadar"],
)  # fmt: skip
def test_classifier_treats_these_as_no_answer(reply: str | None) -> None:
    assert dc.classify_answer(reply) is None


@pytest.mark.parametrize("reply", ["2-3 gün müdahalesiz", "Bilmiyorum ama 3 gün olabilir", "evet"])
def test_classifier_keeps_real_answers(reply: str) -> None:
    assert dc.classify_answer(reply) == reply


@pytest.mark.parametrize(
    "task",
    [
        "Fix the design flaw in the Docker build",
        "the architecture of the parser, see its docstring",
        "design için docker imajı hazırla",
        "classroom paketlerini güncelle",
    ],
)
def test_trigger_needs_whole_words(task: str) -> None:
    assert not dc.should_start(task)


def test_a_stop_request_is_the_whole_answer() -> None:
    assert dc.classify_answer("Yeterli hız: 2 saniye") == "Yeterli hız: 2 saniye"
    assert not dc.wants_stop("Yeterli hız: 2 saniye")
    assert dc.wants_stop("Yeter artık!")


def test_stop_words_end_the_interview() -> None:
    assert dc.wants_stop("Yeter, sorma")
    assert dc.wants_stop("bu kadar")
    assert not dc.wants_stop("bilmiyorum")


def test_story_verdicts() -> None:
    assert dc.story_verdict("Doğru") == ("confirmed", None)
    assert dc.story_verdict("Evet.") == ("confirmed", None)
    assert dc.story_verdict("Yes") == ("confirmed", None)
    # not a bare confirmation: a correction whose text is kept
    assert dc.story_verdict("Evet ama kullanıcılar ofis dışında") == (
        "corrected",
        "Evet ama kullanıcılar ofis dışında",
    )
    assert dc.story_verdict("Doğru, fakat tek dongle değil") == (
        "corrected",
        "Doğru, fakat tek dongle değil",
    )
    assert dc.story_verdict(None) == ("unanswered", None)
    partial = ["Kısmen: düzelteceğim", "Yanlış: anlatayım"]
    assert dc.story_verdict("Kısmen: düzelteceğim", partial) == ("corrected", None)
    assert dc.story_verdict("Yanlış, ofis yok", partial) == ("corrected", "Yanlış, ofis yok")
    assert dc.story_verdict("Yalnız ofiste çalışır") == ("corrected", "Yalnız ofiste çalışır")


# --- question gate -----------------------------------------------------------------------


def test_a_well_formed_question_has_no_problems() -> None:
    asked = dc.parse_question(
        "[karar] Kalıcı durum /var/lib altında JSON; neden?",
        ["Tek makine", "Bağımlılık azlığı", "Geçici"],
    )

    assert asked.slot == "karar" and not asked.problems
    assert asked.body.startswith("Kalıcı durum")


def test_gate_catches_format_problems() -> None:
    asked = dc.parse_question("Neden JSON?", ["a"])
    joined = "\n".join(asked.problems)
    assert "topic prefix" in joined and "2-4 options" in joined

    long = dc.parse_question("[amaç] " + "x" * 300, ["a", "b"])
    assert any("longer than" in p for p in long.problems)

    noevidence = dc.parse_question("[karar] Neden JSON?", ["a", "b"])
    assert not noevidence.problems

    quality = dc.parse_question("[kalite] Ne kadar hızlı olmalı?", ["hızlı", "çok hızlı"])
    assert any("measure" in p for p in quality.problems)
    good = dc.parse_question("[kalite] giris kaç sn sürmeli?", ["30 sn", "90 sn"])
    assert not good.problems


def test_the_model_cannot_offer_its_own_skip_option() -> None:
    asked = dc.parse_question("[amaç] x ne işe yarar?", ["A", "B", "Bilmiyorum"])

    assert asked.options == ("A", "B")


# --- source tags -------------------------------------------------------------------------

DOC_BODY = """# T

## 1. Giriş ve hedefler

Sistem tek dongle açar. (çıkarım)

Bir şey daha yazıldı ama etiketsiz.

- Madde (belge: README.md)
- Etiketsiz madde

| Paydaş | Beklenti | Kaynak |
|---|---|---|
| Sahip | Güvenilir çalışma | (kullanıcı, 2026-12-14) |
| Çalışan | Rezervasyon | boş |

Açık soru: Hedef süre nedir?

```text
etiketsiz kod
```
"""


def test_tag_counter_counts_units_not_lines() -> None:
    stats = dc.tag_stats(DOC_BODY, "")

    # paragraphs: 2, list items: 2, table rows: 2 (header and separator excluded), open line: 1
    assert stats.total == 7
    assert stats.tagged == 4
    assert [u.text for u in stats.untagged][0] == "Bir şey daha yazıldı ama etiketsiz."
    assert round(stats.ratio, 2) == 0.57


def test_tags_with_a_path_or_a_row_number_count_as_tags() -> None:
    doc = (
        "## 1. G\n\nA (çıkarım: app/core.py)\n\nB (belge: README.md)\n\n"
        "C (kullanıcı #2, 2026-12-14)\n\nD (belge)\n\nE (çıkarım)\n\nF (kullanıcı)\n"
    )

    stats = dc.tag_stats(doc, "")

    # a bare "(belge)" (no path) and a bare "(kullanıcı)" are no tags
    assert (stats.tagged, stats.total) == (4, 6)


def test_boilerplate_from_the_template_is_not_counted() -> None:
    assert dc.tag_stats(TEMPLATE, TEMPLATE).total == 0


def test_template_sentences_with_a_spammed_tag_are_still_not_counted() -> None:
    template = (
        "# T\n\n## 1. G\n\nBu doküman arc42 şablonunu izler.\n\n| A | B |\n|---|---|\n| x | y |\n"
    )
    doc = template.replace("izler.", "izler. (çıkarım)").replace(
        "| x | y |", "| x | y | (çıkarım) |"
    )
    doc += "\nGerçek iddia. (çıkarım)\n\nEtiketsiz iddia.\n"

    stats = dc.tag_stats(doc, template)

    assert (stats.tagged, stats.total) == (1, 2)  # only the model's own two sentences count
    assert dc.tag_stats(template, template).total == 0


def test_generated_blocks_and_comments_are_not_claims() -> None:
    doc = "# T\n\n## 1. A\n\n<!-- gen:x -->\nbilgi\n<!-- /gen:x -->\n\n<!-- kaynak: ipucu -->\n"

    assert dc.tag_stats(doc, "").total == 0


def test_open_lines_and_no_info_lines_count_as_tagged() -> None:
    doc = "# T\n\n## 1. A\n\nAçık soru: x?\n\nBu bölüm için bilgi yok: y\n"

    stats = dc.tag_stats(doc, "")
    assert stats.total == 2 and stats.tagged == 2
    assert dc.open_question_count(doc, "") == 1
    assert dc.open_questions(doc, "") == ["x?"]


# --- Y1-Y5 -------------------------------------------------------------------------------------


def codes(doc: str, root: Path, template: str = "") -> list[tuple[str, int]]:
    return [(v.code, v.line) for v in dc.scan_forbidden(doc, root, template)]


def test_y1_quality_word_needs_a_measure(project: Path) -> None:
    doc = (
        "## 1. G\n\n"
        "Kalite hedefleri: performans, güvenilirlik (çıkarım)\n\n"
        "Giriş akışı 90 sn içinde biter, güvenilir (kullanıcı, 2026-12-14)\n\n"
        "Açık soru: Hızlı ne kadar?\n\n"
        "## 5. Y\n\nperformans iyi (çıkarım)\n"
    )

    assert codes(doc, project) == [("Y1", 3)]


def test_y1_accepts_an_open_cell_anywhere_in_a_table_row_and_bare_tree_items(
    project: Path,
) -> None:
    doc = (
        "## 10. K\n\n- Güvenilirlik\n- Kurtarılabilirlik (çıkarım)\n"
        "- Güvenilirlik çok yüksek olmalı (çıkarım)\n\n"
        "| Kalite | Kaynak | Ortam | Yanıt | Ölçü |\n|---|---|---|---|---|\n"
        "| Güvenilirlik | Elektrik | Normal | Açılır | Açık soru: Ölçü? |\n"
        "| Hızlı giriş | Kullanıcı | Normal | Çok hızlı girer | Açık soru: Ölçü? |\n"
        "| Giriş | Kullanıcı | Normal | Girer | Çok hızlı çalışır |\n"
        "| Giriş | Kullanıcı | Normal | 2 sn içinde hızlı girer | Açık soru: Ölçü? |\n"
    )

    # per cell: a bare name needs nothing; a claim cell needs its own measure or open question
    assert codes(doc, project) == [("Y1", 5), ("Y1", 10), ("Y1", 11)]


def test_a_bare_belge_tag_has_no_path_and_is_repaired(project: Path) -> None:
    fixed, n = dc.repair_doc_tags("A (belge) B (belge: README.md) C (belge: yok.md)", project)

    assert n == 2 and fixed == "A (çıkarım) B (belge: README.md) C (çıkarım)"


def test_loose_stop_words_count_only_for_a_yes_no_question() -> None:
    assert dc.classify_answer("yeterli") == "yeterli"  # an answer to "how fast?"
    assert not dc.wants_stop("yeterli")
    assert dc.wants_stop("yeterli", yes_no=True)
    assert dc.wants_stop("yeter")  # a clear stop works for any question
    assert dc.is_yes_no(["Evet", "Hayır"]) and not dc.is_yes_no(["Evet", "Belki"])
    assert not dc.is_yes_no([])


def test_y2_user_tags_need_an_answered_row_with_that_date() -> None:
    doc = (
        "## 1. G\n\nAmaç x. (kullanıcı #2, 2026-12-14)\n\nAmaç y. (kullanıcı #3, 2026-12-14)\n\n"
        "Amaç z. (kullanıcı, 2026-12-14)\n"
    )

    none = dc.ledger_violations(doc, {}, 0, "")
    assert [v.code for v in none] == ["Y2", "Y2", "Y2"]
    one = dc.ledger_violations(doc, {2: "2026-12-14"}, 0, "")
    assert [v.text for v in one] == ["(kullanıcı #3, 2026-12-14)", "(kullanıcı, 2026-12-14)"]
    wrong_date = dc.ledger_violations(doc, {2: "2026-12-01", 3: "2026-12-14"}, 0, "")
    assert [v.text for v in wrong_date][0] == "(kullanıcı #2, 2026-12-14)"
    assert [
        v.text for v in dc.ledger_violations(doc, {2: "2026-12-14", 3: "2026-12-14"}, 0, "")
    ] == ["(kullanıcı, 2026-12-14)"]  # the bare form never has a row


def test_ledger_needs_one_open_line_per_unanswered_question() -> None:
    doc = "## 1. G\n\nAçık soru: a?\n"

    assert not dc.ledger_violations(doc, {}, 1, "")
    found = dc.ledger_violations(doc, {}, 3, "")
    assert [v.code for v in found] == ["ledger"]


def test_y3_reasons_need_a_user_or_document_source(project: Path) -> None:
    doc = (
        "## 9. K\n\n"
        "JSON seçildi çünkü basit (çıkarım)\n\n"
        "JSON seçildi çünkü tek süreç (kullanıcı, 2026-12-14)\n\n"
        "Açık soru: Neden JSON? (tahmin: tek süreç)\n\n"
        "## 6. Z\n\nçünkü bu (çıkarım)\n"
    )

    assert codes(doc, project) == [("Y3", 3)]


def test_y4_placeholders_and_template_echoes(project: Path) -> None:
    echo = "Projeye yeni gelen buradan başlar; 10 dakikada cevaplanmalı gibi uzun bir ipucu satırı"
    template = f"## 1. G\n\n<!-- kaynak: kullanıcı. {echo} -->\n"
    doc = f"## 1. G\n\n**Amaç:** (doldur) — kime ne için\n\nTBD\n\n{echo}\n\nTODO: yaz\n"

    found = codes(doc, project, template)

    assert [c for c, _ in found] == ["Y4", "Y4", "Y4", "Y4"]


def test_y4_ignores_generated_blocks(project: Path) -> None:
    doc = "## 11. R\n\n<!-- gen:debt -->\nTODO/FIXME/HACK sayısı: TODO 3\n<!-- /gen:debt -->\n"

    assert codes(doc, project) == []


def test_y5_document_paths_must_exist(project: Path) -> None:
    doc = (
        "## 1. G\n\n"
        "A (belge: README.md)\n\n"
        "B (belge: docs/adr/001.md)\n\n"
        "C (belge: README.md:3, app/core.py)\n"
    )

    assert codes(doc, project) == [("Y5", 5)]


# --- views, headings, repairs ------------------------------------------------------------


def test_view_headings_are_added_once_at_the_section_end() -> None:
    views = dc.required_views("device-agent")
    doc = dc.add_view_headings(TEMPLATE, views)

    for view in views:
        assert doc.count(f"### {view.number} {view.title}") == 1
    assert dc.add_view_headings(doc, views) == doc  # idempotent
    assert doc.index("### 6.3") < doc.index("## 7.") and doc.index("### 3.1") < doc.index("## 4.")
    assert not dc.missing_headings(doc, TEMPLATE)
    assert [v.code for v in dc.view_violations(doc, views)] == ["view"] * len(views)


def test_views_pass_with_content_or_an_open_question() -> None:
    views = dc.required_views("cli-tool")
    doc = dc.add_view_headings(TEMPLATE, views)
    assert dc.view_violations(doc, views)
    filled = doc.replace("### 5.5 Dış yüzey\n", "### 5.5 Dış yüzey\n\nAçık soru: Hangi komutlar?\n")
    assert not dc.view_violations(filled, views)


def test_unknown_type_has_no_required_views() -> None:
    assert dc.required_views("unknown") == []
    assert [v.number for v in dc.required_views("full-stack")] == ["5.4", "5.5", "5.7", "7.1"]


def test_missing_headings_detects_a_dropped_section() -> None:
    broken = TEMPLATE.replace("## 4. Çözüm stratejisi", "## 4. Başka başlık")

    assert dc.missing_headings(broken, TEMPLATE) == ["4. Çözüm stratejisi"]
    swapped = TEMPLATE.replace("## 4. Çözüm stratejisi", "## 5. Yapı taşları", 1)
    assert dc.missing_headings(swapped, TEMPLATE) == ["4. Çözüm stratejisi"]


def test_interview_block_goes_into_the_doc_and_is_replaced_in_place() -> None:
    rows = [["1", "hikâye", "Doğru mu?", "Doğru", "2026-12-14"]]
    doc = dc.set_interview_block(TEMPLATE, rows)
    assert doc.count("<!-- gen:interview -->") == 1
    assert "| 1 | hikâye | Doğru mu? | Doğru | 2026-12-14 |" in doc
    again = dc.set_interview_block(doc, [["1", "kalite", "a | b", "x", "—"]])
    assert again.count("<!-- gen:interview -->") == 1 and "a \\| b" in again
    assert dc.gen_bodies(again)["interview"].count("\n") == 2


def test_repairs_only_weaken_tags_or_show_gaps(project: Path) -> None:
    doc = (
        "## 1. G\n\nA (kullanıcı #1, 2026-12-14)\n\nB (kullanıcı #2, 2026-12-14)\n\n"
        "C (belge: yok.md)\n\nD (belge: README.md)\n\n## 2. K\n\n<!-- kaynak: x -->\n\n"
        "## 3. L\n\nX\n"
    )
    fixed, users = dc.repair_user_tags(doc, {1: "2026-12-14"})
    assert users == 1 and "B (çıkarım)" in fixed and "A (kullanıcı #1, 2026-12-14)" in fixed
    fixed, docs = dc.repair_doc_tags(fixed, project)
    assert docs == 1 and "C (çıkarım)" in fixed and "D (belge: README.md)" in fixed
    fixed, filled = dc.fill_empty(fixed)
    assert filled == 1
    assert f"<!-- kaynak: x -->\n\n{dc.EMPTY_FILL}\n\n## 3. L" in fixed


def test_repair_leaves_the_interview_table_alone() -> None:
    doc = dc.set_interview_block(
        "## 1. G\n\nA (kullanıcı #1, 2026-12-14)\n",
        [["1", "x", "q", "(kullanıcı #1, 2026-12-14)", "d"]],
    )
    fixed, users = dc.repair_user_tags(doc, {})

    assert users == 1 and "(kullanıcı #1, 2026-12-14) | d" in fixed


def test_warning_banner_sits_below_the_header_and_is_replaced() -> None:
    doc = "# T\n\n<!-- gen:header -->\n> x\n<!-- /gen:header -->\n\nBody\n"
    once = dc.set_warning(doc, 3, "2026-12-14")
    twice = dc.set_warning(once, 1, "2026-12-15")

    assert "> Uyarı: doğrulama KALDI (3 hata, 2026-12-14)." in once
    assert twice.count("> Uyarı") == 1 and "(1 hata, 2026-12-15)" in twice
    assert twice.index("<!-- /gen:header -->") < twice.index("> Uyarı")


def test_changed_blocks_detects_edits() -> None:
    before = {"tour": "a", "header": "h"}
    assert dc.changed_blocks(before, "<!-- gen:tour -->\na\n<!-- /gen:tour -->") == []
    assert dc.changed_blocks(before, "<!-- gen:tour -->\nb\n<!-- /gen:tour -->") == ["tour"]
    assert dc.changed_blocks(before, "nothing") == ["tour"]


@pytest.mark.parametrize(
    "text",
    [
        "kum_hazir_mi neden kapalı?",
        "lo_kum modülü ne işe yarar?",
        "kaynak_siniri=True ne demek?",
        "Service.open kaç sn sürmeli?",
        "app.belge.common neden var?",
    ],
)
def test_unquoted_code_names_are_caught(text: str) -> None:
    asked = dc.parse_question(f"[amaç] {text}", ["a", "b"])

    assert any("product language" in p for p in asked.problems)


@pytest.mark.parametrize(
    "text",
    ["Node.js ile mi çalışıyor?", "Vue.js arayüzü kimler için?", "README.md'deki amaç doğru mu?"],
)
def test_product_and_format_names_are_not_code(text: str) -> None:
    assert dc.code_names(text) == []


def test_option_texts_are_checked_for_code_names() -> None:
    asked = dc.parse_question("[kalite] Açılış kaç sn sürmeli?", ["30 sn", "`wait_open` ile 90 sn"])

    assert any("product language" in p for p in asked.problems)


def test_a_package_summary_parses_and_is_judged() -> None:
    text = (
        "PAKET ÖZETİ\nPaket: app/services\nNe yapar: Siparişleri işler.\n"
        "Kavramlar: sipariş; fatura\nArayüz: `open`, uçlar\nBağımlılık: app/models, yok\n"
        "Okunan: app/services/a.py, app/services/b.py"
    )

    summary = dc.parse_package_summary(text)

    assert summary.package == "app/services" and summary.known
    assert summary.concepts == ("sipariş", "fatura") and summary.depends == ("app/models",)
    assert summary.read == ("app/services/a.py", "app/services/b.py")
    assert dc.summary_problems(summary, 2) == []
    assert any("read no file" in p for p in dc.summary_problems(summary, 0))
    assert dc.summary_problems(dc.parse_package_summary("merhaba"), 3)


def test_the_card_may_name_a_conflict_and_keeps_product_language(tmp_path: Path) -> None:
    (tmp_path / "README.md").write_text("x", encoding="utf-8")
    card = dc.parse_card(
        "HİKÂYE KARTI\nAmaç: Sipariş alır (bilinmiyor)\nKullanıcı: Çalışanlar (bilinmiyor)\n"
        "Ana akış: Sipariş girilir (bilinmiyor)\nKısıt: Tek kasa (bilinmiyor)\nTür: t (kod)\n"
        "Çelişki: README bir mobil uygulama diyor, kodda yok (belge: README.md)\n"
    )

    assert card.conflict.kind == "belge" and "mobil" in card.conflict.text
    assert not dc.card_problems(card, tmp_path)
    bad = dc.parse_card(
        "HİKÂYE KARTI\nAmaç: `orders.py` sipariş alır (bilinmiyor)\nKullanıcı: x (bilinmiyor)\n"
        "Ana akış: y (bilinmiyor)\nKısıt: z (bilinmiyor)\nTür: t (kod)\n"
    )
    assert any("product language" in p for p in dc.card_problems(bad, tmp_path))
    assert dc.sanitize_card(bad, tmp_path).purpose == dc.NOT_FOUND


@pytest.mark.parametrize(
    "text",
    [
        "`advisory_lock` ile eşzamanlılık kararının nedeni?",
        "OkunamadiSatiri terimi ne anlama geliyor?",
        "getUserName neden çağrılıyor?",
        "MAX_RETRY değeri kaç olmalı?",
        "app/belge/common neden ayrı?",
    ],
)
def test_camel_pascal_constant_and_path_names_are_code(text: str) -> None:
    assert dc.code_names(text)


@pytest.mark.parametrize(
    "text",
    [
        "e-devlet.gov.tr üzerinden mi giriliyor?",
        "destek@yapit.com.tr adresine mi yazılıyor?",
        "YDS.gov kaydı gerekli mi?",
        "Socket.io ve Angular.js kullanılıyor mu?",
        "YouTube, GitHub ve PostgreSQL ile bağlantı var mı?",
        "ve/veya seçimi nasıl yapılıyor?",
    ],
)
def test_domains_mails_and_brands_are_not_code(text: str) -> None:
    assert dc.code_names(text) == []


def test_decisions_and_terms_of_the_card_are_product_language_too(tmp_path: Path) -> None:
    text = (
        "HİKÂYE KARTI\nAmaç: Sipariş alır (bilinmiyor)\nKullanıcı: Çalışanlar (bilinmiyor)\n"
        "Ana akış: Sipariş girilir (bilinmiyor)\nKısıt: Tek kasa (bilinmiyor)\nTür: t (kod)\n"
        "Kararlar:\n- `advisory_lock` ile kilit — neden: bilinmiyor\n"
        "- Tek veritabanı — neden: bilinmiyor\n"
        "Terimler:\n- OkunamadiSatiri — bilinmiyor\n- Hakedis — bilinmiyor\n"
    )
    card = dc.parse_card(text)

    problems = dc.card_problems(card, tmp_path)

    assert any("advisory_lock" in p or "karar" in p for p in problems)
    assert any("OkunamadiSatiri" in p for p in problems)
    clean = dc.sanitize_card(card, tmp_path)
    assert [d.text for d in clean.decisions] == ["Tek veritabanı"]
    assert [t.name for t in clean.terms] == ["Hakedis"]


def test_a_long_package_summary_is_clipped_not_refused() -> None:
    text = "PAKET ÖZETİ\nPaket: a\nNe yapar: " + "çok uzun bir cümle. " * 80 + "\nKavramlar: x"

    summary = dc.parse_package_summary(text)

    assert summary.known and len(summary.does) <= dc.MAX_SUMMARY_CHARS
    assert dc.summary_problems(summary, 3) == []


CARD_REF = (
    "Hikâye kartı doğru mu? Doğru Amaç: Kamu inşaat işlerini tek yerde toplar. "
    "Kısıt: Sunucu kamu sistemine doğrudan erişemez; veri istemci bağlantısından gelir"
)
DAY = "2026-12-16"


def test_a_user_tag_must_sit_on_a_sentence_the_user_confirmed() -> None:
    same = "Sunucu kamu sistemine doğrudan erişemez; veri istemci bağlantısından gelir"
    figure = (
        "Dış bağımlılık: sunucudan YDS'ye doğrudan bağlantı 0; veri istemci bağlantısından gelir"
    )
    detail = "Her firmanın verisi satır düzeyi güvenlik kuralıyla ayrılır, kiracı oturumdan alınır"
    doc = (
        f"## 1. Giriş\n\n{same} (kullanıcı #1, {DAY}).\n\n"
        f"{figure} (kullanıcı #1, {DAY}).\n\n{detail} (kullanıcı #1, {DAY}).\n"
    )

    found = dc.unbacked_user_tags(doc, {1: CARD_REF})

    assert [line for line, _t, _row in found] == [5, 7]  # an invented figure; an extended detail
    fixed, count = dc.repair_unbacked_user_tags(doc, {1: CARD_REF})
    assert count == 2 and fixed.count("(kullanıcı #1") == 1 and fixed.count("(çıkarım)") == 2
    assert not dc.unbacked_user_tags(fixed, {1: CARD_REF})


def test_a_real_answer_backs_its_own_sentence() -> None:
    refs = {2: "Dongle açılışı kaç sn sürmeli? 30 sn"}
    doc = f"## 1. G\n\nDongle açılışı 30 sn sürmeli (kullanıcı #2, {DAY}).\n"

    assert dc.unbacked_user_tags(doc, refs) == []
    assert dc.unbacked_user_tags(doc.replace("30", "90"), refs)  # a different number is not it


def test_a_stakeholder_with_maintainer_in_the_name_is_no_quality_goal() -> None:
    row = "| Yeni geliştirici ve bakımcı | Sistemi okuyup anlamak | Açık soru: kanal? |"
    assert not dc._unmeasured(dc.Unit(1, "1", row, table=True))  # pyright: ignore
    bare = dc.Unit(2, "10", "- Güvenlik → kiracı verisi sızıntısı: 0 kayıt (çıkarım)", item=True)
    assert not dc._unmeasured(bare)  # pyright: ignore[reportPrivateUsage]
    slow = dc.Unit(3, "10", "- Bakım kolaylığı önemli (çıkarım)", item=True)
    assert dc._unmeasured(slow)  # pyright: ignore[reportPrivateUsage]


def test_list_numbers_and_numbers_in_paths_are_no_invented_figures() -> None:
    refs = {1: "Sunucu kamu sistemine doğrudan erişemez; veri istemci bağlantısından gelir"}
    doc = (
        "## 1. G\n\n"
        f"1. Sunucu kamu sistemine doğrudan erişemez (kullanıcı #1, {DAY}).\n"
        f"2. Veri istemci bağlantısından gelir (çıkarım: server/v2/app.py) (kullanıcı #1, {DAY}).\n"
    )

    assert dc.unbacked_user_tags(doc, refs) == []


@pytest.mark.parametrize(
    "question",
    [
        "Bu dokümanın üretildiği commit ve tarih nedir?",
        "Birincil akışın sıralama diyagramı hangi modül/sınıf metotlarıyla çizilmeli?",
        "Bu değişikliklerin test dosyaları hangi yollarda?",
        "Çalıştırma/test komutu algılanamadı",
        "Bu diyagramdaki çağrılar koddan doğrulanamadı",
        "protokol/biçim?",
        "yön?",
    ],
)
def test_questions_the_code_or_the_document_itself_answers_are_no_questions(
    question: str,
) -> None:
    assert not dc.human_question(question)


@pytest.mark.parametrize(
    "question",
    [
        "Paydaşlarla iletişim kanalları nedir?",
        "Tasarımı sınırlayan organizasyon kısıtı var mı (süre, ekip, lisans, platform)?",
        "Hangi kalite hedefi hangi ölçüyle önemli (ör. süre, kesintisiz çalışma)?",
        "Kapsam dışında bırakılan işlev var mı?",
        "Kiracı izolasyonu kararının nedeni nedir?",
    ],
)
def test_questions_only_a_person_can_answer_stay(question: str) -> None:
    assert dc.human_question(question)


def test_the_report_lists_clean_questions_not_instruction_text(tmp_path: Path) -> None:
    doc = (
        "## 1. G\n\nAçık soru: Hangi kalite hedefi önemli? (tahmin: 2 sn)\n\n"
        "Açık soru: Bu değişikliklerin test dosyaları hangi yollarda?\n\n"
        "| x | y | z |\n|---|---|---|\n| a | Açık soru: Kim kullanır? (çıkarım) | b |\n"
    )

    found = dc.open_questions(doc, "", limit=10)

    assert found == ["Hangi kalite hedefi önemli?", "Kim kullanır?"]
