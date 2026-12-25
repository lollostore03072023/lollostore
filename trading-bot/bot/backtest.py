"""Simulazione su dati storici M1 in CSV: time,open,high,low,close (ora ET)."""
import csv
from datetime import datetime

from . import risk
from .engine import Bar, Engine, trading_day


def read_csv(path):
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            t = datetime.fromisoformat(r["time"])
            if t.tzinfo:
                raise ValueError("Gli orari del CSV devono essere in ora di New York, senza fuso")
            yield Bar(t, *(float(r[k]) for k in ("open", "high", "low", "close")))


def run(bars, plans, cfg):
    eng, r = Engine(plans, cfg["strategia"]), cfg["rischio"]
    equity = r["capitale_backtest"]
    trades, pos, pending, day = [], None, None, None
    start_eq, day_pnl, n = equity, 0.0, 0

    def close(price, t, why):
        nonlocal equity, day_pnl, pos
        s, lots, entry = pos["sig"], pos["lots"], pos["entry"]
        pnl = ((price - entry) * s.side * s.plan.valore_punto - s.plan.commissione_per_lotto) * lots
        equity += pnl
        day_pnl += pnl
        trades.append(dict(apertura=pos["t"], chiusura=t, simbolo=s.plan.simbolo, sessione=s.plan.sessione,
                           modello=s.model, lato="long" if s.side > 0 else "short", lotti=lots, ingresso=entry,
                           stop=s.stop, target=s.target, uscita=price, esito=why, pnl=round(pnl, 2),
                           R=round(pnl / pos["risk"], 2), motivo=s.reason))
        pos = None

    last = None
    for b in bars:
        if trading_day(b.t) != day:
            day, start_eq, day_pnl, n = trading_day(b.t), equity, 0.0, 0
        if pending:
            s, pending = pending, None
            p, entry = s.plan, b.open + s.side * s.plan.slippage
            per_lot = (entry - s.stop) * s.side * p.valore_punto + p.commissione_per_lotto
            valid = (entry - s.stop) * s.side > 0 and (s.target - entry) * s.side > 0
            late = (b.t - s.time).total_seconds() > 120
            if valid and not late and not risk.blocked(r, start_eq, day_pnl, n):
                lots = risk.size(risk.budget(r, start_eq, day_pnl), per_lot, p.passo_size)
                if lots:
                    pos = dict(sig=s, lots=lots, entry=entry, t=b.t, risk=per_lot * lots,
                               flat=risk.flat_time(b.t, p.chiusura_forzata))
                    n += 1
        if pos:
            s, d = pos["sig"], pos["sig"].side
            slip = s.plan.slippage
            adverse, favor = (b.low, b.high) if d > 0 else (b.high, b.low)
            if b.t >= pos["flat"]:
                close(b.open - d * slip, b.t, "orario")
            elif (adverse - s.stop) * d <= 0:  # se tocca entrambi, si assume lo stop
                worst = min(b.open, s.stop) if d > 0 else max(b.open, s.stop)
                close(worst - d * slip, b.t, "stop")
            elif (favor - s.target) * d >= 0:
                close(s.target, b.t, "target")
        sig = eng.on_bar(b)
        if sig and not pos:
            pending = sig
        last = b
    if pos:
        close(last.close, last.t, "fine dati")
    return trades


def summary(trades, capital):
    if not trades:
        return "Nessun trade."
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = -sum(t["pnl"] for t in trades if t["pnl"] < 0)
    eq = peak = capital
    dd = 0.0
    for t in trades:
        eq += t["pnl"]
        peak = max(peak, eq)
        dd = max(dd, (peak - eq) / peak * 100)
    out = [f"Trade: {len(trades)}  Vincenti: {len(wins) / len(trades):.0%}  "
           f"Media: {sum(t['R'] for t in trades) / len(trades):+.2f}R",
           f"Risultato: {eq - capital:+.2f}  Profit factor: {sum(wins) / losses if losses else float('inf'):.2f}  "
           f"Drawdown max: {dd:.1f}%"]
    for m in sorted({t["modello"] for t in trades}):
        rs = [t["R"] for t in trades if t["modello"] == m]
        out.append(f"  {m}: {len(rs)} trade, {sum(rs) / len(rs):+.2f}R in media")
    if len(trades) < 100:
        out.append("Attenzione: meno di 100 trade, campione troppo piccolo per trarre conclusioni.")
    return "\n".join(out)


def save(trades, path):
    if trades:
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, trades[0])
            w.writeheader()
            w.writerows(trades)
