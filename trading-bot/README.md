# Bot di trading

Applica i modelli α, β, γ, Δ del trading plan, con un collegamento a MetaTrader 5.
**Invia ordini solo su conti demo**: su un conto reale si rifiuta di operare.

## Avvio

Il backtest gira ovunque con Python 3.11+. Per il collegamento serve un PC Windows con MetaTrader 5
aperto su un conto demo *hedging* dedicato al bot. In MT5 abilita "Algo Trading" e porta
"Max barre nel grafico" ad almeno 100000.

```
pip install MetaTrader5 tzdata
python -m bot scarica            # salva NQ.csv dallo storico del broker
python -m bot backtest NQ.csv    # simulazione, dettagli in trade_backtest.csv
python -m bot segnali            # dal vivo, solo avvisi (anche in bot.log)
python -m bot demo               # dal vivo, ordini sul conto demo
```

I comandi vanno lanciati da questa cartella. La password del conto resta in MT5, il bot non la chiede.
Se lo spegni, stop e target restano sul server del broker, ma la chiusura a orario non avviene.

## Come sono state tradotte le regole

| Nel piano | Nel bot |
|---|---|
| Key Level 15min / 1H | FVG e swing 15m/1H, massimo/minimo del giorno prima, di Asia e di Londra; vale il primo tocco |
| Daily bias / session bias | ultima rottura di struttura su 1D / 4H *(interpretazione)* |
| Bias allineati | tutti i modelli attivi |
| Bias discordanti | solo γ e Δ, nella direzione del 4H, e solo sugli indici *(interpretazione)* |
| Bias "murky" | nessun trade se manca una rottura; il bot non riconosce da solo un mercato laterale |
| α | chiusura oltre l'ultimo FVG contrario (1m indici, 5m FX/oro); target: Key Level opposto |
| β | prima rottura di struttura dopo il tocco, ingresso a mercato |
| γ | seconda rottura; saltato se un Key Level opposto dista meno di 1R |
| Δ | dopo lo shift, ritracciamento e rottura sul timeframe inferiore |
| Target IRL 1.5R – 3R | primo Key Level opposto oltre 1.5R, con tetto a 3R; se non c'è, nessun trade |
| Stop | oltre l'estremo della manipolazione, più un buffer (Δ: oltre il ritracciamento) |
| Playbook per sessione | combinazioni N/A rifiutate; "Limited" solo con `consenti_limited = true` |

Non inclusi: ordini limite su Reversal OB / Continuation Key Level, order block come Key Level, filtro notizie.

## Test

`python -m pytest` verifica regole, limiti di rischio e collegamento (con un MT5 simulato).
