#!/usr/bin/env python3
"""La capa de recalibracion entrenada con la cuota de cierre como etiqueta.

    ./.venv/bin/python scripts/19_close_label.py [--verificar]

DE DONDE SALE
-------------
La auditoria del 2026-12-08 midio que el motor pierde contra el cierre por
+0.018 a +0.025 por temporada, y que con las features que ya hay se explica
el 30% del desacuerdo con el mercado. Propuso entrenar la capa con la
probabilidad del cierre como etiqueta en vez del resultado: el cierre es una
etiqueta con mucho menos ruido que un 1, X o 2. En la exploracion daba
-0.0043 a -0.0065 contra el motor solo, y -0.0025 contra una capa tipo
campeon, sin ser concluyente. Esto es esa prueba, hecha en el gate.

POR QUE NO CHOCA CON LA DECISION DEL 2026-09-12
-----------------------------------------------
Esa decision dice que el mercado entra como contexto y NUNCA como feature:
un modelo que mira la cuota de hoy se vuelve un seguidor del mercado. Aqui
la cuota no entra a ninguna prediccion. Es la etiqueta con la que se ajustan
los pesos de la capa, y solo la de partidos de temporadas ANTERIORES a la que
se predice (regla 4). Para predecir, la capa sigue viendo solo el motor y la
forma reciente. Si el candidato pasara, en produccion necesitaria el cierre
de partidos ya jugados, que es lo que ya trae `results.csv`.

EL CANDIDATO
------------
La misma receta que la capa del campeon (features, ventana, temporadas de
entrenamiento, sin interceptos, offset del motor). Solo cambia la etiqueta:

    q = alpha * cierre_sin_margen + (1 - alpha) * resultado

con el cierre normalizado (promedio de casas, margen quitado
proporcionalmente). alpha = 0 es la capa del campeon.

alpha y lam se eligen en el AFINADO (temporadas 2223 y 2324, walk-forward:
cada una con una capa entrenada solo en las anteriores). El gate (2425-2627)
mide UNA configuracion, la elegida, contra el campeon completo con bootstrap
pareado. Elegir en el gate entre varias seria hacer trampa con el intervalo.

RESULTADO DEL 2026-12-08: RECHAZADO
----------------------------------
Afinado: la mejor fue alpha 0.25, lam 300, -0.0002 contra la capa del
campeon. Solo con el cierre (alpha 1) pierde con cualquier lam.
Gate: -0.0004 [-0.0009, +0.0000], p=0.08, 4.160 partidos. Empate
estadistico; el bloque podia demostrar ~0.0005, asi que lo que haya es mas
chico. El -0.0025 de la exploracion de la auditoria no se reproduce con la
receta del campeon. El campeon reconstruido aqui coincide con el de
evaluate_with_layer_multi partido a partido (--verificar: desviacion 0).

No escribe predicciones ni champion.json; solo ledger/close_label.csv.
"""
import csv
import math
import sys
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from marcador import backtest, db, ledger, promotion, recalibration  # noqa: E402
from marcador.config import LEAGUES                                  # noqa: E402
from marcador.scoring import bootstrap_diff                          # noqa: E402

GATE = ["2425", "2526", "2627"]
TUNE = ["2223", "2324"]
ALPHAS = [0.25, 0.5, 0.75, 1.0]
LAMS = [100, 300, 1000, 3000, 10000]
OUT = recalibration.OUTCOMES
Y_IDX = {o: i for i, o in enumerate(OUT)}


# --- Datos: motor, forma y cierre de cada partido, una sola vez --------------------

def gather(con, cfg, window, seasons):
    """{id: probs del motor}, {id: features}, {id: resultado}, {id: cierre},
    partidos ordenados, {id: liga}. Lo mismo que evaluate_with_layer_multi,
    mas el cierre, y calculado una vez para todas las variantes."""
    feats, actual, probs, close, order, league_of = {}, {}, {}, {}, [], {}
    for league in LEAGUES:
        rows = con.execute(
            """SELECT match_id, match_date, season, home_team, away_team, ftr,
                      fthg, ftag, hs, "as", hst, ast, hc, ac
               FROM matches WHERE league = ? AND ftr IS NOT NULL
               ORDER BY match_date, home_team""", (league,)).fetchall()
        feats.update(recalibration.rolling_features(rows, window))
        for mid, h, d, a in con.execute(
                """SELECT match_id, avgch, avgcd, avgca FROM matches
                   WHERE league = ? AND ftr IS NOT NULL""", (league,)):
            if h and d and a and min(h, d, a) > 1:
                inv = np.array([1 / h, 1 / d, 1 / a])
                close[mid] = inv / inv.sum()
        ms = backtest.load_matches(con, league)
        preds, _, _ = backtest.walk_forward(ms, seasons, cfg)
        probs.update({mid: p for mid, p, _ in preds})
        for m in ms:
            if m["season"] in seasons and m["id"] in probs:
                order.append(m)
                actual[m["id"]] = m["ftr"]
                league_of[m["id"]] = league
        print(f"   {league}: motor listo", flush=True)
    order.sort(key=lambda m: (m["season"], m["date"]))
    return probs, feats, actual, close, order, league_of


# --- La capa con etiqueta suave ------------------------------------------------------

def fit_soft(X, offset, Q, lam):
    """Como recalibration.fit, con la etiqueta como distribucion (n x 3).

    Con Q = resultado en one-hot es exactamente la misma funcion objetivo. El
    gradiente va analitico: X^T (P - Q) + lam W."""
    n, p = X.shape
    k = len(OUT)

    def f(b):
        W = b.reshape(p, k)
        z = offset + X @ W
        z = z - z.max(axis=1, keepdims=True)
        ls = z - np.log(np.exp(z).sum(axis=1, keepdims=True))
        P = np.exp(ls)
        val = -(Q * ls).sum() + 0.5 * lam * np.sum(W ** 2)
        grad = X.T @ (P - Q) + lam * W
        return val, grad.ravel()

    res = minimize(f, np.zeros(p * k), jac=True, method="L-BFGS-B",
                   options={"maxiter": 2000})
    return res.x


def run_layer(data, train_pool, targets, features, lam, alpha=None):
    """Perdidas por partido, walk-forward por temporada. alpha=None es la capa
    del campeon tal cual (recalibration.fit); un numero es el candidato."""
    probs, feats, actual, close, order, _ = data
    out, n_fallback = {}, 0
    for season in sorted(targets):
        tr = [m["id"] for m in order if m["season"] in train_pool and m["season"] < season]
        te = [m["id"] for m in order if m["season"] == season]
        if not te:
            continue
        Xtr, otr, mu, sd = recalibration.design_matrix(tr, probs, feats, features=features)
        y = np.array([Y_IDX[actual[i]] for i in tr])
        if alpha is None:
            b = recalibration.fit(Xtr, otr, y, lam)
        else:
            onehot = np.eye(3)[y]
            Q = onehot.copy()
            for j, i in enumerate(tr):
                if i in close:
                    Q[j] = alpha * close[i] + (1 - alpha) * onehot[j]
                else:
                    n_fallback += 1
            b = fit_soft(Xtr, otr, Q, lam)
        Xte, ote, _, _ = recalibration.design_matrix(te, probs, feats, mu, sd,
                                                     features=features)
        for i, row in zip(te, recalibration.predict(b, Xte, ote)):
            out[i] = -math.log(max(float(row[Y_IDX[actual[i]]]), 1e-15))
    return out, n_fallback


def compare(cand, champ):
    ks = [k for k in champ if k in cand]
    return bootstrap_diff([cand[k] for k in ks], [champ[k] for k in ks])


def main():
    con = db.init_db()
    champ = promotion.read_champion()
    cfg, spec = champ["config"], champ["recalibration"]
    features = spec.get("features") or recalibration.FEATURES
    lam0 = float(spec["lam"])
    pool = list(spec["train_seasons"])
    seasons = sorted(set(pool) | set(GATE) | set(TUNE))
    rows = []

    print(f"Campeon {champ['raw']['model_version']}. Motor walk-forward "
          f"{seasons[0]}-{seasons[-1]} en {len(LEAGUES)} ligas:")
    data = gather(con, cfg, int(spec.get("window", 10)), seasons)
    close, order = data[3], data[4]
    print(f"   {len(order)} partidos, {sum(m['id'] in close for m in order)} con cierre")

    # 1. Afinado: alpha y lam, contra la capa del campeon en las mismas temporadas
    base_t, _ = run_layer(data, pool, TUNE, features, lam0)
    print(f"\n1. Afinado ({TUNE[0]}-{TUNE[-1]}, n={len(base_t)}): capa del campeon "
          f"{np.mean(list(base_t.values())):.5f}. Diferencia del candidato:")
    best = None
    for alpha in ALPHAS:
        line = []
        for lam in LAMS:
            c, _ = run_layer(data, pool, TUNE, features, lam, alpha)
            d = float(np.mean([c[k] - base_t[k] for k in base_t]))
            line.append(f"{d:+.5f}")
            rows.append({"prueba": "afinado", "alpha": alpha, "lam": lam,
                         "valor": f"{d:.6f}", "ci_low": "", "ci_high": "",
                         "p_value": "", "n": len(base_t)})
            if best is None or d < best[0]:
                best = (d, alpha, lam)
        print(f"   alpha {alpha:<4}  " + "  ".join(f"lam {l}: {v}" for l, v in zip(LAMS, line)))
    _, alpha, lam = best
    print(f"   Elegido: alpha {alpha}, lam {lam} ({best[0]:+.5f} en el afinado)")

    # 2. Gate: la elegida contra el campeon completo
    base_g, _ = run_layer(data, pool, GATE, features, lam0)
    if "--verificar" in sys.argv:
        ids, losses, _ = backtest.evaluate_with_layer_multi(con, LEAGUES, GATE, cfg, spec)
        ref = dict(zip(ids, losses))
        dev = max(abs(ref[k] - base_g[k]) for k in ref)
        print(f"\n   Verificacion: campeon reconstruido vs evaluate_with_layer_multi, "
              f"{len(ref)} partidos, desviacion maxima {dev:.2e}")
    cand_g, fb = run_layer(data, pool, GATE, features, lam, alpha)
    d, lo, hi, p, n = compare(cand_g, base_g)
    concl = (lo > 0) == (hi > 0)
    print(f"\n2. Gate ({GATE[0]}-{GATE[-1]}), candidato alpha {alpha} lam {lam} contra "
          f"el campeon con su capa:")
    print(f"   {d:+.5f} [{lo:+.5f}, {hi:+.5f}] p={p:.3f} n={n}"
          + ("  concluyente" if concl else "  no concluyente")
          + f"   (campeon {np.mean(list(base_g.values())):.5f}; "
          f"partidos de entrenamiento sin cierre: {fb})")
    rows.append({"prueba": "gate", "alpha": alpha, "lam": lam, "valor": f"{d:.6f}",
                 "ci_low": f"{lo:.6f}", "ci_high": f"{hi:.6f}",
                 "p_value": f"{p:.4f}", "n": n})
    for season in GATE:
        ks = [m["id"] for m in order if m["season"] == season and m["id"] in base_g]
        ds, los, his, ps, ns = bootstrap_diff([cand_g[k] for k in ks], [base_g[k] for k in ks])
        print(f"   {season}: {ds:+.5f} [{los:+.5f}, {his:+.5f}] n={ns}")
        rows.append({"prueba": f"gate {season}", "alpha": alpha, "lam": lam,
                     "valor": f"{ds:.6f}", "ci_low": f"{los:.6f}",
                     "ci_high": f"{his:.6f}", "p_value": f"{ps:.4f}", "n": ns})
    lg_of = data[5]
    for lg in LEAGUES:
        ks = [k for k in base_g if lg_of[k] == lg]
        dl = float(np.mean([cand_g[k] - base_g[k] for k in ks]))
        print(f"   {lg:4} {dl:+.5f} n={len(ks)}")

    # Potencia (regla 6, corolario): que diferencia podia detectar este bloque
    half = (hi - lo) / 2
    print(f"\n   Potencia: semiancho del intervalo {half:.5f}; una mejora menor que "
          f"~{half:.4f} no se puede demostrar con {n} partidos.")
    if d < 0 and concl:
        verdict = "PASA el gate. El campeon NO se cambia aqui: eso es una decision aparte."
    elif d < 0:
        verdict = "No pasa: empate estadistico, gana el campeon."
    else:
        verdict = "No pasa: el candidato pierde."
    print(f"   {verdict}")

    path = ledger.LEDGER_DIR / "close_label.csv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(rows[0]) + ["computed_at"])
        wr.writeheader()
        wr.writerows({**r, "computed_at": ledger.now_iso()} for r in rows)
    print(f"\nGuardado en {path}. El campeon no cambia.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
