"""Turkish endings after numbers follow how the number is read, not how it is written."""

import pytest

from openhood.cli import copy

POSSESSIVE = {
    "0": "'ı",  # sıfır
    "1": "'i",
    "2": "'si",
    "3": "'ü",
    "4": "'ü",
    "5": "'i",
    "6": "'sı",
    "7": "'si",
    "8": "'i",
    "9": "'u",
    "10": "'u",
    "11": "'i",  # on bir
    "12": "'si",
    "16": "'sı",
    "20": "'si",
    "30": "'u",
    "32": "'si",
    "34": "'ü",
    "40": "'ı",
    "50": "'si",
    "60": "'ı",
    "70": "'i",
    "80": "'i",
    "85": "'i",
    "90": "'ı",
    "99": "'u",
    "100": "'ü",
    "101": "'i",
    "110": "'u",  # yüz on
    "200": "'ü",
    "1.000": "'i",  # bin
    "2.000": "'i",
    "10.000": "'i",  # on bin
    "1.230": "'u",  # bin iki yüz otuz
    "1.000.000": "'u",  # milyon
    "2.500.000": "'i",  # ... beş yüz bin
    "1.000.000.000": "'ı",  # milyar
    "0,25": "'i",  # yirmi beş
    "1,5": "'i",  # bir virgül beş
    "6,8": "'i",  # sekiz
    "0,05": "'i",
    "1,50": "'si",  # elli
    "2,6": "'sı",
}


@pytest.mark.parametrize(("number", "ending"), POSSESSIVE.items())
def test_possessive_ending_follows_the_last_spoken_word(number: str, ending: str) -> None:
    assert copy.number_suffix(number) == ending
    assert copy.number_suffix(f"%{number}") == ending  # a percent sign changes nothing
    assert copy.with_suffix(f"%{number}") == f"%{number}{ending}"


def test_accusative_uses_y_after_a_vowel() -> None:
    assert copy.number_suffix("2", "accusative") == "'yi"
    assert copy.number_suffix("6", "accusative") == "'yı"
    assert copy.number_suffix("3", "accusative") == "'ü"
    assert copy.number_suffix("50", "accusative") == "'yi"


def test_only_the_closing_number_counts() -> None:
    assert copy.with_suffix("pencerenin %16") == "pencerenin %16'sı"
    assert copy.with_suffix("8 / 32") == "8 / 32'si"
    with pytest.raises(ValueError):
        copy.number_suffix("yok")


def test_percent_uses_the_decimal_comma_and_fewer_digits_as_it_grows() -> None:
    assert copy.percent(0.25) == "%0,25"
    assert copy.percent(1.24) == "%1,2"
    assert copy.percent(6.8) == "%6,8"
    assert copy.percent(16.4) == "%16"
    assert "." not in copy.percent(0.5)


def test_trillion_and_locative_endings() -> None:
    assert copy.number_suffix("1.000.000.000.000") == "'u"
    assert copy.clock_suffix("14:30") == "14:30'da"  # otuz
    assert copy.clock_suffix("15:00") == "15:00'te"  # on beş
    assert copy.clock_suffix("09:40") == "09:40'ta"  # kırk
    assert copy.clock_suffix("12:15") == "12:15'te"  # on beş
    assert copy.clock_suffix("08:20") == "08:20'de"  # yirmi
    assert copy.clock_suffix("10:00") == "10:00'da"  # on
    assert copy.desktop_resets("14:30") == "14:30'da sıfırlanır"


def test_percent_compares_the_rounded_value() -> None:
    assert copy.percent(9.96) == "%10"
    assert copy.percent(0.999) == "%1,0"
    assert copy.percent(9.94) == "%9,9"
    assert copy.percent(0.994) == "%0,99"
