"""Limiti di rischio, identici nel backtest e dal vivo."""
from datetime import datetime, timedelta
from math import floor


def blocked(r, equity_start, day_pnl, day_trades):
    if day_trades >= r["max_trade_giorno"]:
        return "numero massimo di trade raggiunto"
    if budget(r, equity_start, day_pnl) <= 0:
        return "perdita massima giornaliera raggiunta"
    return None


def budget(r, equity_start, day_pnl):
    """Rischio concesso al prossimo trade: mai oltre ciò che resta del limite giornaliero."""
    left = equity_start * r["perdita_max_giornaliera_pct"] / 100 + min(day_pnl, 0)
    return max(0.0, min(equity_start * r["rischio_per_trade_pct"] / 100, left))


def size(money, loss_per_lot, step):
    """Arrotonda sempre per difetto; 0 = lo stop è troppo largo per il rischio scelto."""
    return round(floor(money / loss_per_lot / step + 1e-9) * step, 8) if loss_per_lot > 0 else 0.0


def flat_time(t, at):
    x = datetime.combine(t.date(), at)
    return x if x > t else x + timedelta(days=1)
