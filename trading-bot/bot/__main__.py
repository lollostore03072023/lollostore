import argparse
import csv
import logging

from . import backtest
from .config import load


def main():
    ap = argparse.ArgumentParser(prog="python -m bot")
    ap.add_argument("--config", default="config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("backtest", help="simulazione su CSV M1")
    b.add_argument("csv")
    b.add_argument("--simbolo", help="obbligatorio se in config ci sono più simboli")
    e = sub.add_parser("scarica", help="salva lo storico M1 da MT5 in CSV")
    e.add_argument("--candele", type=int, default=90_000)
    sub.add_parser("segnali", help="dal vivo, solo avvisi")
    sub.add_parser("demo", help="dal vivo, ordini su conto demo")
    a = ap.parse_args()
    cfg = load(a.config)

    if a.cmd == "backtest":
        names = {p.simbolo for p in cfg["piano"]}
        name = a.simbolo or (names.pop() if len(names) == 1 else None)
        plans = [p for p in cfg["piano"] if p.simbolo == name]
        if not plans:
            ap.error("indica --simbolo con uno dei simboli in config.toml")
        trades = backtest.run(backtest.read_csv(a.csv), plans, cfg)
        print(backtest.summary(trades, cfg["rischio"]["capitale_backtest"]))
        backtest.save(trades, "trade_backtest.csv")
        return

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler("bot.log", encoding="utf-8")])
    try:
        import MetaTrader5 as mt5
    except ImportError:
        raise SystemExit("Serve Windows con MetaTrader 5, poi: pip install MetaTrader5 tzdata")
    from .mt5_live import Live
    live = Live(cfg, mt5, a.cmd == "demo")
    try:
        if a.cmd == "scarica":
            live.connect()
            for sym, plans in live.by_symbol.items():
                bars = live.bars(sym, a.candele)
                with open(f"{plans[0].simbolo}.csv", "w", newline="") as f:
                    w = csv.writer(f)
                    w.writerow(["time", "open", "high", "low", "close"])
                    w.writerows((x.t.isoformat(" "), x.open, x.high, x.low, x.close) for x in bars)
                print(f"{plans[0].simbolo}.csv: {len(bars)} candele")
        else:
            live.run()
    except KeyboardInterrupt:
        print("Fermato. Le posizioni aperte mantengono stop e target su MT5, ma non la chiusura a orario.")
    finally:
        mt5.shutdown()


main()
