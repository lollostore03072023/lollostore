"""Motore delle regole. Riceve candele M1 chiuse, una alla volta (ora ET senza fuso).

Lo stesso motore gira nel backtest e dal vivo, e vede solo candele già chiuse:
non può quindi usare informazioni future.
"""
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .config import LOWER_TF, SESSIONS, in_window

EPOCH = datetime(2000, 1, 1)
OFFSET = {240: 120, 1440: 1080}  # il giorno di trading inizia alle 18:00 ET


@dataclass
class Bar:
    t: datetime  # apertura
    open: float
    high: float
    low: float
    close: float


@dataclass
class Level:
    side: int  # +1 supporto, -1 resistenza
    lo: float
    hi: float
    tf: int
    name: str


@dataclass
class Setup:
    side: int
    level: Level
    tap: datetime
    extreme: float
    shifts: dict = field(default_factory=dict)  # tf -> [numero, ora del primo, estremo successivo]
    used: bool = False


@dataclass
class Signal:
    time: datetime
    plan: object
    model: str
    side: int
    entry: float
    stop: float
    target: float
    reason: str

    @property
    def rr(self):
        return abs(self.target - self.entry) / abs(self.entry - self.stop)


def bucket(t, tf):
    m = int((t - EPOCH).total_seconds() // 60)
    off = OFFSET.get(tf, 0)
    return EPOCH + timedelta(minutes=(m - off) // tf * tf + off)


def trading_day(t):
    return (t + timedelta(hours=6)).date()


class Structure:
    """Swing (2 candele per lato), rotture di struttura e FVG di un timeframe."""

    def __init__(self, tf):
        self.tf = tf
        self.bars = deque(maxlen=5)
        self.swing = {1: None, -1: None}  # +1 massimo, -1 minimo: (prezzo, ora)
        self.trend = 0
        self.gaps = deque(maxlen=20)  # (direzione, lo, hi, ora di chiusura)
        self.broken = None  # (direzione, ora dello swing rotto) sull'ultima candela
        self.engulf = 0
        self.new_swings = []
        self.new_gap = None

    def add(self, b):
        self.broken, self.engulf, self.new_swings, self.new_gap = None, 0, [], None
        for d in (1, -1):
            s = self.swing[d]
            if s and (b.close - s[0]) * d > 0:
                self.trend, self.broken, self.swing[d] = d, (d, s[1]), None
        if self.bars:
            p = self.bars[-1]
            for d in (1, -1):
                if (p.close - p.open) * d < 0 and (b.close - p.open) * d > 0 and (b.open - p.close) * d <= 0:
                    self.engulf = d
        self.bars.append(b)
        if len(self.bars) >= 3:
            a, close = self.bars[-3], b.t + timedelta(minutes=self.tf)
            if b.low > a.high:
                self.new_gap = (1, a.high, b.low, close)
            elif b.high < a.low:
                self.new_gap = (-1, b.high, a.low, close)
            if self.new_gap:
                self.gaps.append(self.new_gap)
        if len(self.bars) == 5:
            l1, l2, m, r1, r2 = self.bars
            if m.high > max(l1.high, l2.high) and m.high >= max(r1.high, r2.high) and b.close <= m.high:
                self.swing[1] = (m.high, m.t)
                self.new_swings.append((-1, m.high))
            if m.low < min(l1.low, l2.low) and m.low <= min(r1.low, r2.low) and b.close >= m.low:
                self.swing[-1] = (m.low, m.t)
                self.new_swings.append((1, m.low))


class Engine:
    TFS = (1, 5, 15, 60, 240, 1440)

    def __init__(self, plans, strategy):
        self.plans, self.cfg = plans, strategy
        self.st = {tf: Structure(tf) for tf in self.TFS}
        self.partial = {}
        self.levels = []
        self.setups = {}
        self.sess = {}
        self.last = None

    # ---- ingresso dati -------------------------------------------------
    def on_bar(self, b):
        """Elabora una candela M1 chiusa e restituisce un Signal oppure None."""
        if self.last and b.t <= self.last:
            return None
        self.last = b.t
        # Dopo un buco nei dati, chiude prima le candele rimaste in sospeso.
        for tf in self.TFS[1:]:
            p = self.partial.get(tf)
            if p and p.t != bucket(b.t, tf):
                self._close(tf, self.partial.pop(tf))
        self._session_levels(b)
        self._taps(b)
        closed = [1]
        self._close(1, b)
        end = b.t + timedelta(minutes=1)
        for tf in self.TFS[1:]:
            start = bucket(b.t, tf)
            p = self.partial.get(tf)
            if p is None:
                p = self.partial[tf] = Bar(start, b.open, b.high, b.low, b.close)
            else:
                p.high, p.low, p.close = max(p.high, b.high), min(p.low, b.low), b.close
            if end == start + timedelta(minutes=tf):
                self._close(tf, self.partial.pop(tf))
                closed.append(tf)
        return self._signals(b, end, closed)

    def _close(self, tf, bar):
        if tf == 1440 and bar.t.weekday() == 5:
            return  # frammento della domenica (FX): non è una vera giornata
        s = self.st[tf]
        s.add(bar)
        # Un Key Level è perso quando una candela del suo timeframe chiude oltre.
        gone = lambda l: l.tf == tf and (bar.close < l.lo if l.side > 0 else bar.close > l.hi)
        self.levels = [l for l in self.levels if not gone(l)]
        for d in [d for d, x in self.setups.items() if gone(x.level)]:
            del self.setups[d]
        if tf in (15, 60):
            for side, price in s.new_swings:
                self._add_level(side, price, price, tf, f"swing {tf}m")
            if s.new_gap:
                d, lo, hi, _ = s.new_gap
                self._add_level(d, lo, hi, tf, f"FVG {tf}m")
        if tf == 1440:
            self._add_level(-1, bar.high, bar.high, 60, "massimo giorno prec.")
            self._add_level(1, bar.low, bar.low, 60, "minimo giorno prec.")
        end = bar.t + timedelta(minutes=tf)
        for d, x in self.setups.items():
            if end <= x.tap:
                continue
            hit = s.broken and s.broken[0] == d
            if not hit and self.cfg["conferma"] == "entrambi":
                hit = s.engulf == d
            if hit:
                if tf in x.shifts:
                    x.shifts[tf][0] += 1
                else:
                    x.shifts[tf] = [1, end, None]

    def _add_level(self, *a):
        self.levels.append(Level(*a))
        if len(self.levels) > 400:
            del self.levels[0]

    def _session_levels(self, b):
        for name in ("asia", "london"):
            inside = in_window(b.t.time(), *SESSIONS[name])
            r = self.sess.get(name)
            if r and (not inside or trading_day(b.t) != r[0]):
                self._add_level(-1, r[1], r[1], 15, f"massimo {name}")
                self._add_level(1, r[2], r[2], 15, f"minimo {name}")
                del self.sess[name]
                r = None
            if inside:
                hi, lo = (max(r[1], b.high), min(r[2], b.low)) if r else (b.high, b.low)
                self.sess[name] = (trading_day(b.t), hi, lo)

    def _taps(self, b):
        expiry = timedelta(minutes=self.cfg["scadenza_setup_min"])
        for d in list(self.setups):
            x = self.setups[d]
            if b.t - x.tap > expiry:
                del self.setups[d]
                continue
            ext = b.low if d > 0 else b.high
            if (x.extreme - ext) * d > 0:  # nuovo estremo: la conferma precedente è fallita
                x.extreme, x.shifts = ext, {}
            for v in x.shifts.values():
                v[2] = ext if v[2] is None else (min if d > 0 else max)(v[2], ext)
        # Solo il primo tocco di un livello conta; dopo, il livello è consumato.
        hit = [l for l in self.levels if (b.low <= l.hi if l.side > 0 else b.high >= l.lo)]
        if not hit:
            return
        self.levels = [l for l in self.levels if l not in hit]
        t = b.t.time()
        if not any(in_window(t, SESSIONS[p.sessione][0], p.finestra[1]) for p in self.plans):
            return
        for l in hit:
            x = self.setups.get(l.side)
            ext = b.low if l.side > 0 else b.high
            if x and not x.used:
                x.level, x.tap = l, b.t
            else:
                self.setups[l.side] = Setup(l.side, l, b.t, ext)

    # ---- decisione -----------------------------------------------------
    def bias(self):
        return self.st[self.cfg["bias_giornaliero_tf"]].trend, self.st[self.cfg["bias_sessione_tf"]].trend

    def _signals(self, b, now, closed):
        daily, sess = self.bias()
        if not daily or not sess:  # bias "murky": si resta fuori
            return None
        x = self.setups.get(sess)
        if not x or x.used:
            return None
        for p in self.plans:
            if not in_window(now.time(), *p.finestra):
                continue
            aligned = daily == sess
            if not aligned and p.gruppo != "indici":
                continue
            for m in p.modelli:
                # Bias discordanti: serve più conferma, quindi solo gamma e delta.
                if not aligned and m not in ("gamma", "delta"):
                    continue
                ref = self._trigger(m, p, x, b, now, closed)
                sig = ref is not None and self._build(m, p, x, b.close, ref, now, aligned)
                if sig:
                    x.used = True
                    return sig
        return None

    def _trigger(self, m, p, x, b, now, closed):
        """Riferimento per lo stop se il modello scatta su questa candela, altrimenti None."""
        d, tf = x.side, p.timeframe
        if m == "alpha":
            tf = 1 if p.gruppo == "indici" else 5
            if tf not in closed:
                return None
            since = x.tap - timedelta(minutes=30 * tf)
            gaps = [g for g in self.st[tf].gaps if g[0] == -d and since <= g[3] < now]
            if not gaps:
                return None
            edge = gaps[-1][2] if d > 0 else gaps[-1][1]
            prev = self.st[tf].bars[-2].close
            return x.extreme if (b.close - edge) * d > 0 >= (prev - edge) * d else None
        shift = x.shifts.get(tf)
        if not shift:
            return None
        if m in ("beta", "gamma"):
            s = self.st[tf]
            now_hit = (s.broken and s.broken[0] == d) or (self.cfg["conferma"] == "entrambi" and s.engulf == d)
            return x.extreme if tf in closed and now_hit and shift[0] == (1 if m == "beta" else 2) else None
        low = LOWER_TF[tf]
        br = self.st[low].broken
        # delta: dopo lo shift, ritracciamento sul TF inferiore e rottura del massimo che lo precede
        if low in closed and now > shift[1] and br and br[0] == d and br[1] >= shift[1] - timedelta(minutes=low):
            return shift[2]
        return None

    def _build(self, m, p, x, entry, ref, now, aligned):
        d = x.side
        dist = (entry - ref) * d * (1 + p.allargamento_stop) + p.buffer_stop
        if (entry - ref) * d <= 0 or dist <= 0:
            return None
        # distanza dal bordo più vicino dei Key Level opposti ancora intatti
        found = sorted(l.lo - entry if d > 0 else entry - l.hi for l in self.levels if l.side == -d)
        found = [f for f in found if f > 0]
        if m == "gamma" and found and found[0] < dist:
            return None  # troppo vicino al target
        good = [f for f in found if f >= self.cfg["rr_min"] * dist]
        if not good:
            return None  # nessun target valido: niente trade
        reward = good[0] if m == "alpha" else min(good[0], self.cfg["rr_max"] * dist)
        why = f"{x.level.name} toccato {x.tap:%H:%M}, bias {'allineati' if aligned else 'discordanti'}"
        return Signal(now, p, m, d, entry, entry - d * dist, entry + d * reward, why)
