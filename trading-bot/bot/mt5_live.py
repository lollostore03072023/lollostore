"""Collegamento a MetaTrader 5 (solo Windows, terminale aperto e connesso).

Gli ordini partono solo su conti DEMO: su un conto reale il bot si rifiuta.
"""
import logging
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import risk
from .engine import Bar, Engine, trading_day

log = logging.getLogger("bot")
HISTORY = 90_000  # circa 65 giorni di M1, servono per il bias giornaliero


class Live:
    def __init__(self, cfg, mt5, send_orders):
        self.cfg, self.mt5, self.send = cfg, mt5, send_orders
        self.shift = timedelta(hours=cfg["mt5"]["ore_server_meno_et"])
        self.magic = cfg["mt5"]["magic"]
        self.engines, self.by_symbol = {}, {}
        self.last = {}
        for p in cfg["piano"]:
            self.by_symbol.setdefault(p.simbolo_mt5 or p.simbolo, []).append(p)

    # MT5 esprime l'ora del server come se fosse UTC.
    def to_et(self, ts):
        return datetime.fromtimestamp(int(ts), timezone.utc).replace(tzinfo=None) - self.shift

    def to_server(self, et):
        return (et + self.shift).replace(tzinfo=timezone.utc)

    def now_et(self):
        return datetime.now(ZoneInfo("America/New_York")).replace(tzinfo=None)

    def connect(self):
        m = self.mt5
        if not m.initialize():
            raise SystemExit(f"MT5 non raggiungibile: {m.last_error()}. Apri il terminale e accedi al conto.")
        acc = m.account_info()
        if acc is None:
            raise SystemExit("Nessun conto collegato in MT5.")
        if self.send:
            self._require_demo()
            if acc.margin_mode != m.ACCOUNT_MARGIN_MODE_RETAIL_HEDGING:
                raise SystemExit("Serve un conto demo di tipo 'hedging', dedicato al bot.")
        for sym in self.by_symbol:
            if not m.symbol_select(sym, True):
                raise SystemExit(f"Simbolo {sym} non trovato: correggi simbolo_mt5 in config.toml")

    def _require_demo(self):
        acc = self.mt5.account_info()
        if acc is None or acc.trade_mode != self.mt5.ACCOUNT_TRADE_MODE_DEMO:
            raise SystemExit("Il conto collegato non è DEMO: nessun ordine verrà inviato.")

    def bars(self, sym, count):
        # posizione 1 = ultima candela chiusa
        rates = self.mt5.copy_rates_from_pos(sym, self.mt5.TIMEFRAME_M1, 1, count)
        if rates is None:
            log.warning("%s: dati non disponibili %s", sym, self.mt5.last_error())
            return []
        return [Bar(self.to_et(r["time"]), *(float(r[k]) for k in ("open", "high", "low", "close"))) for r in rates]

    def warmup(self):
        for sym, plans in self.by_symbol.items():
            eng = self.engines[sym] = Engine(plans, self.cfg["strategia"])
            bars = self.bars(sym, HISTORY)
            if not bars:
                raise SystemExit(f"{sym}: storico assente. In MT5 aumenta 'Max barre nel grafico' e riprova.")
            age = self.now_et() - bars[-1].t
            if age < timedelta(0):
                raise SystemExit(f"{sym}: candele nel futuro ({bars[-1].t} ET). Correggi ore_server_meno_et.")
            if age > timedelta(minutes=5):
                log.warning("%s: ultima candela %s ET, ora %s ET. Normale solo a mercato chiuso; "
                            "altrimenti correggi ore_server_meno_et.", sym, bars[-1].t, f"{self.now_et():%Y-%m-%d %H:%M}")
            for b in bars:
                eng.on_bar(b)
            self.last[sym] = bars[-1].t
            log.info("%s: %d candele dal %s, bias giorno/sessione %s", sym, len(bars), bars[0].t, eng.bias())
            if not all(eng.bias()):
                log.warning("%s: bias non definito, storico forse troppo corto", sym)

    def clock_ok(self, bar):
        """Una candela appena chiusa deve avere un'ora ET coerente con l'orologio."""
        age = (self.now_et() - bar.t).total_seconds()
        return 0 <= age <= 180

    def step(self):
        self.close_expired()
        for sym, eng in self.engines.items():
            missing = int((self.now_et() - self.last[sym]).total_seconds() // 60) + 5
            new = [b for b in self.bars(sym, max(5, min(missing, HISTORY))) if b.t > self.last[sym]]
            for b in new:
                sig = eng.on_bar(b)
                self.last[sym] = b.t
                if not sig:
                    continue
                if b is not new[-1] or not self.clock_ok(b):
                    log.warning("%s: segnale scartato, dati in ritardo o fuso errato (candela %s ET)", sym, b.t)
                    continue
                self.handle(sym, sig)

    def handle(self, sym, s):
        log.info("SEGNALE %s %s %s ingresso %.5f stop %.5f target %.5f (%.1fR) - %s", sym, s.model,
                 "LONG" if s.side > 0 else "SHORT", s.entry, s.stop, s.target, s.rr, s.reason)
        if self.send:
            self.open(sym, s)

    def day_state(self):
        """Trade e risultato di oggi, letti da MT5: restano validi anche dopo un riavvio."""
        now = self.now_et()
        start = datetime.combine(trading_day(now), datetime.min.time()) - timedelta(hours=6)
        deals = self.mt5.history_deals_get(self.to_server(start), self.to_server(now + timedelta(days=1)))
        if deals is None:
            return None
        ids = {d.position_id for d in deals if d.magic == self.magic}
        mine = [d for d in deals if d.position_id in ids and d.position_id]
        pnl = sum(d.profit + d.commission + d.swap + getattr(d, "fee", 0.0) for d in mine)
        return pnl, sum(d.entry == self.mt5.DEAL_ENTRY_IN for d in mine)

    def positions(self):
        pos = self.mt5.positions_get()
        return None if pos is None else [p for p in pos if p.magic == self.magic]

    def _filling(self, sym):
        mode = self.mt5.symbol_info(sym).filling_mode  # bit 1 = FOK, bit 2 = IOC
        m = self.mt5
        return m.ORDER_FILLING_FOK if mode & 1 else m.ORDER_FILLING_IOC if mode & 2 else m.ORDER_FILLING_RETURN

    def open(self, sym, s):
        m, r = self.mt5, self.cfg["rischio"]
        self._require_demo()
        pos, state = self.positions(), self.day_state()
        if pos is None or state is None:
            return log.error("Stato del conto non leggibile: ordine non inviato")
        if pos:
            return log.info("Posizione già aperta: segnale ignorato")
        pnl, n = state
        start_eq = m.account_info().balance - pnl
        why = risk.blocked(r, start_eq, pnl, n)
        if why:
            return log.info("Ordine non inviato: %s", why)
        info, tick = m.symbol_info(sym), m.symbol_info_tick(sym)
        if info is None or tick is None:
            return log.error("Prezzo non disponibile")
        kind = m.ORDER_TYPE_BUY if s.side > 0 else m.ORDER_TYPE_SELL
        price = tick.ask if s.side > 0 else tick.bid
        rr = (s.target - price) * s.side / max((price - s.stop) * s.side, 1e-12)
        if (price - s.stop) * s.side <= 0 or rr < self.cfg["strategia"]["rr_min"] * 0.9:
            return log.info("Prezzo già scappato (%.2fR rimasti): ordine non inviato", rr)
        loss = m.order_calc_profit(kind, sym, 1.0, price, s.stop)
        if loss is None:
            return log.error("Rischio non calcolabile: ordine non inviato")
        lots = min(risk.size(risk.budget(r, start_eq, pnl), -loss, info.volume_step), info.volume_max)
        if lots < info.volume_min:
            return log.info("Stop troppo largo per il rischio scelto: ordine non inviato")
        res = m.order_send(dict(
            action=m.TRADE_ACTION_DEAL, symbol=sym, volume=lots, type=kind, price=price,
            sl=round(s.stop, info.digits), tp=round(s.target, info.digits), deviation=20,
            magic=self.magic, comment=s.model, type_time=m.ORDER_TIME_GTC, type_filling=self._filling(sym)))
        if res is None or res.retcode != m.TRADE_RETCODE_DONE:
            return log.error("Ordine rifiutato: %s", res or m.last_error())
        log.info("ORDINE ESEGUITO %s %.2f lotti a %.5f", sym, res.volume, res.price)

    def close_expired(self):
        if not self.send:
            return
        m, now = self.mt5, self.now_et()
        for p in self.positions() or []:
            opened = self.to_et(p.time)
            plans = self.by_symbol.get(p.symbol, [])
            # con più piani sullo stesso simbolo vale la chiusura più vicina
            ends = [risk.flat_time(opened, q.chiusura_forzata) for q in plans]
            if not ends or now < min(ends):
                continue
            self._require_demo()
            tick = m.symbol_info_tick(p.symbol)
            if tick is None:
                continue
            buy = p.type == m.POSITION_TYPE_BUY
            res = m.order_send(dict(
                action=m.TRADE_ACTION_DEAL, symbol=p.symbol, volume=p.volume, position=p.ticket,
                type=m.ORDER_TYPE_SELL if buy else m.ORDER_TYPE_BUY, price=tick.bid if buy else tick.ask,
                deviation=50, magic=self.magic, comment="orario", type_time=m.ORDER_TIME_GTC,
                type_filling=self._filling(p.symbol)))
            ok = res is not None and res.retcode == m.TRADE_RETCODE_DONE
            log.log(logging.INFO if ok else logging.ERROR, "Chiusura a orario %s: %s", p.symbol, "ok" if ok else res)

    def run(self):
        self.connect()
        self.warmup()
        log.info("Bot attivo: %s. Ctrl+C per fermarlo.", "ordini su conto DEMO" if self.send else "solo segnali")
        while True:
            self.step()
            time.sleep(2)
