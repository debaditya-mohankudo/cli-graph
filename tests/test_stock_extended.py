import io
import json
from datetime import datetime

import pytest

from mac.groups import stock


def _reply(*rows):
    return io.BytesIO(json.dumps({"FormattedQuoteResult": {"FormattedQuote": list(rows)}}).encode())


NVDA = {"symbol": "NVDA", "ExtendedMktQuote": {
    "type": "PRE_MKT", "last": "133.00", "change_pct": "+0.14%", "volume": "502,124",
    "last_time": "2026-12-10T01:21:11.905-0500"}}


def _result(session_open=False):
    return {"session_open": session_open, "quotes": [{"ticker": "NVDA", "close": 132.82},
                                                     {"ticker": "BAD", "error": "x"}]}


@pytest.mark.parametrize("clock,session", [
    ("01:21", "overnight"), ("21:00", "overnight"), ("04:00", "pre_market"),
    ("09:30", "regular"), ("16:00", "after_hours"), ("20:00", "overnight")])
def test_session_by_eastern_clock(clock, session):
    assert stock._session(datetime.fromisoformat(f"2026-12-10T{clock}:00")) == session


def test_overnight_print_attached(monkeypatch):
    monkeypatch.setattr(stock.urllib.request, "urlopen", lambda *a, **k: _reply(NVDA))
    nvda, bad = stock._add_extended(_result())["quotes"]
    assert nvda["extended"] == {"price": 133.0, "change_pct": 0.14, "volume": 502124,
                                "time": "2026-12-10T01:21:11-05:00", "session": "overnight", "source": "cnbc"}
    assert "extended" not in bad


def test_cnbc_failure_keeps_regular_quote(monkeypatch):
    def down(*a, **k):
        raise OSError("timed out")
    monkeypatch.setattr(stock.urllib.request, "urlopen", down)
    out = stock._add_extended(_result())
    assert out["extended_error"] == "timed out"
    assert out["quotes"][0]["close"] == 132.82


def test_no_fetch_during_regular_session(monkeypatch):
    monkeypatch.setattr(stock.urllib.request, "urlopen", lambda *a, **k: pytest.fail("fetched"))
    assert stock._add_extended(_result(session_open=True)) == _result(session_open=True)
