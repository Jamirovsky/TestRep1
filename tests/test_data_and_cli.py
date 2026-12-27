import http.client
import io
import json

import numpy as np
import pytest

from tradebrain import data
from tradebrain.cli import main
from tradebrain.data import DataError, read_csv, synthetic, write_csv


def test_csv_round_trip(tmp_path):
    bars = synthetic("S", 1, n=100)
    write_csv(bars, tmp_path / "S.csv")
    back = read_csv(tmp_path / "S.csv")
    for k in ("ts", "open", "high", "low", "close", "volume"):
        np.testing.assert_array_equal(getattr(back, k), getattr(bars, k))


@pytest.mark.parametrize("content, complaint", [
    ("a,b\n1,2\n", "precisa das colunas"),
    ("date,open,high,low,close\n", "não tem linhas"),
    ("date,open,high,low,close\n2020-01-01,1,1,1,x\n", "linha 2"),
    ("date,open,high,low,close\nsoon,1,1,1,1\n", "data ilegível"),
    ("date,open,high,low,close\n2020-01-01,1,1,1,1\n2020-01-01,1,1,1,1\n", "únicas"),
    ("date,open,high,low,close\n2020-01-01,1,1,1,1\n2020-01-02,1,1,1,-1\n", "positivos"),
    ("date,open,high,low,close\n2020-01-01,1,1,1,1\n2020-01-02,1,1,1,nan\n", "positivos"),
    ("date,open,high,low,close\n2020-01-01,1,1,1,1\n2020-01-02,5,2,1,4\n", "high/low"),
])
def test_bad_csv_is_refused_with_a_reason(tmp_path, content, complaint):
    path = tmp_path / "X.csv"
    path.write_text(content)
    with pytest.raises(DataError, match=complaint):
        read_csv(path)


def test_yahoo_adjusts_prices_and_drops_the_bar_still_trading(monkeypatch):
    day, now = 86400, 1_700_000_000
    ts = [now - 2 * day, now - day, now - 3600]
    reply = {"chart": {"result": [{
        "meta": {"gmtoffset": 0, "currentTradingPeriod": {"regular": {"start": now - 3600, "end": now + 3600}}}, "timestamp": ts,
        "indicators": {"quote": [{"open": [100, 50, 51], "high": [102, 52, 52], "low": [98, 48, 50], "close": [100, 50, 51],
                                  "volume": [1, 2, 3]}], "adjclose": [{"adjclose": [50, 50, 51]}]}}]}}
    monkeypatch.setattr(data, "_get_json", lambda url: reply)
    monkeypatch.setattr(data.time, "time", lambda: now)
    bars = data.fetch_yahoo("X", "1d", 0)
    assert list(bars.close) == [50, 50] and list(bars.high) == [51, 52]
    monkeypatch.setattr(data.time, "time", lambda: now + 7200)
    assert len(data.fetch_yahoo("X", "1d", 0)) == 3


def test_binance_pages_and_drops_the_unfinished_bar(monkeypatch):
    kline = lambda i: [i * 1000, "1", "2", "0.5", "1.5", "10", i * 1000 + 999]
    pages = [[kline(i) for i in range(1, 1001)], [kline(i) for i in range(1001, 1011)]]
    asked = []
    monkeypatch.setattr(data, "_get_json", lambda url: asked.append(url) or pages[len(asked) - 1])
    monkeypatch.setattr(data.time, "time", lambda: 1010.5)
    bars = data.fetch_binance("BTCUSDT", "1h", 1)
    assert len(bars) == 1009 and len(asked) == 2 and "startTime=1000001" in asked[1]


@pytest.mark.parametrize("trouble", [ConnectionResetError("reset"), http.client.IncompleteRead(b"{"), None])
def test_a_download_cut_off_halfway_is_tried_again_then_reported(monkeypatch, trouble):
    class Reply(io.BytesIO):
        def read(self, *args):
            if trouble:
                raise trouble
            return super().read(*args)

    replies = [Reply(b"<html>") for _ in range(4)]
    monkeypatch.setattr(data.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(data.urllib.request, "urlopen", lambda *args, **kw: replies.pop())
    with pytest.raises(DataError, match="a transferência falhou"):
        data._get_json("https://example.com")
    assert not replies


def test_updating_crypto_downloads_only_what_is_new(ws, monkeypatch):
    whole, asked = synthetic("BTCUSDT", 1, n=900), []
    fetch = lambda upto: lambda source, symbols, interval, start: [asked.append(start) or data.Bars("BTCUSDT", *(
        getattr(whole, k)[:upto][whole.ts[:upto] >= start] for k in ("ts", *data.FIELDS)))]
    monkeypatch.setattr(data, "fetch", fetch(890))
    ws.fetch("coins", "binance", ["BTCUSDT"], "1d", "2000-01-01")
    assert ws.update("coins") == {"BTCUSDT": 0}
    monkeypatch.setattr(data, "fetch", fetch(900))
    assert ws.update("coins") == {"BTCUSDT": 10} and asked[-1] >= whole.ts[880]
    np.testing.assert_allclose(ws.lab("coins").full[0].close, whole.close, rtol=1e-6)


@pytest.mark.parametrize("source, symbols, interval", [("yahoo", ["../x"], "1d"), ("yahoo", ["SPY"], "1h"), ("nasa", ["SPY"], "1d")])
def test_fetch_checks_its_arguments_before_calling_out(monkeypatch, source, symbols, interval):
    monkeypatch.setattr(data, "_get_json", lambda url: pytest.fail("should not download"))
    with pytest.raises(DataError):
        data.fetch(source, symbols, interval, 0)


def test_command_line_end_to_end(tmp_path, capsys):
    def run(*args, code=0):
        assert main(["--home", str(tmp_path / "home"), *args]) == code
        out = capsys.readouterr()
        return out.out if code == 0 else out.err

    for i in range(2):
        write_csv(synthetic(f"S{i}", i, n=900), tmp_path / f"S{i}.csv")
    assert "Dados selados a partir de" in run("data", "import", "mine", str(tmp_path / "S0.csv"), str(tmp_path / "S1.csv"))
    assert "Pesquisa 1 em mine" in run("research", "-u", "mine", "--generations", "2", "--batch", "10", "--seed", "1")
    listing = run("list", "-u", "mine")
    sid = listing.splitlines()[2].split()[0]
    assert "quando: " in run("show", sid)
    spec = json.loads(run("show", sid, "--json"))
    (tmp_path / "s.json").write_text(json.dumps(spec))
    assert sid in run("add", str(tmp_path / "s.json"), "-u", "mine")
    assert "aberta" in run("paper", "start", sid, "-u", "mine")
    assert "vale 10\u00a0000" in run("paper", "status")
    assert "pontuação face à média" in run("lessons", "-u", "mine")
    assert "remember this" in run("journal", "-u", "mine", "--note", "remember this")
    assert "nenhum mercado 'nope'" in run("list", "-u", "nope", code=1)
    assert "nenhuma estratégia" in run("show", "ffffffffff", code=1)
