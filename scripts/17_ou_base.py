#!/usr/bin/env python3
"""Over/under: ¿la base del blend debe ser el historial entero o la temporada?

    ./.venv/bin/python scripts/17_ou_base.py

EL PROBLEMA
-----------
El modelo de cada mercado over/under es p = w*modelo + (1-w)*base, y hasta
2026-12 la base era la frecuencia de OVER sobre TODO lo jugado en la liga
desde la 1516. Cuando el nivel del evento se mueve (otra temporada mas
goleadora, otro criterio arbitral con las tarjetas, otra forma de contar los
tiros en la fuente), esa base tarda anos en enterarse. La auditoria del
2026-12-08 lo vio en goles: 2627 con 0.575 de over real y el blend en 0.531.

LO QUE SE PRUEBA
----------------
La base 'de temporada': (overs de la temporada en curso + k * tasa de todo
lo anterior) / (partidos de la temporada + k). Al arrancar la temporada vale
lo anterior; a mitad de temporada pesa sobre todo lo reciente. Solo usa
partidos con fecha anterior al que se predice (regla 4).

COMO SE DECIDE (regla 6)
------------------------
- Un solo `k` para todos los mercados, elegido en el bloque de afinado
  (2122-2324) con la suma de los deltas por partido de cada mercado (cada
  mercado pesa lo mismo). La prueba (2425 en adelante) no elige nada.
- La unidad del bootstrap es el PARTIDO: las perdidas de las lineas de un
  mismo partido se suman, porque estan correlacionadas y contarlas aparte
  inflaria la n.
- `w` se queda en el de produccion: re-afinarlo junto con la base no mejoro
  en ninguna prueba.

En la exploracion del 2026-12-08 se probaron ademas ventanas moviles (190 a
1140 partidos) y decaimiento exponencial (vida media de 90 a 730 dias). En el
afinado quedaron detras de k=50 (la mejor de ellas, vida media 90: -0.0157
contra -0.0160), asi que este script solo reproduce la familia elegida.

Resultado de esa fecha: tarjetas -0.0084 [-0.0126, -0.0043], tiros a puerta
-0.0038 [-0.0065, -0.0010], goles +0.0000 [-0.0006, +0.0006]. Por eso la
usan tarjetas y tiros (season_prior_k en LIVE_MARKETS) y goles no.

Escribe ledger/ou_base.csv. No toca predicciones.
"""
import csv
import math
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from marcador import backtest, db, ledger, live_markets    # noqa: E402
from marcador.backtest import ModelConfig                  # noqa: E402
from marcador.config import LEAGUES, LIVE_MARKETS          # noqa: E402
from marcador.markets import BY_KEY                        # noqa: E402
from marcador.scoring import bootstrap_diff                # noqa: E402

TUNE = ["2122", "2223", "2324"]
TEST = ["2425", "2526", "2627"]
K_GRID = (50, 100, 200, 400)
EPS = 1e-15


def loss(p_over, over):
    return -math.log(max(p_over if over else 1 - p_over, EPS))


def bases(matches, line):
    """{id: {'ALL': tasa, k: tasa de temporada}} con lo anterior a la fecha."""
    out = {}
    n_all = o_all = 0
    by_season = defaultdict(lambda: [0, 0])     # temporada -> [n, overs]
    i = 0
    # Los partidos vienen ordenados por fecha; los del mismo dia no se ven
    # entre si (fecha estrictamente anterior).
    while i < len(matches):
        j = i
        while j < len(matches) and matches[j]["date"] == matches[i]["date"]:
            j += 1
        for m in matches[i:j]:
            if n_all and m["season"] in TUNE + TEST:
                n_cur, o_cur = by_season[m["season"]]
                n_prev, o_prev = n_all - n_cur, o_all - o_cur
                prior = o_prev / n_prev if n_prev else o_all / n_all
                v = {"ALL": o_all / n_all}
                for k in K_GRID:
                    v[k] = (o_cur + k * prior) / (n_cur + k)
                out[m["id"]] = v
        for m in matches[i:j]:
            over = m["total"] > line
            n_all += 1
            o_all += over
            by_season[m["season"]][0] += 1
            by_season[m["season"]][1] += over
        i = j
    return out


def per_match_losses(data, key, seasons, variant):
    """{match_id: perdida sumada sobre las lineas del mercado}."""
    w = LIVE_MARKETS[key]["w"]
    out = defaultdict(float)
    for matches, probs, base in data[key].values():
        season = {m["id"]: m["season"] for m in matches}
        over = {m["id"]: m["total"] for m in matches}
        for line in LIVE_MARKETS[key]["lines"]:
            for mid, p in probs[line].items():
                if season[mid] not in seasons or mid not in base[line]:
                    continue
                b = base[line][mid][variant]
                out[mid] += loss(w[line] * p["OVER"] + (1 - w[line]) * b,
                                 over[mid] > line)
    return out


def main():
    con = db.init_db()
    eng = live_markets.ENGINE
    data = {}
    for key in LIVE_MARKETS:
        market = BY_KEY[key]
        cfg = ModelConfig(xi=eng.xi, reg=eng.reg, use_rho=market.use_rho,
                          refit_days=eng.refit_days)
        data[key] = {}
        for lg in LEAGUES:
            matches = backtest.load_market_matches(con, lg, market)
            probs, n = backtest.walk_forward_market(
                matches, TUNE + TEST, cfg, LIVE_MARKETS[key]["lines"])
            base = {line: bases(matches, line) for line in LIVE_MARKETS[key]["lines"]}
            data[key][lg] = (matches, probs, base)
            print(f"  {key:13} {lg:4} {n} ajustes", flush=True)

    # --- Afinado: un k para todos --------------------------------------------
    score = {}
    for k in K_GRID:
        score[k] = 0.0
        for key in LIVE_MARKETS:
            a = per_match_losses(data, key, TUNE, k)
            b = per_match_losses(data, key, TUNE, "ALL")
            score[k] += float(np.mean([a[m] - b[m] for m in a]))
    k_best = min(score, key=score.get)
    print("\nAfinado (2122-2324), suma de deltas por mercado contra la base "
          "de todo el historial:")
    for k in K_GRID:
        print(f"  k={k:<4} {score[k]:+.5f}" + ("   <- elegido" if k == k_best else ""))

    # --- Prueba ---------------------------------------------------------------
    print(f"\nPrueba con k={k_best}, por partido (lineas sumadas). Negativo = "
          "la base de temporada es mejor.")
    rows = []
    for key in LIVE_MARKETS:
        for label, seasons in [("2425-", TEST)] + [(s, [s]) for s in TEST]:
            a = per_match_losses(data, key, seasons, k_best)
            b = per_match_losses(data, key, seasons, "ALL")
            ids = sorted(a)
            if not ids:
                continue
            d, lo, hi, p, n = bootstrap_diff([a[m] for m in ids], [b[m] for m in ids])
            concl = (lo > 0) == (hi > 0)
            print(f"  {key:13} {label:6} {d:+.5f} [{lo:+.5f}, {hi:+.5f}] "
                  f"p={p:.3f} n={n}" + ("  concluyente" if concl else ""))
            rows.append({
                "mercado": key, "temporadas": label, "k": k_best, "n": n,
                "delta": f"{d:.6f}", "ci_low": f"{lo:.6f}", "ci_high": f"{hi:.6f}",
                "p_value": f"{p:.4f}", "concluyente": "si" if concl else "no",
                "en_produccion": "si" if LIVE_MARKETS[key].get("season_prior_k") else "no",
                "computed_at": ledger.now_iso()})

    path = ledger.LEDGER_DIR / "ou_base.csv"
    ledger.LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    print(f"\nGuardado en {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
