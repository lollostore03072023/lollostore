import random
from dataclasses import replace
from datetime import datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from bot import backtest, risk
from bot.config import load
from bot.engine import Bar, Engine, Level, Signal, bucket
from bot.mt5_live import Live

CFG = Path(__file__).parents[1] / "config.toml"


@pytest.fixture
def cfg():
    return load(CFG)


def walk(days=60, seed=1):
    """Prezzi casuali: verificano i meccanismi, non la redditività."""
    rnd, p, t, out = random.Random(seed), 20000.0, datetime(2026, 3, 1, 18), []
    for _ in range(days * 1440):
        if not (t.hour == 17 or t.weekday() == 5 or (t.weekday() == 4 and t.hour >= 17) or (t.weekday() == 6 and t.hour < 18)):
            o = p
            pts = [o := p] + [p := p + rnd.gauss(0, 4) for _ in range(4)]
            out.append(Bar(t, pts[0], max(pts), min(pts), pts[-1]))
        t += timedelta(minutes=1)
    return out


# ---- motore: scenario costruito a mano ------------------------------------
def scenario(cfg, model, side=1, daily=None, **kw):
    """Tocco di un livello alle 9:35, poi zig-zag a M5; restituisce il primo segnale."""
    plan = replace_plan(cfg["piano"][0], modelli=[model], **kw)
    e = Engine([plan], cfg["strategia"])
    e.st[1440].trend, e.st[240].trend = (side if daily is None else daily), side
    # chiusure M5 (viste da long); estremi = corpo +/- 1
    path = [120, 122, 124, 121, 118, 114, 110, 113, 116, 112, 106, 99, 104, 110, 119, 123, 126, 122, 119, 121, 128, 131]
    f = lambda x: x if side > 0 else 200 - x
    e.levels = [Level(side, f(100), f(100), 240, "test"), Level(-side, f(200), f(200), 240, "target")]
    t, prev = datetime(2026, 3, 10, 8, 40), 121
    for c in path:
        for i in range(5):
            a, b = prev + (c - prev) * i / 5, prev + (c - prev) * (i + 1) / 5
            hi, lo = max(a, b) + (i == 4), min(a, b) - (i == 4)
            bar = Bar(t, f(a), max(f(hi), f(lo)), min(f(hi), f(lo)), f(b))
            e.levels = [l for l in e.levels if l.name in ("test", "target")]
            s = e.on_bar(bar)
            if s:
                return s
            t += timedelta(minutes=1)
        prev = c


def replace_plan(p, **kw):
    q = object.__new__(type(p))
    q.__dict__.update({**p.__dict__, **kw})
    return q


@pytest.mark.parametrize("side", [1, -1])
def test_modelli_in_ordine_di_conferma(cfg, side):
    beta, gamma, delta = (scenario(cfg, m, side) for m in ("beta", "gamma", "delta"))
    assert beta.time.time() == time(9, 55)  # chiusura a 119, oltre lo swing a 117
    assert gamma.time.time() == time(10, 25)  # chiusura a 128, oltre lo swing a 127
    assert beta.time < delta.time <= gamma.time
    f = lambda x: x if side > 0 else 200 - x
    assert beta.stop == pytest.approx(f(98 - 2))  # estremo della manipolazione + buffer
    assert beta.side == side and beta.rr == pytest.approx(3)
    assert abs(delta.entry - delta.stop) < abs(gamma.entry - gamma.stop)


def test_alpha_punta_al_livello_opposto(cfg):
    e = Engine([replace_plan(cfg["piano"][0], modelli=["alpha"])], cfg["strategia"])
    e.st[1440].trend = e.st[240].trend = 1
    e.levels = [Level(1, 100, 100, 240, "test"), Level(-1, 150, 150, 240, "target")]
    t, sig = datetime(2026, 3, 10, 9, 40), []
    for o, h, l, c in [(112, 113, 110, 111), (111, 111, 104, 104), (104, 105, 99, 101), (101, 108, 101, 107), (107, 112, 107, 111)]:
        sig.append(e.on_bar(Bar(t, o, h, l, c)))
        t += timedelta(minutes=1)
    assert sig[:4] == [None] * 4 and sig[4].model == "alpha" and sig[4].target == 150 and sig[4].stop == 97


def test_bias(cfg):
    assert scenario(cfg, "beta", daily=-1) is None  # discordanti: beta non basta
    assert scenario(cfg, "gamma", daily=-1).model == "gamma"
    assert scenario(cfg, "gamma", daily=-1, gruppo="fx") is None
    assert scenario(cfg, "beta", daily=0) is None  # murky


def test_fuori_finestra(cfg):
    assert scenario(cfg, "beta", finestra=(time(10, 30), time(11))) is None


def test_candele_ancorate_alle_18():
    assert bucket(datetime(2026, 3, 10, 17, 59), 1440) == datetime(2026, 3, 9, 18)
    assert bucket(datetime(2026, 3, 10, 9, 59), 240) == datetime(2026, 3, 10, 6)


def test_nessuna_informazione_futura(cfg):
    """Togliendo le candele successive a un segnale, il segnale non deve cambiare."""
    def signals(bs):
        e = Engine(cfg["piano"], cfg["strategia"])
        return [s for s in map(e.on_bar, bs) if s]
    checked = 0
    for seed in range(1, 5):
        bars = walk(40, seed)
        full = signals(bars)
        for i in (0, len(full) // 2):
            if i < len(full):
                again = signals([b for b in bars if b.t < full[i].time])
                assert again == full[:i + 1]
                checked += 1
    assert checked > 3


# ---- rischio e backtest ---------------------------------------------------
def test_backtest_rispetta_i_limiti(cfg):
    trades = [t for seed in (1, 2, 3) for t in backtest.run(walk(seed=seed), cfg["piano"], cfg)]
    assert len(trades) > 10
    for t in trades:
        assert time(9, 35) <= t["apertura"].time() <= time(11)
        assert t["chiusura"].time() <= time(14)
        assert t["pnl"] > -0.0065 * 60000
    one = backtest.run(walk(seed=1), cfg["piano"], cfg)
    days = [t["apertura"].date() for t in one]
    assert max(days.count(d) for d in days) <= 2


def test_rischio(cfg):
    r = cfg["rischio"]
    assert risk.budget(r, 50000, 0) == 250
    assert risk.budget(r, 50000, -400) == 100
    assert risk.blocked(r, 50000, -500, 1) and risk.blocked(r, 50000, 0, 2)
    assert risk.size(250, 104, 1) == 2 and risk.size(50, 104, 1) == 0


def test_config_segue_il_playbook(cfg, tmp_path):
    src = CFG.read_text()
    for a, b in [('"newyork"', '"london"'), ("timeframe = 5", "timeframe = 7"), ('"14:00"\n', '"14:00"\nerrore = 1\n')]:
        f = tmp_path / "c.toml"
        f.write_text(src.replace(a, b))
        with pytest.raises((ValueError, TypeError)):
            load(f)


# ---- MT5 simulato ---------------------------------------------------------
class FakeMT5:
    ACCOUNT_TRADE_MODE_DEMO, ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 0, 2
    TIMEFRAME_M1 = 1
    ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
    POSITION_TYPE_BUY, DEAL_ENTRY_IN = 0, 0
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    TRADE_ACTION_DEAL, ORDER_TIME_GTC, TRADE_RETCODE_DONE = 1, 0, 10009

    def __init__(self, mode=0):
        self.mode, self.sent, self.pos, self.deals = mode, [], [], []

    def initialize(self): return True
    def last_error(self): return (0, "")
    def symbol_select(self, *a): return True
    def account_info(self): return NS(trade_mode=self.mode, margin_mode=2, balance=50000.0)
    def symbol_info(self, s): return NS(filling_mode=2, volume_step=0.1, volume_min=0.1, volume_max=50, digits=2)
    def symbol_info_tick(self, s): return NS(ask=20000.5, bid=20000.0)
    def order_calc_profit(self, k, s, v, a, b): return (b - a) * (1 if k == 0 else -1) * v
    def positions_get(self): return self.pos
    def history_deals_get(self, a, b): return self.deals

    def order_send(self, r):
        self.sent.append(r)
        return NS(retcode=10009, volume=r["volume"], price=r["price"])


@pytest.fixture
def sig(cfg):
    return Signal(datetime(2026, 3, 10, 10), cfg["piano"][0], "beta", 1, 20000, 19950, 20120, "test")


def live(cfg, mt5, send=True):
    x = Live(cfg, mt5, send)
    x.now_et = lambda: datetime(2026, 3, 10, 10)
    return x


def test_ordine_demo(cfg, sig):
    m = FakeMT5()
    live(cfg, m).handle("USTEC", sig)
    o, = m.sent
    assert o["sl"] == 19950 and o["tp"] == 20120 and o["volume"] == pytest.approx(4.9)  # 250 / 50.5


@pytest.mark.parametrize("mode", [1, 2])
def test_conto_reale_rifiutato(cfg, sig, mode):
    m = FakeMT5(mode)
    with pytest.raises(SystemExit):
        live(cfg, m).connect()
    with pytest.raises(SystemExit):
        live(cfg, m).handle("USTEC", sig)
    assert not m.sent


def test_solo_segnali_non_invia(cfg, sig):
    m = FakeMT5(1)
    x = live(cfg, m, send=False)
    x.connect()
    x.handle("USTEC", sig)
    x.close_expired()
    assert not m.sent


def test_blocchi_dal_vivo(cfg, sig):
    m = FakeMT5()
    mine = cfg["mt5"]["magic"]
    deal = lambda pid, entry, pnl, magic: NS(position_id=pid, entry=entry, profit=pnl, commission=0, swap=0, magic=magic)
    m.deals = [deal(1, 0, 0, mine), deal(1, 1, -600, 0)]  # stop: il deal di uscita può non avere il magic
    live(cfg, m).handle("USTEC", sig)
    m.deals, m.pos = [], [NS(magic=mine)]
    live(cfg, m).handle("USTEC", sig)
    m.pos = None
    live(cfg, m).handle("USTEC", sig)
    assert not m.sent


def test_chiusura_a_orario(cfg):
    m = FakeMT5()
    x = live(cfg, m)
    opened = x.to_server(datetime(2026, 3, 10, 10)).timestamp()
    m.pos = [NS(magic=cfg["mt5"]["magic"], time=opened, symbol="USTEC", type=0, volume=1.0, ticket=7)]
    x.close_expired()
    assert not m.sent
    x.now_et = lambda: datetime(2026, 3, 10, 14)
    x.close_expired()
    assert m.sent[0]["position"] == 7 and m.sent[0]["type"] == 1


def test_fuso_errato_scarta(cfg):
    x = live(cfg, FakeMT5())
    assert x.clock_ok(Bar(datetime(2026, 3, 10, 9, 59), 1, 1, 1, 1))
    assert not x.clock_ok(Bar(datetime(2026, 3, 10, 8, 59), 1, 1, 1, 1))
    assert not x.clock_ok(Bar(datetime(2026, 3, 10, 10, 59), 1, 1, 1, 1))


def test_fuso_errato_blocca_avvio(cfg, monkeypatch):
    x = live(cfg, FakeMT5())
    monkeypatch.setattr(x, "bars", lambda *a: [Bar(datetime(2026, 3, 10, 11, 59), 1, 1, 1, 1)])
    with pytest.raises(SystemExit):
        x.warmup()
