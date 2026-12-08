#!/usr/bin/env python3
"""F3 · Ingiere resultados, los cruza con lo predicho y recalcula el marcador.

    ./.venv/bin/python scripts/05_score.py [--dry-run]

Con --dry-run corre ENTERO sobre una copia temporal del ledger y la borra al
terminar: imprime lo mismo (resultados nuevos, marcador, missed) y el ledger
real no se toca. Hasta 2026-12-08 la bandera no existia y se ignoraba en
silencio, aunque la regla 8 la daba por buena: una prueba local reescribio
metrics.csv y results_health.csv.

Es la otra mitad del ciclo. Corre a diario en GitHub Actions, despues de que se
juegan los partidos.

Lo que mide aqui es el TRACK RECORD EN VIVO: predicciones emitidas antes del
kickoff, sin saber el resultado. Es distinto del backtest, y vale mas: un
backtest lo puede inflar cualquiera sin darse cuenta, un track record en vivo
no, porque las predicciones ya estaban escritas y versionadas.
"""
import atexit
import datetime as dt
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# Tiene que ir ANTES de importar marcador: ledger.py fija sus rutas al
# importarse, a partir de MARCADOR_LEDGER_DIR. Se copia el ledger que este
# configurado (el real o uno de prueba), y la copia se borra al salir.
DRY = "--dry-run" in sys.argv
if DRY:
    _src = Path(os.environ.get("MARCADOR_LEDGER_DIR", ROOT / "ledger"))
    _tmp = Path(tempfile.mkdtemp(prefix="ledger-dry-"))
    shutil.copytree(_src, _tmp / "ledger")
    os.environ["MARCADOR_LEDGER_DIR"] = str(_tmp / "ledger")
    atexit.register(shutil.rmtree, _tmp, ignore_errors=True)

from marcador import (db, ingest, ledger, live_markets, promotion,  # noqa: E402
                      results_api, scoring)
from marcador.config import LIVE_MARKETS                    # noqa: E402
from marcador.baseline import MARKET_1X2, OUTCOMES, market_probs  # noqa: E402
from marcador.markets import ou_market_probs               # noqa: E402
from marcador.config import (BASE_MODEL_VERSION, CURRENT_SEASON,  # noqa: E402
                             LEAGUES)

# El mismo nombre con el que 02_baseline registra el mercado en el backtest,
# para que 'test' y 'live' de la misma referencia se lean uno al lado del otro.
MARKET_REFERENCE = "market-avgclose-v1"
# El mercado ANTES del partido (ledger/market_pre.csv). Existe desde que el
# marcador puede llegar dias antes que la cuota de cierre: es la referencia
# que se puede calcular el mismo dia. No sustituye al cierre; convive.
MARKET_PRE_REFERENCE = "market-pre-v1"


def refresh(con):
    """Re-baja la temporada en curso de las cinco ligas.

    Devuelve cuantos partidos se cargaron y, por liga, el archivo bajado (o
    el error), para que despues se pueda dejar en el ledger hasta donde
    llegaba la fuente en esta corrida.
    """
    n, files = 0, {}
    for league in LEAGUES:
        try:
            sf = ingest.fetch_season(CURRENT_SEASON, league=league)
        except Exception as exc:                        # noqa: BLE001
            files[league] = str(exc)[:80]
            continue
        n += ingest.upsert_matches(
            con, ingest.rows_from_csv(sf.path, league, CURRENT_SEASON))
        files[league] = sf
    return n, files


# Un partido dura ~2 h. Antes de eso, "kickoff pasado" no significa "jugado".
MATCH_HOURS = 2


def awaiting_results(preds, results):
    """Partidos predichos que ya se jugaron y aun no tienen resultado.

    Es la cifra que le faltaba al marcador: la que separa "no se jugo nada"
    de "se jugo y la fuente no lo ha publicado". Se sabe que se jugaron por la
    hora de ledger/fixtures.csv (la ultima que se supo), no por la fuente de
    resultados, que es justo la que puede ir atrasada.

    Sin hora confirmada, cuenta cuando el dia entero ya paso: antes de eso
    no se sabe si se jugo. Sin esta regla, un partido predicho con 00:00 en la
    fuente nunca pasaba a "esperando" y se quedaba como por jugar con la fecha
    vencida.

    Los aplazados (ledger/postponed.csv) no cuentan: su resultado va a llegar
    con otro id, y contarlos aqui los dejaria "esperando" para siempre.
    """
    settled = {r["match_id"] for r in results} | set(ledger.latest_postponed())
    kickoff = {f["match_id"]: f["kickoff_utc"] for f in ledger.read_fixtures()
               if f["kickoff_utc"]}
    now = dt.datetime.now(dt.timezone.utc)
    limit = (now - dt.timedelta(hours=MATCH_HOURS)).strftime("%Y-%m-%dT%H:%M")
    today = now.date().isoformat()
    dates = {p["match_id"]: p["match_date"] for p in preds if p["mode"] == "live"}
    return sorted(m for m, d in dates.items()
                  if m not in settled
                  and (kickoff[m] <= limit if m in kickoff else d < today))


def results_health(files, awaiting):
    """Una fila por liga con la frescura de la fuente de resultados."""
    now = ledger.now_iso()
    rows = []
    for league, sf in files.items():
        waiting = sum(1 for m in awaiting if m.startswith(league + "_"))
        if isinstance(sf, str):
            rows.append({"checked_at": now, "league": league, "played": "",
                         "file_last_date": "", "file_age_hours": "",
                         "awaiting": waiting, "error": sf})
            continue
        played = sf.played()
        rows.append({"checked_at": now, "league": league,
                     "played": len(played),
                     "file_last_date": max((r["match_date"] for r in played),
                                           default=""),
                     "file_age_hours": (f"{sf.age_hours:.1f}"
                                        if sf.age_hours is not None else ""),
                     "awaiting": waiting, "error": ""})
    return rows


def collect_api_results(predicted_ids, preds):
    """El marcador de los partidos predichos, desde football-data.org.

    Solo el marcador: el resto de la fila lo completa football-data.co.uk
    cuando publique. Sin token, o si la API falla, se devuelve vacio y se
    dice; el ciclo sigue con la fuente oficial.
    """
    live = [p for p in preds if p["mode"] == "live"]
    if not live or not predicted_ids:
        return [], None
    since = dt.date.fromisoformat(min(p["match_date"] for p in live))
    try:
        snap = results_api.fetch_finished(since, dt.date.today())
    except results_api.NoToken as exc:
        print(f"Fuente rapida de resultados: sin token ({exc}). Solo la oficial.")
        return [], None
    now = ledger.now_iso()
    rows = [{"match_id": r.match_id, "match_date": r.match_date,
             "home_team": r.home_team, "away_team": r.away_team,
             "fthg": r.fthg, "ftag": r.ftag, "ftr": r.ftr,
             "market_h": "", "market_d": "", "market_a": "",
             "market_o25": "", "market_u25": "", "yellows": "", "sot": "",
             "recorded_at": now, "score_source": "api", "completed_at": ""}
            for r in snap.results if r.match_id in predicted_ids]
    return rows, snap


def collect_results(con, predicted_ids):
    """Los resultados de los partidos que ya habiamos predicho.

    Solo esos. El ledger no es una copia de la fuente: guarda lo minimo para
    que cualquiera pueda verificar el marcador sin bajarse nada (regla 2).
    """
    if not predicted_ids:
        return []
    out, ids = [], sorted(predicted_ids)
    now = ledger.now_iso()
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        q = ",".join("?" * len(chunk))
        for r in con.execute(
                f"""SELECT match_id, match_date, home_team, away_team,
                           fthg, ftag, ftr, hy, ay, hst, ast,
                           avgch, avgcd, avgca, psch, pscd, psca,
                           avgc_o25, avgc_u25
                    FROM matches WHERE ftr IS NOT NULL AND match_id IN ({q})""",
                chunk):
            # La probabilidad del mercado va con el resultado, no con la
            # prediccion: es la cuota de CIERRE, y solo existe cuando el
            # partido ya se jugo. Sin ella, el dashboard solo podria comparar
            # contra Elo del backtest, que no es el techo de nada.
            mkt = market_probs(r) or {}
            ou = ou_market_probs(r, 2.5) or {}
            out.append({"match_id": r["match_id"], "match_date": r["match_date"],
                        "home_team": r["home_team"], "away_team": r["away_team"],
                        "fthg": r["fthg"], "ftag": r["ftag"], "ftr": r["ftr"],
                        "market_h": f"{mkt['H']:.6f}" if mkt else "",
                        "market_d": f"{mkt['D']:.6f}" if mkt else "",
                        "market_a": f"{mkt['A']:.6f}" if mkt else "",
                        "market_o25": f"{ou['OVER']:.6f}" if ou else "",
                        "market_u25": f"{ou['UNDER']:.6f}" if ou else "",
                        "yellows": (r["hy"] + r["ay"]
                                    if r["hy"] is not None and r["ay"] is not None
                                    else ""),
                        "sot": (r["hst"] + r["ast"]
                                if r["hst"] is not None and r["ast"] is not None
                                else ""),
                        "recorded_at": now, "score_source": "csv",
                        "completed_at": now})
    return out


def score_live():
    """Calcula el marcador leyendo SOLO el ledger, sin tocar la base.

    Es a proposito: el ledger es lo que esta versionado y lo que cualquiera
    puede auditar. Si el marcador se pudiera calcular solo con la base local,
    nadie de afuera podria comprobarlo.
    """
    preds = [p for p in ledger.read_predictions() if p["mode"] == "live"]
    by_result_id = {r["match_id"]: r for r in ledger.read_results()}
    # Una prediccion con fecha provisional corregida se evalua con el
    # resultado del id real (ledger.provisional_aliases). Se indexa por el id
    # de la PREDICCION: la cuota pre-partido se guardo con ese id.
    aliases = ledger.provisional_aliases(preds)
    rows = {**{old: by_result_id[new] for old, new in aliases.items()
               if new in by_result_id},
            **by_result_id}

    def actual_for(market, r):
        """Lo que paso, en el vocabulario del mercado. None si falta el dato."""
        if market == MARKET_1X2:
            return r["ftr"]
        parsed = live_markets.parse_market(market)
        if not parsed:
            return None
        total = live_markets.actual_total(parsed[0], r)
        return None if total is None else live_markets.actual_outcome(total, parsed[1])

    # Agrupado por (modelo, mercado): cada mercado tiene sus propios outcomes
    # (H/D/A o OVER/UNDER) y su propia columna de verdad en results.csv.
    by_key = {}
    for p in preds:
        r = rows.get(p["match_id"])
        if r is None:
            continue                      # todavia no se juega: no cuenta
        actual = actual_for(p["market"], r)
        if actual is None:
            continue                      # se jugo, pero sin ese dato
        slot = by_key.setdefault((p["model_version"], p["market"], "live"), {})
        m = slot.setdefault(p["match_id"], {"probs": {}, "actual": actual})
        m["probs"][p["outcome"]] = float(p["prob"])

    # El mercado (cuota de cierre) se evalua sobre EXACTAMENTE los partidos que
    # el modelo tiene completos y con cuota, y con el mismo nombre que ya usa
    # la referencia del backtest. Es el techo del proyecto; sin el, 'log-loss
    # en vivo' es un numero suelto que solo se puede comparar con Elo, y Elo
    # no es el techo de nada. Solo existe para 1X2: para tarjetas la referencia
    # es la base, que 04_predict emite como un modelo mas (base-freq-v1).
    def market_ref(market, r):
        """La probabilidad del mercado para ese mercado, o None. Solo 1X2 y
        goles 2.5 tienen cuota en la fuente."""
        if market == MARKET_1X2 and r.get("market_h"):
            return {"H": float(r["market_h"]), "D": float(r["market_d"]),
                    "A": float(r["market_a"])}
        if market == "GOLES_OU25" and r.get("market_o25"):
            return {"OVER": float(r["market_o25"]), "UNDER": float(r["market_u25"])}
        return None

    pre = ledger.latest_market_pre()

    def market_pre_ref(market, mid):
        """La probabilidad pre-partido del mercado, o None."""
        r = pre.get(mid)
        if not r:
            return None
        if market == MARKET_1X2 and r.get("pre_h"):
            return {"H": float(r["pre_h"]), "D": float(r["pre_d"]),
                    "A": float(r["pre_a"])}
        if market == "GOLES_OU25" and r.get("pre_o25"):
            return {"OVER": float(r["pre_o25"]), "UNDER": float(r["pre_u25"])}
        return None

    # Cada referencia existe solo en un subconjunto (el cierre llega dias
    # despues del marcador; el pre-partido solo para lo que estaba en la foto).
    # Comparar el modelo sobre TODOS contra el mercado sobre ALGUNOS es
    # comparar dos partidos distintos. Por eso el modelo se evalua ademas
    # sobre exactamente el subconjunto de cada referencia: 'live@close' y
    # 'live@pre'. El dashboard compara 'live@close' con el cierre y
    # 'live@pre' con el pre-partido, mismos partidos a los dos lados.
    #
    # Las filas del MERCADO son una por mercado, y tienen que salir de los
    # partidos de UN modelo. Hasta 2026-12 salian del ultimo modelo que
    # recorria el bucle: con un solo modelo por mercado daba igual, pero tras
    # una promocion conviven dos versiones y «mismos partidos» dejaba de ser
    # cierto entre la fila del mercado y la del modelo que muestra el
    # dashboard. Ahora salen del modelo en produccion; si todavia no tiene
    # nada evaluado, del que mas partidos tenga.
    champ = promotion.read_champion()
    production = set()
    if champ:
        production = {champ["raw"]["model_version"]} | {
            live_markets.market_version(live_markets.ENGINE, k) for k in LIVE_MARKETS}
    ref_candidates = {}            # mercado -> [(es_produccion, n, mk, mp)]
    for (model_version, market, eval_set), matches in list(by_key.items()):
        if model_version in (MARKET_REFERENCE, MARKET_PRE_REFERENCE,
                             BASE_MODEL_VERSION) or eval_set != "live":
            continue
        n_out = len(OUTCOMES) if market == MARKET_1X2 else len(live_markets.OUTCOMES_OU)
        mk, mp, at_close, at_pre = {}, {}, {}, {}
        for mid, m in matches.items():
            if len(m["probs"]) != n_out:
                continue
            ref = market_ref(market, rows[mid])
            if ref:
                mk[mid] = {"probs": ref, "actual": m["actual"]}
                at_close[mid] = m
            ref_pre = market_pre_ref(market, mid)
            if ref_pre:
                mp[mid] = {"probs": ref_pre, "actual": m["actual"]}
                at_pre[mid] = m
        if mk:
            by_key[(model_version, market, "live@close")] = at_close
        if mp:
            by_key[(model_version, market, "live@pre")] = at_pre
        if mk or mp:
            ref_candidates.setdefault(market, []).append(
                (model_version in production, len(mk), mk, mp))
    for market, cands in ref_candidates.items():
        close = max(cands, key=lambda c: (c[0] and bool(c[2]), len(c[2])))[2]
        pre = max(cands, key=lambda c: (c[0] and bool(c[3]), len(c[3])))[3]
        if close:
            by_key[(MARKET_REFERENCE, market, "live")] = close
        if pre:
            by_key[(MARKET_PRE_REFERENCE, market, "live")] = pre

    out = []
    for (model_version, market, eval_set), matches in by_key.items():
        outcomes = OUTCOMES if market == MARKET_1X2 else live_markets.OUTCOMES_OU
        pairs = [(m["probs"], m["actual"]) for m in matches.values()
                 if len(m["probs"]) == len(outcomes)]
        if not pairs:
            continue
        res = scoring.evaluate([p for p, _ in pairs], [a for _, a in pairs],
                               outcomes=outcomes)
        out.append({"model_version": model_version, "market": market,
                    "eval_set": eval_set, "n_matches": res["n_matches"],
                    "log_loss": f"{res['log_loss']:.6f}",
                    "brier": f"{res['brier']:.6f}",
                    "accuracy": f"{res['accuracy']:.6f}",
                    "computed_at": ledger.now_iso()})
    return out, by_key


def find_missed(con, preds, covered=()):
    """Partidos jugados que el sistema nunca predijo.

    ES LA COMPROBACION QUE FALTABA. La ventana de fixtures de la fuente cubre
    pocos dias, asi que el loop depende de correr con suficiente frecuencia
    para agarrar cada partido mientras esta dentro de esa ventana. Esa
    dependencia no se puede dar por buena: hay que medirla.

    El alcance arranca en la fecha del primer partido que SI se predijo en
    vivo. Antes de eso el sistema no existia y no tiene sentido reclamarle
    cobertura.

    `covered`: ids reales que si tienen prediccion, emitida con una fecha
    provisional que la fuente corrigio despues (ledger.provisional_aliases).
    """
    live = [p for p in preds if p["mode"] == "live"]
    if not live:
        return []
    since = min(p["match_date"] for p in live)
    predicted = {p["match_id"] for p in live} | set(covered)
    q = ",".join("?" * len(LEAGUES))
    rows = con.execute(
        f"""SELECT match_id, match_date, home_team, away_team, ftr
            FROM matches
            WHERE league IN ({q}) AND ftr IS NOT NULL AND match_date >= ?
            ORDER BY match_date""", list(LEAGUES) + [since]).fetchall()
    now = ledger.now_iso()
    return [{"match_id": r["match_id"], "match_date": r["match_date"],
             "home_team": r["home_team"], "away_team": r["away_team"],
             "ftr": r["ftr"], "detected_at": now}
            for r in rows if r["match_id"] not in predicted]


# Codigo de salida propio: el trabajo se hizo, pero hay un agujero de cobertura
# NUEVO que alguien tiene que ver. El workflow commitea primero y falla despues.
# Solo los nuevos: un agujero ya registrado en missed.csv queda documentado ahi
# para siempre, y si siguiera poniendo el job en rojo cada dia, el rojo dejaria
# de decir nada (un fallo real del push se veria igual que el agujero viejo).
EXIT_MISSED = 3


def main():
    if DRY:
        print(f"--dry-run: se trabaja sobre una copia del ledger "
              f"({ledger.LEDGER_DIR}); el real no se toca.\n")
    con = db.init_db()
    n, files = refresh(con)
    print(f"Temporada en curso re-ingestada: {n} partidos\n")

    # Ademas de lo predicho, el id real de las fechas provisionales corregidas:
    # su resultado es el que evalua a la prediccion vieja.
    aliases = ledger.provisional_aliases()
    predicted = ledger.predicted_matches() | set(aliases.values())
    # Primero el marcador rapido (API), despues la fila completa (CSV). El
    # orden importa: la segunda completa a la primera, nunca al reves.
    api_rows, api_snap = collect_api_results(predicted, ledger.read_predictions())
    added_api = ledger.upsert_results(api_rows) if api_rows else 0
    if api_snap is not None:
        print(f"Fuente rapida de resultados: {len(api_rows)} partidos predichos "
              f"terminados segun la API · {added_api} nuevos en el ledger")
        for lg, err in api_snap.errors.items():
            print(f"  {lg}: ERROR {err}")
        for lg, name in api_snap.unknown:
            print(f"  {lg}: nombre sin alias en la API: {name!r} -> aliases.py")
    added = ledger.upsert_results(collect_results(con, predicted))
    results_now = ledger.read_results()
    completed = sum(1 for r in results_now if r.get("completed_at"))
    done = {r["match_id"] for r in results_now}
    postponed = set(ledger.latest_postponed()) - done
    corrected = {o for o in postponed if o in aliases}
    pending = len(ledger.predicted_matches() - done - postponed)
    print(f"Resultados: {added} completados/nuevos desde la fuente oficial · "
          f"{len(results_now)} en total ({completed} con cuota y stats) · "
          f"{pending} partidos aun sin jugar"
          + (f" · {len(postponed - corrected)} aplazados (no se evaluan)"
             if postponed - corrected else "")
          + (f" · {len(corrected)} con fecha provisional corregida (se evaluan "
             f"con el id real, {sum(aliases[o] in done for o in corrected)} ya "
             "con resultado)" if corrected else ""))

    # Hasta donde llega la fuente, y cuantos partidos ya jugados le faltan.
    # Va al ledger porque el log de Actions expira y la pregunta "cuanto tarda
    # la fuente en publicar" solo se responde con una serie de fechas.
    awaiting = awaiting_results(ledger.read_predictions(), ledger.read_results())
    health = results_health(files, awaiting)
    ledger.append_results_health(health)
    print("\nFuente de resultados:")
    for h in health:
        if h["error"]:
            print(f"  {h['league']:4} ERROR {h['error']}")
            continue
        age = f"regenerada hace {h['file_age_hours']} h" if h["file_age_hours"] \
            else "sin Last-Modified"
        print(f"  {h['league']:4} {h['played']:>4} jugados, hasta "
              f"{h['file_last_date']} · {age} · {h['awaiting']} esperando")
    if awaiting:
        print(f"  {len(awaiting)} partidos ya jugados que la fuente aun no "
              "publica. No es un fallo del sistema: se cruzan cuando lleguen.")

    missed = find_missed(con, ledger.read_predictions(), aliases.values())
    n_missed = ledger.record_missed(missed) if missed else 0

    metrics, by_model = score_live()
    if not metrics:
        print("\nTodavia no hay ningun partido predicho Y jugado. "
              "El marcador en vivo arranca cuando se juegue el primero.")
        return 0

    ledger.upsert_metrics(metrics)
    print(f"\n{'TRACK RECORD EN VIVO':40}{'mercado':>15}{'log-loss':>10}"
          f"{'Brier':>9}{'acc':>8}{'n':>6}")
    print("  " + "-" * 86)
    for m in sorted(metrics, key=lambda r: (r["market"], float(r["log_loss"]))):
        print(f"  {m['model_version']:38}{m['market']:>15}"
              f"{float(m['log_loss']):>10.4f}"
              f"{float(m['brier']):>9.4f}{float(m['accuracy'])*100:>7.1f}%"
              f"{m['n_matches']:>6}")

    # Contexto: sin una referencia, un log-loss suelto no dice nada. Para el
    # 1X2 la que importa es el mercado sobre ESTOS partidos; para tarjetas, la
    # frecuencia base (no hay cuota). Elo del backtest queda como segunda
    # referencia del 1X2.
    live = {(m["model_version"], m["market"], m["eval_set"]): m for m in metrics}
    print()
    for (mv, mk, es), m in sorted(live.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if mv in (MARKET_REFERENCE, MARKET_PRE_REFERENCE, BASE_MODEL_VERSION) \
                or es != "live":
            continue
        for ref_name, ref_label, subset in (
                (MARKET_REFERENCE, "el cierre", "live@close"),
                (MARKET_PRE_REFERENCE, "el mercado pre-partido", "live@pre"),
                (BASE_MODEL_VERSION, "la base", "live")):
            ref = live.get((ref_name, mk, "live"))
            own = live.get((mv, mk, subset))
            if not ref or not own:
                continue
            d = float(own["log_loss"]) - float(ref["log_loss"])
            # La diferencia se lee en el intervalo, no en el promedio (regla 6),
            # y sobre los partidos que tienen los DOS: un modelo que empezó a
            # emitir tarde no se compara contra toda la historia de la base.
            res = scoring.live_paired(by_model.get((mv, mk, "live"), {}),
                                      by_model.get((ref_name, mk, "live"), {}))
            if res:
                d, lo, hi, _, n = res
                lectura = ("gana" if hi < 0 else "pierde" if lo > 0
                           else "no concluyente")
                print(f"  {mk:14} {mv} contra {ref_label}, mismos {n} "
                      f"partidos: {d:+.4f} [IC 95 % {lo:+.4f}, {hi:+.4f}] "
                      f"({lectura})")
            else:
                print(f"  {mk:14} {mv} contra {ref_label}, mismos "
                      f"{ref['n_matches']} partidos: {d:+.4f} "
                      f"({'pierde' if d > 0 else 'gana'})")
    ref = {r["eval_set"] + "|" + r["model_version"]: r
           for r in ledger._read(ledger.LEDGER_METRICS)}
    base = ref.get("test|baseline-elo-v1")
    if base:
        print(f"  Referencia del backtest — Elo: {float(base['log_loss']):.4f}")
    print("  Manda el intervalo (bootstrap pareado, regla 6): "
          "si contiene 0, no hay diferencia demostrada.")

    if missed:
        print(f"\n  {'!' * 60}")
        print(f"  {len(missed)} PARTIDOS SE JUGARON SIN PREDICCION "
              f"({n_missed} nuevos)")
        for m in missed[:10]:
            print(f"    {m['match_date']}  {m['home_team']} vs {m['away_team']}")
        print(f"\n  Quedaron registrados en ledger/missed.csv. Un agujero en el")
        print(f"  track record no se puede tapar despues: el partido ya se jugo.")
        print(f"  Causa mas probable: la ventana de fixtures de la fuente no los")
        print(f"  cubrio a tiempo, o el job de predecir fallo ese dia.")
        print(f"  {'!' * 60}")
        if n_missed:
            return EXIT_MISSED
        print("  Ninguno es nuevo: ya estaban en ledger/missed.csv. "
              "No se vuelve a fallar por ellos.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
