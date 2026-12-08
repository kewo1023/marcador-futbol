#!/usr/bin/env python3
"""Los recien ascendidos: ¿se gana algo con un prior propio? (No: rechazado.)

    ./.venv/bin/python scripts/18_promoted.py

DE DONDE SALE
-------------
La auditoria del 2026-12-08 midio una brecha extra contra el cierre en los
partidos con un ascendido: +0.0108 [+0.0002, +0.0216], 27% de los partidos,
techo de 0.0029 en el total. Y una causa plausible: un equipo sin datos entra
con ataque y defensa en 0, y la regularizacion empuja hacia 0 a quien tiene
pocos partidos. Pero 0 no es "equipo promedio" (el modelo no tiene
intercepto: el nivel de goles de la liga vive en la media de las defensas,
+0.03 a +0.24), y un ascendido no es promedio.

LAS TRES PREGUNTAS, EN ORDEN
----------------------------
1. ¿Hay un nivel tipico de ascendido? Al empezar cada temporada se ajusta el
   modelo de produccion y se mira, relativa a la media de la liga, la camada
   que ascendio la temporada anterior (ya con su ano jugado). Solo camadas
   hasta 2223 para fijar la constante: el gate no la elige.
2. ¿Pasa el gate? El candidato regulariza a los ascendidos de la temporada
   hacia (media de la liga + esa constante), en dos pasos: el primer ajuste
   mide la media, el segundo centra. Contra el campeon COMPLETO (motor + capa
   de recalibracion), bootstrap pareado, bloque del gate.
3. ¿La segunda division distingue a un ascendido de otro? Si la constante
   falla porque las camadas varian, quiza la temporada en segunda (misma
   fuente: E1, SP2, D2, I2, F2) dice cual es fuerte. Se mide la correlacion,
   y fuera de muestra contra la constante.

RESULTADO DEL 2026-12-08
------------------------
1. Si: ataque -0.26 (ee 0.02), defensa +0.21 (ee 0.02) sobre la media de
   los no ascendidos, con 95 equipos; con las 136 camadas, -0.26 / +0.22.
   Estable entre ligas (la Premier, la mas dura: -0.36).
2. No pasa: +0.00003 [-0.0006, +0.0007] en el gate con capa; en partidos
   con ascendido, -0.0001 [-0.0024, +0.0021]. En la exploracion, el motor
   solo SI mejoraba en el afinado (-0.0006 [-0.0011, -0.0002]); en el gate
   el efecto vive en las 10 primeras jornadas de cada ascendido y cambia de
   signo con la camada (2425 -0.0074, 2627 +0.0035): la capa absorbe parte
   y el resto se cancela.
3. No. Correlacion +0.20 (ataque) y +0.13 (defensa); fuera de muestra la
   defensa predice peor que la constante.

Por eso el campeon no cambia y ModelConfig no tiene la opcion. Lo que queda
en el motor es generico: dc.fit acepta `centers` y un ajuste puede llevar
`unknown_prior`; sin usarlos, las predicciones son identicas bit a bit.

Baja los CSV de segunda a data/raw/ (no se versionan, regla 2) y escribe
ledger/promoted.csv. No toca predicciones ni champion.json.
"""
import csv
import math
import sys
from dataclasses import replace
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from marcador import backtest, db, dixon_coles as dc, ingest, ledger, promotion  # noqa: E402
from marcador.config import LEAGUES, RAW_DIR, SEASONS, league_label  # noqa: E402
from marcador.scoring import bootstrap_diff                           # noqa: E402

GATE = ["2425", "2526", "2627"]
TUNE = ["2122", "2223", "2324"]
OFFSET_CUT = "2324"          # camadas medidas al empezar 2324 o antes = hasta 2223
SECOND = {"E0": "E1", "SP1": "SP2", "D1": "D2", "I1": "I2", "F1": "F2"}


# --- Ayudas -------------------------------------------------------------------

def rosters(matches):
    """{temporada: equipos}. Quien juega una temporada se sabe antes de que
    empiece (el calendario es publico): usarlo no es informacion futura."""
    out = {}
    for m in matches:
        out.setdefault(m["season"], set()).update((m["home"], m["away"]))
    return out


def promoted_in(ro, season):
    prev = [s for s in ro if s < season]
    if not prev or season not in ro:
        return set()
    return ro[season] - ro[max(prev)]


def season_start_fit(matches, season, cfg):
    start = min(m["date"] for m in matches if m["season"] == season)
    return dc.fit([m for m in matches if m["date"] < start], start,
                  xi=cfg.xi, use_rho=cfg.use_rho, reg=cfg.reg)


def relative(fit, team, core):
    ma = np.mean([fit.attack[fit.index[t]] for t in core])
    md = np.mean([fit.defense[fit.index[t]] for t in core])
    return (fit.attack[fit.index[team]] - ma, fit.defense[fit.index[team]] - md)


# --- 1. El nivel tipico ---------------------------------------------------------

def cohort_levels(con, cfg):
    """(liga, temporada de la camada, equipo, ataque rel., defensa rel.)."""
    rows = []
    for lg in LEAGUES:
        ms = backtest.load_matches(con, lg)
        ro = rosters(ms)
        seasons = sorted(ro)
        for i in range(1, len(seasons) - 1):
            S, nxt = seasons[i], seasons[i + 1]
            prom = promoted_in(ro, S)
            if not prom:
                continue
            f = season_start_fit(ms, nxt, cfg)
            core = [t for t in ro[S] if t not in prom]
            rows += [(lg, S, t, *relative(f, t, core)) for t in prom]
    return rows


# --- 2. El candidato -------------------------------------------------------------

def make_walk_forward(offset):
    """Un walk_forward igual al de backtest, con los ascendidos centrados."""
    def walk_forward(matches, target_seasons, cfg):
        targets = [m for m in matches if m["season"] in target_seasons]
        ro = rosters(matches)
        out, fit, last_fit, n_fits, unknown = [], None, None, 0, 0
        for m in targets:
            if fit is None or (m["date"] - last_fit).days >= cfg.refit_days:
                train = [t for t in matches if t["date"] < m["date"]]
                if not train:
                    continue
                f = dc.fit(train, m["date"], xi=cfg.xi, use_rho=cfg.use_rho,
                           reg=cfg.reg, warm_start=fit)
                prom = promoted_in(ro, m["season"])
                core = [t for t in ro.get(m["season"], ()) if t not in prom and f.knows(t)]
                if prom and core:
                    center = (float(np.mean([f.attack[f.index[t]] for t in core])) + offset[0],
                              float(np.mean([f.defense[f.index[t]] for t in core])) + offset[1])
                    known = {t: center for t in prom if f.knows(t)}
                    if known:
                        f = dc.fit(train, m["date"], xi=cfg.xi, use_rho=cfg.use_rho,
                                   reg=cfg.reg, warm_start=f, centers=known)
                    f.unknown_prior = center
                fit, last_fit = f, m["date"]
                n_fits += 1
                fit.last_data_date = max(t["date"] for t in train)
            if not fit.knows(m["home"]) or not fit.knows(m["away"]):
                unknown += 1
            out.append((m["id"], fit.probs_1x2(m["home"], m["away"]),
                        fit.last_data_date.isoformat()))
        return out, n_fits, unknown
    return walk_forward


def evaluate(con, cfg, spec, offset=None):
    """Perdidas por partido en el gate, con la capa del campeon encima.
    Con offset, el motor es el candidato: se sustituye walk_forward solo
    durante esta llamada, para reusar la evaluacion del gate tal cual."""
    original = backtest.walk_forward
    if offset is not None:
        backtest.walk_forward = make_walk_forward(offset)
    try:
        ids, losses, _ = backtest.evaluate_with_layer_multi(con, LEAGUES, GATE, cfg, spec)
    finally:
        backtest.walk_forward = original
    return dict(zip(ids, losses))


# --- 3. La segunda division ------------------------------------------------------

def second_stats(lg2, season):
    """{equipo: (log gf/pj relativo, log gc/pj relativo)} en segunda."""
    path = ingest.download_season(season, lg2)
    gf, gc, pj = {}, {}, {}
    with open(path, encoding="latin-1") as fh:
        for r in csv.DictReader(fh):
            try:
                h, a, x, y = r["HomeTeam"], r["AwayTeam"], int(r["FTHG"]), int(r["FTAG"])
            except (KeyError, ValueError, TypeError):
                continue
            for t, f, c in ((h, x, y), (a, y, x)):
                gf[t] = gf.get(t, 0) + f
                gc[t] = gc.get(t, 0) + c
                pj[t] = pj.get(t, 0) + 1
    mg = sum(gf.values()) / sum(pj.values())
    return {t: (math.log(gf[t] / pj[t] / mg), math.log(gc[t] / pj[t] / mg)) for t in pj}


def main():
    con = db.init_db()
    champ = promotion.read_champion()
    cfg, spec = champ["config"], champ.get("recalibration")
    out = []

    # 1
    levels = cohort_levels(con, cfg)
    fit_rows = [r for r in levels if r[1] < OFFSET_CUT]
    L = np.array([r[3:] for r in fit_rows])
    offset = (round(float(L[:, 0].mean()), 2), round(float(L[:, 1].mean()), 2))
    se = L.std(axis=0) / math.sqrt(len(L))
    A = np.array([r[3:] for r in levels])
    print(f"1. Nivel tipico de un ascendido, relativo a su liga ({len(L)} equipos, "
          f"camadas hasta {fit_rows[-1][1] if fit_rows else '-'}):")
    print(f"   ataque {L[:, 0].mean():+.3f} (ee {se[0]:.3f})  defensa "
          f"{L[:, 1].mean():+.3f} (ee {se[1]:.3f})   ·   con todas las camadas "
          f"({len(A)}): {A[:, 0].mean():+.3f} / {A[:, 1].mean():+.3f}")
    for lg in LEAGUES:
        X = np.array([r[3:] for r in levels if r[0] == lg])
        print(f"   {league_label(lg):16} {X[:, 0].mean():+.3f} / {X[:, 1].mean():+.3f}  n={len(X)}")

    # 2
    print(f"\n2. Candidato contra el campeon {champ['raw']['model_version']} en el gate "
          f"({GATE[0]}-{GATE[-1]}), los dos con la capa:")
    a = evaluate(con, cfg, spec)
    b = evaluate(con, cfg, spec, offset)
    prom_ids = set()
    for lg in LEAGUES:
        ms = backtest.load_matches(con, lg)
        ro = rosters(ms)
        prom_ids |= {m["id"] for m in ms if {m["home"], m["away"]} & promoted_in(ro, m["season"])}
    for label, keep in (("todos", lambda k: True), ("con ascendido", lambda k: k in prom_ids)):
        ks = [k for k in a if k in b and keep(k)]
        d, lo, hi, p, n = bootstrap_diff([b[k] for k in ks], [a[k] for k in ks])
        concl = (lo > 0) == (hi > 0)
        print(f"   {label:14} {d:+.5f} [{lo:+.5f}, {hi:+.5f}] p={p:.3f} n={n}"
              + ("  concluyente" if concl else "  no concluyente"))
        out.append({"prueba": f"gate {label}", "valor": f"{d:.6f}", "ci_low": f"{lo:.6f}",
                    "ci_high": f"{hi:.6f}", "p_value": f"{p:.4f}", "n": n,
                    "nota": f"offset ataque {offset[0]} defensa {offset[1]}"})

    # 3
    print("\n3. ¿La temporada en segunda distingue a un ascendido de otro?")
    pairs = []
    for lg, S, team, att, dfn in levels:
        prev = SEASONS[SEASONS.index(S) - 1] if S in SEASONS and SEASONS.index(S) else None
        st = second_stats(SECOND[lg], prev) if prev else {}
        if team in st:
            pairs.append((S, att, dfn, *st[team]))
    P = np.array([p[1:] for p in pairs])
    tr = np.array([p[0] < OFFSET_CUT for p in pairs])
    for col, xcol, lab in ((0, 2, "ataque ~ goles a favor en 2a"), (1, 3, "defensa ~ goles en contra en 2a")):
        y, x = P[:, col], P[:, xcol]
        r = float(np.corrcoef(y, x)[0, 1])
        X = np.c_[np.ones_like(x), x]
        coef = np.linalg.lstsq(X[tr], y[tr], rcond=None)[0]
        e_2a = float(((y[~tr] - X[~tr] @ coef) ** 2).mean())
        e_c = float(((y[~tr] - y[tr].mean()) ** 2).mean())
        print(f"   {lab:34} corr {r:+.3f} · fuera de muestra (n={(~tr).sum()}): "
              f"ECM con 2a {e_2a:.4f} contra constante {e_c:.4f}")
        out.append({"prueba": lab, "valor": f"{r:.6f}", "ci_low": "", "ci_high": "",
                    "p_value": "", "n": len(pairs),
                    "nota": f"ECM fuera de muestra 2a {e_2a:.4f} vs constante {e_c:.4f}"})

    path = ledger.LEDGER_DIR / "promoted.csv"
    with path.open("w", encoding="utf-8", newline="") as fh:
        wr = csv.DictWriter(fh, fieldnames=list(out[0]) + ["computed_at"])
        wr.writeheader()
        wr.writerows({**r, "computed_at": ledger.now_iso()} for r in out)
    print(f"\nGuardado en {path}. El campeon no cambia.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
