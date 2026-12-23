"""The free reader for Linux servers. The two text readers themselves run in the container check (deploy/check.sh)."""

from __future__ import annotations

import pytest

from app.analysis import server_ocr as V


@pytest.mark.parametrize("latin, score, arabic, chosen", [
    ("someone@instapay", .99, None, "someone@instapay"),                      # sure of itself: the Arabic reader is not even asked
    (".150.00", .94, "150.00 جنيه", "150.00 جنيه"),
    ("P. 2,450.00", .83, "2,450.00 ج.م", "2,450.00 جنيه"),
    ("03202", .65, "2 ديسمبر 2026 06:33 ص", "2 ديسمبر 2026 06:33 ص"),
    ("Jl", .41, "إلى", "إلى"),
    ("JI jull", .30, "المبلغ المرسل", "المبلغ المرسل"),
    ("****", .96, "", "****"),
    (". 2,450.00", .94, "at 2,450.00", "2,450.00 جنيه"),                     # two decimals on a transfer screen are money
    ("", 0.0, "رسوم الخدمة", "رسوم الخدمة"),
    ("x7", .20, "", ""),                                                     # neither could read it: say nothing
])
def test_each_line_comes_from_the_reader_that_can_read_it(latin, score, arabic, chosen):
    assert V.best_text(latin, score, arabic) == chosen


@pytest.mark.parametrize("words, digits, together", [
    # Read as Arabic, a line keeps its words and loses the first digits. Read as English, the other way round.
    ("7 ديسمبر 2026 09:50 م", "09:50 2026 rau 17", "17 ديسمبر 2026 09:50 م"),
    ("2 ديسمبر 2026 01:06 م", "¢ 01:06 2026 ss 12", "12 ديسمبر 2026 01:06 م"),
    ("1 ديسمبر 2026 01:06 م", "01:06 2026 1", "1 ديسمبر 2026 01:06 م"),
    ("7 ديسمبر 2026 09:50 م", "09:50 2026 18", ""),                          # they disagree
    ("7 ديسمبر 2026 09:50 م", "09:50 2026", ""),                             # nobody confirms the day
    ("0 جنم", "ae 1,850", "1,850 جنيه"),
    ("0 ج.م", "@-t 0.50", "0.50 جنيه"),
    ("5 ج.م", "@-t 1.00", V.UNREAD),
    ("0 ج.م", "xx", V.UNREAD),
    ("رسوم الخدمة", "Teall pen 4", "رسوم الخدمة"),
    ("someone@instapay", "someone@instapay", "someone@instapay")])
def test_words_and_digits_come_from_different_readings(words, digits, together):
    assert V.with_digits(words, digits) == together


def test_an_unread_amount_does_not_make_the_fee_the_amount():
    rows = [("تم التحويل بنجاح", .23, .03), (V.UNREAD, .33, .05), ("0.50 جنيه", .84, .02)]
    lines = V.join_currency([{"text": t, "x": .1, "y": y, "w": .3, "h": h} for t, y, h in rows])
    assert [l["text"] for l in lines] == ["تم التحويل بنجاح"]


@pytest.mark.parametrize("latin, score, asks", [
    ("613301756820", 1.0, False), ("170 EGP", .98, False), (".150.00", .94, True), ("150.00", 1.0, True), ("Jl", .41, True)])
def test_the_arabic_reader_is_asked_only_when_needed(latin, score, asks):
    assert V.needs_arabic(latin, score) is asks


def test_an_amount_and_its_currency_word_found_apart_are_joined():
    rows = [("المبلغ", .4, .28), ("100.00", .3, .32), ("جم", .2, .322), ("0.50", .1, .84)]
    lines = V.join_currency([{"text": t, "x": x, "y": y, "w": .1, "h": .03} for t, x, y in rows])
    assert [l["text"] for l in lines] == ["المبلغ", "100.00 جنيه", "0.50"]


def test_two_readers_with_different_amounts_give_no_amount():
    assert V.best_text("180.00", .80, "150.00 ج.م") == V.UNREAD


def test_a_broken_reader_is_reported_as_not_read(monkeypatch):
    monkeypatch.setattr(V, "read_lines", lambda _: (_ for _ in ()).throw(RuntimeError("no model")))
    result = V.ServerOcrAnalyzer().analyze(b"x", "image/png", None)
    assert (result.status, result.extraction) == ("failed", None)


@pytest.mark.parametrize("platform, reader", [("darwin", "LocalOcrAnalyzer"), ("linux", "ServerOcrAnalyzer")])
def test_the_free_mode_uses_the_reader_of_the_machine(monkeypatch, settings, db, platform, reader):
    from dataclasses import replace

    from app.analysis import build_analyzer
    monkeypatch.setattr("sys.platform", platform)
    assert type(build_analyzer(replace(settings, analysis_mode="local"), db)).__name__ == reader


def test_the_free_mode_needs_its_programs_on_a_server(monkeypatch):
    from app.config import load_settings, need_reader
    monkeypatch.setattr("sys.platform", "linux")
    monkeypatch.setenv("ANALYSIS_MODE", "local")
    monkeypatch.setattr("app.config.has_server_reader", lambda: False)
    settings = load_settings()  # sending a shop to its server, or installing its workflows, reads no pictures
    with pytest.raises(SystemExit, match="--reader"):
        need_reader(settings)
    monkeypatch.setattr("app.config.has_server_reader", lambda: True)
    need_reader(settings)
    settings.analysis_mode = "simulation"
    monkeypatch.setattr("app.config.has_server_reader", lambda: False)
    need_reader(settings)
