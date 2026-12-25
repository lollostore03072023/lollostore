"""Lettura della configurazione e controllo rispetto al playbook del trading plan."""
import tomllib
from dataclasses import dataclass
from datetime import time

SESSIONS = {"asia": (time(20), time(0)), "london": (time(3), time(6)), "newyork": (time(7), time(14))}
NA, LIMITED, USABLE, STRONG, BEST = range(5)
MODELS = ("alpha", "beta", "gamma", "delta")
# (gruppo, sessione): (voti alpha/beta/gamma/delta, timeframe d'ingresso ammessi) - Sezione 7 del piano
PLAYBOOK = {
    ("indici", "newyork"): ((STRONG, BEST, USABLE, USABLE), (1, 5, 15, 60)),
    ("indici", "london"): ((NA, BEST, LIMITED, LIMITED), (5, 15, 60)),
    ("indici", "asia"): ((NA, BEST, USABLE, NA), (15, 60)),
    ("fx", "london"): ((LIMITED, BEST, USABLE, USABLE), (5, 15, 60)),
    ("fx", "newyork"): ((USABLE, BEST, USABLE, USABLE), (5, 15, 60)),
    ("fx", "asia"): ((NA, USABLE, NA, LIMITED), (60, 240)),
    ("oro", "london"): ((LIMITED, BEST, USABLE, STRONG), (1, 5, 15, 60)),
    ("oro", "newyork"): ((LIMITED, BEST, USABLE, STRONG), (1, 5, 15, 60)),
    ("oro", "asia"): ((NA, BEST, USABLE, USABLE), (15, 60, 240)),
}
LOWER_TF = {5: 1, 15: 5, 60: 15, 240: 60}


@dataclass
class Plan:
    simbolo: str
    gruppo: str
    sessione: str
    modelli: list
    timeframe: int
    finestra: tuple
    chiusura_forzata: time
    buffer_stop: float
    simbolo_mt5: str = ""
    allargamento_stop: float = 0.0
    consenti_limited: bool = False
    valore_punto: float = 1.0
    passo_size: float = 1.0
    slippage: float = 0.0
    commissione_per_lotto: float = 0.0

    def __post_init__(self):
        self.finestra = tuple(time.fromisoformat(x) for x in self.finestra)
        self.chiusura_forzata = time.fromisoformat(self.chiusura_forzata)
        name = f"{self.simbolo}/{self.sessione}"
        if (self.gruppo, self.sessione) not in PLAYBOOK:
            raise ValueError(f"{name}: gruppo o sessione sconosciuti")
        ratings, tfs = PLAYBOOK[self.gruppo, self.sessione]
        if self.timeframe not in tfs:
            raise ValueError(f"{name}: timeframe {self.timeframe} non previsto dal piano {tfs}")
        for m in self.modelli:
            if m not in MODELS:
                raise ValueError(f"{name}: modello sconosciuto {m}")
            r = ratings[MODELS.index(m)]
            if r == NA or (r == LIMITED and not self.consenti_limited):
                raise ValueError(f"{name}: {m} è {'N/A' if r == NA else 'Limited'} nel piano")
        if "gamma" in self.modelli and self.gruppo != "indici" and self.sessione != "asia" and self.timeframe > 5:
            raise ValueError(f"{name}: per il piano gamma va usato al massimo sul 5min")
        if "delta" in self.modelli and self.timeframe not in LOWER_TF:
            raise ValueError(f"{name}: delta richiede un timeframe inferiore")
        start, end = SESSIONS[self.sessione]
        a, b = self.finestra
        end_m = minutes(end) or 1440
        if not minutes(start) <= minutes(a) < (minutes(b) or 1440) <= end_m:
            raise ValueError(f"{name}: finestra fuori dalla sessione")
        if self.buffer_stop < 0 or self.valore_punto <= 0 or self.passo_size <= 0:
            raise ValueError(f"{name}: valori numerici non validi")


def minutes(t):
    return t.hour * 60 + t.minute


def in_window(t, a, b):
    """Vero se a <= t < b; b = 00:00 significa mezzanotte."""
    return minutes(a) <= minutes(t) < (minutes(b) or 1440)


def load(path):
    with open(path, "rb") as f:
        c = tomllib.load(f)
    c["piano"] = [Plan(**p) for p in c["piano"]]
    r, s = c["rischio"], c["strategia"]
    if not 0 < r["rischio_per_trade_pct"] <= 2:
        raise ValueError("rischio_per_trade_pct deve stare tra 0 e 2")
    if r["perdita_max_giornaliera_pct"] <= 0 or r["max_trade_giorno"] < 1:
        raise ValueError("limiti giornalieri non validi")
    if s["conferma"] not in ("shift", "entrambi"):
        raise ValueError("conferma deve essere 'shift' o 'entrambi'")
    if not 0 < s["rr_min"] <= s["rr_max"]:
        raise ValueError("rr_min deve essere <= rr_max")
    return c
