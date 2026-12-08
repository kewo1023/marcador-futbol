"""Dashboard del marcador. Lee SOLO el ledger versionado, nunca la base local.

    ./.venv/bin/streamlit run dashboard/app.py

Es a proposito: si el dashboard necesitara la base de datos, nadie de afuera
podria reproducir lo que muestra. Leyendo del ledger, cualquiera que clone el
repo ve exactamente los mismos numeros sin bajar un solo dato de la fuente.
"""
import datetime as dt
import os
import sys
import zoneinfo
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from marcador import ledger, live_markets, promotion  # noqa: E402
from marcador.backtest import ModelConfig            # noqa: E402
from marcador.config import (BASE_MODEL_VERSION as BASE_MODEL,  # noqa: E402
                             LEAGUES, LIVE_MARKETS, PRODUCTION_REG,
                             PRODUCTION_USE_RHO, PRODUCTION_XI)
from marcador.markets import BY_KEY                  # noqa: E402
import theme                                         # noqa: E402

st.set_page_config(page_title="Marcador", page_icon=theme.FAVICON, layout="wide")
theme.apply()


@st.cache_data(ttl=300)
def load():
    return (pd.DataFrame(ledger.read_predictions()),
            pd.DataFrame(ledger.read_results()),
            pd.DataFrame(ledger._read(ledger.LEDGER_METRICS)),
            pd.DataFrame(ledger.read_fixtures()),
            pd.DataFrame(ledger.read_market_pre()),
            # Por ruta y no por ledger.read_postponed(): Streamlit Cloud puede
            # tener un ledger.py viejo en memoria hasta el reboot (regla 9), y
            # asi la seccion funciona igual.
            pd.DataFrame(ledger._read(ledger.LEDGER_DIR / "postponed.csv")))


def viewer_tz():
    """La zona horaria del navegador de quien mira, o UTC si no se sabe.

    A proposito NO hay ninguna zona escrita aqui: el ledger guarda UTC y cada
    persona ve la hora en la suya. Escribir una zona en el codigo seria decir
    donde vive el autor, que es justo lo que la regla 1 impide. Streamlit la
    trae desde 1.43 (`st.context.timezone`); antes de eso, o si el navegador
    no la manda, se cae a UTC y se dice.
    """
    try:
        name = st.context.timezone
        return zoneinfo.ZoneInfo(name) if name else zoneinfo.ZoneInfo("UTC")
    except Exception:                                   # noqa: BLE001
        return zoneinfo.ZoneInfo("UTC")


def with_kickoff(df, fixtures, tz=None):
    """Cambia la columna `fecha` por fecha y hora local cuando el ledger la tiene.

    La hora vive en ledger/fixtures.csv, aparte de las predicciones, porque
    cambia (aplazamientos) y las predicciones no. Un partido sin hora en el
    ledger —los emitidos antes de que existiera ese archivo, o los que la liga
    aun no confirmo— se queda con la fecha sola.
    """
    if fixtures.empty or "kickoff_utc" not in fixtures:
        return df
    tz = tz or viewer_tz()
    hours = fixtures.set_index("match_id")["kickoff_utc"]
    ko = df["match_id"].map(hours).fillna("")
    df = df.copy()
    df["fecha"] = [fmt_kickoff(k, d, tz) for k, d in zip(ko, df["match_date"])]
    return df


def fmt_kickoff(k, d, tz):
    """Hora UTC del ledger en la zona de quien mira; sin hora, la fecha sola."""
    if not k:
        return d
    utc = dt.datetime.fromisoformat(k).replace(tzinfo=dt.timezone.utc)
    return utc.astimezone(tz).strftime("%Y-%m-%d %H:%M %Z")


# Local primero, empate en medio, visitante al final: el orden en que se lee
# un partido. Se aplica igual a los proximos y a los ya jugados.
COLS_1X2 = {"H": "gana local", "D": "empate", "A": "gana visitante"}
ORDER_1X2 = ["gana local", "empate", "gana visitante"]

preds, results, metrics, fixtures, market_pre, postponed_log = load()
# La ultima opinion del mercado por partido. Se guarda cada cambio de linea;
# aqui solo interesa la ultima antes del kickoff.
PRE_COLS = {"pre_h": "mercado local", "pre_d": "mercado empate",
            "pre_a": "mercado visitante"}
if not market_pre.empty:
    market_pre = (market_pre.drop_duplicates("match_id", keep="last")
                  .set_index("match_id"))
    for c in list(PRE_COLS) + ["pre_o25"]:
        market_pre[c] = pd.to_numeric(market_pre[c], errors="coerce")


def with_market_pre(wide, cols=PRE_COLS):
    """Pega la opinion pre-partido del mercado a una tabla por partido, si
    el ledger la tiene. Sin ella, la tabla queda igual."""
    if market_pre.empty:
        return wide, []
    wide = wide.copy()
    # Texto, no numero: un partido sin cuota pre-partido (ya arranco cuando el
    # sistema miro, o esta fuera de la foto de la fuente) tiene que verse como
    # un guion. Streamlit Cloud pintaba 'None' en los nulos aunque el Styler
    # dijera otra cosa; con el texto hecho aqui no hay nada que interpretar.
    for src, dst in cols.items():
        v = wide["match_id"].map(market_pre[src])
        wide[dst] = v.map(lambda x: "—" if pd.isna(x) else f"{x:.1%}")
    return wide, list(cols.values())
champ = promotion.read_champion()
PRODUCTION_MODEL = champ["raw"]["model_version"] if champ else "(sin campeon)"
# El modelo de tarjetas en produccion. Puede convivir en el ledger con
# versiones anteriores (el w cambio el 10/09); aqui se muestra solo esta y
# 05_score evalua a todas.
# Su motor es el de live_markets.ENGINE y no el del campeon del 1X2. Se arma
# aqui con constantes que config.py exporta desde la F3, y no importando
# ENGINE, para que Streamlit Cloud no necesite Reboot (regla 9).
_OU_ENGINE = ModelConfig(xi=PRODUCTION_XI, reg=PRODUCTION_REG,
                         use_rho=PRODUCTION_USE_RHO)
OU_MODEL = ({k: live_markets.market_version(_OU_ENGINE, k) for k in LIVE_MARKETS}
            if champ else {})

st.title("Marcador antes que modelo")
st.caption(f"{len(LEAGUES)} ligas · modelo en producción `{PRODUCTION_MODEL}` · "
           "todo lo que se ve sale del ledger versionado en git · "
           f"horas en {viewer_tz().key}")

# --- Orden del tablero (regla 14) --------------------------------------------
# El orden de la pagina sale de aqui y no de donde cae cada bloque en el
# codigo: el codigo va en el orden en que se calculan las cosas, la pagina en
# el orden en que importan. Cada seccion reserva su lugar al arrancar y se
# llena cuando el script llega a ella; una que no tiene datos no se ve.
# Tres franjas, de lo que decide a lo que respalda:
SECTIONS = {
    # 1. Que pasa ahora y que hacer.
    "estado": "Estado en vivo",
    "decision": "Tablero de decisión",
    "proximos": "Próximos partidos",
    # 2. Como le fue al modelo.
    "jugados": "Partidos ya jugados",
    "goles": "Goles over/under 2.5",
    "tiros_puerta": "Tiros a puerta",
    "tarjetas": "Tarjetas amarillas",
    "calibracion": "Calibración",
    # 3. Por que confiar en lo de arriba.
    "campeon": "Campeón y desafíos",
    "diagnostico": "Dónde pierde contra el mercado",
    "salud_fixtures": "Salud de la fuente de fixtures",
    "salud_resultados": "Salud de la fuente de resultados",
    "otros": "Otros mercados",
    "backtest": "Referencia del backtest",
}
# Lo unico que se ve sin abrir nada: lo que exige que una persona haga algo.
ALERTS = st.container()
_SLOTS = {k: st.container() for k in SECTIONS}


def section(key, summary=None):
    """La seccion `key`, cerrada. La etiqueta lleva el veredicto en una linea
    para que el tablero cerrado se lea sin abrir nada."""
    label = SECTIONS[key] + (f" · _{summary}_" if summary else "")
    return _SLOTS[key].expander(label, expanded=False)


# --- El campeon y sus desafios ----------------------------------------------
challenges = pd.DataFrame(promotion.read_challenges())
_last = None if challenges.empty else challenges.iloc[-1]
with section("campeon", None if _last is None else
             f"último desafío {_last['decided_at'][:10]}: {_last['decision'].lower()}"):
    st.caption("Cada semana se busca una configuración nueva y se la enfrenta al "
               "campeón sobre partidos que ninguna de las dos vio. El campeón "
               "conserva el título salvo que lo derroten de forma concluyente: un "
               "empate estadístico lo gana el campeón. Los rechazos se muestran "
               "porque son la prueba de que el gate hace algo.")
    if champ:
        c = champ["raw"]
        st.markdown(f"**En producción:** `{c['model_version']}` · "
                    f"desde {c['promoted_at'][:10]} · _{c['promoted_because']}_")
    if challenges.empty:
        st.write("Todavía no se ha corrido ningún desafío.")
    else:
        view = challenges[["decided_at", "challenger", "champion", "diff",
                           "ci_low", "ci_high", "p_value", "decision", "n_matches"]].copy()
        view["decided_at"] = view["decided_at"].str[:10]
        view = view.rename(columns={"decided_at": "fecha", "challenger": "retador",
                                    "champion": "campeón", "diff": "diferencia",
                                    "p_value": "p", "decision": "veredicto",
                                    "n_matches": "partidos"})
        st.dataframe(view.iloc[::-1], use_container_width=True, hide_index=True)

# --- Donde falla ------------------------------------------------------------
diag_path = ledger.LEDGER_DIR / "diagnostics.csv"
diag = pd.DataFrame(ledger._read(diag_path)) if diag_path.exists() else pd.DataFrame()
if not diag.empty:
    diag = diag.astype({"n": int, "modelo": float, "mercado": float,
                        "brecha": float, "peso": float})
    _top = diag.sort_values("peso", ascending=False).iloc[0]
    with section("diagnostico", f"lo que más aporta a la brecha: {_top['grupo']} "
                                f"({_top['segmento']})"):
        st.caption("`brecha` es cuánto peor que el mercado en ese grupo. `aporta` "
                   "es cuánto de la brecha total viene de ahí (brecha × tamaño). "
                   "El grupo que hay que atacar es el que más aporta, no el de "
                   "mayor brecha. Esto genera hipótesis; no autoriza cambios: "
                   "cualquier idea que salga de aquí pasa por el gate igual.")
        seg = st.selectbox("Segmento", sorted(diag["segmento"].unique()))
        sub = diag[diag["segmento"] == seg].sort_values("peso", ascending=False)
        st.dataframe(sub[["grupo", "n", "modelo", "mercado", "brecha", "peso"]]
                     .rename(columns={"peso": "aporta"}),
                     use_container_width=True, hide_index=True)

if preds.empty:
    with section("estado", "sin predicciones en vivo todavía"):
        st.info("El ledger todavía no tiene predicciones en vivo. El loop las "
                "escribe cuando los próximos partidos entren en la ventana de la "
                "fuente, que es de pocos días. Lo de las otras secciones no "
                "depende de eso: sale del backtest.")
    theme.watermark()
    st.stop()

preds["prob"] = preds["prob"].astype(float)
# El match_id empieza por el codigo de liga, asi que la liga se deduce sin
# guardar una columna aparte.
preds["liga"] = preds["match_id"].str.split("_").str[0]
# La ultima fecha nueva que se supo de cada partido movido (el archivo guarda
# cada cambio).
postponed_all = ({} if postponed_log.empty else
                 {r["old_match_id"]: r.to_dict() for _, r in
                  postponed_log.drop_duplicates("old_match_id", keep="last").iterrows()})
# Fechas provisionales corregidas: el resultado del id real evalua a la
# prediccion vieja (la regla esta en ledger.provisional_aliases, la misma que
# usa 05_score). Aqui se le pone al resultado el id de la prediccion, y desde
# ahi todo el dashboard lo trata como un partido jugado mas. getattr: con un
# ledger.py viejo en memoria (regla 9) se salta el remapeo en vez de romperse.
_aliases_fn = getattr(ledger, "provisional_aliases", None)
aliases = (_aliases_fn(preds.to_dict("records"), postponed_all)
           if _aliases_fn and postponed_all else {})
if aliases and not results.empty:
    own = set(results["match_id"])
    results["match_id"] = results["match_id"].replace(
        {new: old for old, new in aliases.items() if old not in own})
played = set(results["match_id"]) if not results.empty else set()
# Aplazados: los movidos que no tienen resultado. Uno que lo tenga con el id
# viejo se jugo en su fecha (el resultado manda); uno con fecha provisional
# corregida y resultado ya quedo arriba como jugado.
postponed = {m: r for m, r in postponed_all.items() if m not in played}


def awaiting_results(preds, fixtures, played, postponed=(), match_hours=2):
    """Partidos predichos cuyo kickoff ya paso y que aun no tienen resultado.

    Es lo que separa "no se jugo nada" de "se jugo y la fuente de resultados
    no lo ha publicado". Se decide con la hora de ledger/fixtures.csv, no con
    la fuente de resultados, que es justo la que puede ir atrasada. Un partido
    dura ~2 h; antes de eso "kickoff pasado" no significa "jugado". Sin hora
    confirmada, cuenta cuando el dia entero ya paso. Los aplazados no esperan
    nada: su resultado llega con otro id.
    """
    now = dt.datetime.now(dt.timezone.utc)
    limit = (now - dt.timedelta(hours=match_hours)).strftime("%Y-%m-%dT%H:%M")
    if fixtures.empty or "kickoff_utc" not in fixtures:
        with_ko, ko_past = set(), set()
    else:
        known = fixtures[fixtures["kickoff_utc"] != ""]
        with_ko = set(known["match_id"])
        ko_past = set(known.loc[known["kickoff_utc"] <= limit, "match_id"])
    dates = preds.drop_duplicates("match_id").set_index("match_id")["match_date"]
    day_past = {m for m, d in dates.items()
                if m not in with_ko and d < now.date().isoformat()}
    return ((ko_past & set(dates.index)) | day_past) - played - set(postponed)


awaiting = awaiting_results(preds, fixtures, played, postponed)

# El marcador PROVISIONAL (fuente de fixtures) de lo que espera el oficial.
# Se muestra y se resume, pero no entra a ninguna metrica del ledger.
prov = {}
if not fixtures.empty and "prov_score" in fixtures:
    prov = {r["match_id"]: r["prov_score"]
            for _, r in fixtures.iterrows()
            if r["prov_score"] and r["match_id"] in awaiting}


def prov_outcome(score):
    hg, ag = (int(x) for x in score.split("-"))
    return "H" if hg > ag else ("A" if ag > hg else "D")

# Desde el 2026-09-10 el ledger trae mas de un mercado. Todo lo que sigue hasta
# las secciones over/under es el 1X2; las filas de los otros se apartan aqui.
all_preds = preds
preds = all_preds[all_preds["market"] == "1X2"]

# --- Estado general ---------------------------------------------------------
live = metrics[metrics["eval_set"] == "live"] if not metrics.empty else pd.DataFrame()
test = metrics[metrics["eval_set"] == "test"] if not metrics.empty else pd.DataFrame()

# Subconjuntos del modelo sobre exactamente los partidos de cada referencia
# (05_score los escribe como 'live@close' y 'live@pre'): asi la diferencia
# es sobre los mismos partidos a los dos lados, o no se muestra.
live_all = metrics[metrics["eval_set"].str.startswith("live")] if not metrics.empty else pd.DataFrame()


def paired(model, market, ref_name, subset):
    """(log-loss modelo, log-loss referencia, n) sobre los mismos partidos,
    o None si la referencia no tiene filas para ese mercado."""
    if live_all.empty:
        return None
    ref = live_all[(live_all["model_version"] == ref_name) & (live_all["market"] == market)
                   & (live_all["eval_set"] == "live")]
    own = live_all[(live_all["model_version"] == model) & (live_all["market"] == market)
                   & (live_all["eval_set"] == subset)]
    if ref.empty or own.empty:
        return None
    return (float(own.iloc[0]["log_loss"]), float(ref.iloc[0]["log_loss"]),
            int(ref.iloc[0]["n_matches"]))


# El veredicto se calcula antes de abrir la seccion porque va en su etiqueta.
row = live[live["model_version"] == PRODUCTION_MODEL] if not live.empty else pd.DataFrame()
ll = delta = note = None
if not row.empty:
    ll = float(row.iloc[0]["log_loss"])
    # La referencia que importa es la cuota de CIERRE, que llega dias
    # despues del marcador. Mientras no este, se compara contra el
    # mercado PRE-partido; y si tampoco, contra Elo del backtest.
    close = paired(PRODUCTION_MODEL, "1X2", "market-avgclose-v1", "live@close")
    pre = paired(PRODUCTION_MODEL, "1X2", "market-pre-v1", "live@pre")
    ref = test[test["model_version"] == "baseline-elo-v1"]
    if close:
        delta = f"{close[0] - close[1]:+.4f} vs cierre"
        note = (f"Cuota de cierre sobre {close[2]} partidos: {close[1]:.4f} "
                f"(modelo sobre esos mismos: {close[0]:.4f}).")
    elif pre:
        delta = f"{pre[0] - pre[1]:+.4f} vs mercado pre"
        note = (f"Todavía sin cuota de cierre (llega días después del marcador). "
                f"Mercado pre-partido sobre {pre[2]} partidos: {pre[1]:.4f} "
                f"(modelo sobre esos mismos: {pre[0]:.4f}).")
    elif not ref.empty:
        delta = f"{ll - float(ref.iloc[0]['log_loss']):+.4f} vs Elo (backtest)"
estado_summary = (f"log-loss 1X2 {ll:.4f}" + (f" ({delta})" if delta else "")
                  + f" · {len(played)} jugados" if ll is not None
                  else f"{len(played)} jugados, sin log-loss en vivo todavía")
if awaiting:
    estado_summary += f" · {len(awaiting)} esperando resultado"

with section("estado", estado_summary):
    c1, c2, c3, c4 = st.columns(4)
    n_matches = preds["match_id"].nunique()
    c1.metric("Partidos predichos", n_matches)
    c2.metric("Ya jugados", len(played),
              delta=f"{len(awaiting)} esperando resultado" if awaiting else None,
              delta_color="off")
    if ll is not None:
        c3.metric(f"log-loss en vivo · {row.iloc[0]['n_matches']} partidos",
                  f"{ll:.4f}", delta, delta_color="inverse")
        c4.metric("Acierto", f"{float(row.iloc[0]['accuracy'])*100:.0f}%")
        if note:
            st.caption(note + " Negativo = el modelo va por delante. Con pocos "
                       "partidos cambia de signo de una jornada a otra; no es "
                       "concluyente hasta que pase por el bootstrap.")

    if awaiting:
        st.info(f"**{len(awaiting)} partidos ya se jugaron y todavía no cuentan.** "
                "La fuente de resultados publica cuando quiere (no en tiempo real) "
                "y el marcador se recalcula una vez al día cuando ya los trae. No es "
                "un fallo del sistema: la predicción quedó escrita antes del partido "
                "y se cruza con el resultado cuando llegue. En «Salud de la fuente "
                "de resultados» se ve hasta qué fecha llega la fuente.")
    if prov:
        # Vista previa con el marcador provisional: acierto y log-loss del
        # campeon, y el mercado pre-partido sobre los MISMOS partidos cuando lo
        # hay. Se calcula aqui, al vuelo, y no se guarda: no es el track record.
        from marcador.scoring import log_loss as _ll
        pm = preds[(preds["model_version"] == PRODUCTION_MODEL)
                   & preds["match_id"].isin(prov)]
        probs = {m: dict(zip(g["outcome"], g["prob"])) for m, g in pm.groupby("match_id")}
        probs = {m: p for m, p in probs.items() if len(p) == 3}
        actual = {m: prov_outcome(prov[m]) for m in probs}
        hits = sum(max(p, key=p.get) == actual[m] for m, p in probs.items())
        ids = list(probs)
        ll_model = _ll([probs[m] for m in ids], [actual[m] for m in ids]) if ids else 0.0
        with_mkt = [m for m in ids if not market_pre.empty and m in market_pre.index
                    and pd.notna(market_pre.loc[m, "pre_h"])]
        txt = (f"**Provisional, con el marcador de la fuente de fixtures "
               f"({len(probs)} partidos):** acierto {hits}/{len(probs)} · "
               f"log-loss del modelo {ll_model:.4f}")
        if with_mkt:
            ll_m = _ll([probs[m] for m in with_mkt], [actual[m] for m in with_mkt])
            ll_k = _ll([{"H": market_pre.loc[m, "pre_h"], "D": market_pre.loc[m, "pre_d"],
                         "A": market_pre.loc[m, "pre_a"]} for m in with_mkt],
                       [actual[m] for m in with_mkt])
            txt += (f" · sobre los {len(with_mkt)} con cuota pre-partido: modelo "
                    f"{ll_m:.4f} vs mercado {ll_k:.4f} ({ll_m - ll_k:+.4f})")
        st.caption(txt + ". No entra al ledger de métricas; el oficial llega con "
                   "la cuota de cierre. Con tan pocos partidos es ruido (regla 6).")
    if len(played) < 100:
        st.info(f"Solo {len(played)} partidos jugados. Un log-loss con tan pocos "
                   "datos se mueve muchísimo y no significa nada todavía; hacen "
                   "falta ~100 para que el número se estabilice.")

# --- Próximos partidos ------------------------------------------------------
upcoming = preds[~preds["match_id"].isin(played | awaiting | set(postponed))]

# Los parones salen del calendario completo de la fuente (ledger/calendar.csv,
# lo escribe 04_predict). Se lee con _read y no con una funcion nueva del
# ledger para no depender de un Reboot app en Streamlit Cloud (regla 9).
calendar = pd.DataFrame(ledger._read(ledger.LEDGER_DIR / "calendar.csv"))
today_iso = dt.datetime.now(dt.timezone.utc).date().isoformat()
current_break = next_break = None
if not calendar.empty:
    general = calendar[calendar["league"] == "ALL"].sort_values("last_match")
    now_rows = general[(general["last_match"] < today_iso)
                       & (general["next_match"] > today_iso)]
    ahead = general[general["last_match"] >= today_iso]
    current_break = now_rows.iloc[0] if not now_rows.empty else None
    next_break = ahead.iloc[0] if not ahead.empty else None
n_up = upcoming["match_id"].nunique()
proximos_summary = f"{n_up} por jugar"
if postponed:
    proximos_summary += f" · {len(postponed)} movidos de fecha"
if current_break is not None:
    # Un paron explica por que no hay nada nuevo: va en la etiqueta para que
    # no haga falta abrir la seccion para saber que no es un fallo.
    proximos_summary += f" · parón general hasta el {current_break['next_match']}"
with section("proximos", proximos_summary):
    if current_break is not None:
        st.info(f"**Parón general:** ninguna de las cinco ligas juega entre el "
                f"{current_break['last_match']} y el {current_break['next_match']} "
                f"({current_break['idle_days']} días sin partidos). Lo anuncia el "
                "calendario de la fuente; que no haya predicciones nuevas no es un "
                "fallo.")
    elif next_break is not None:
        st.caption(f"Próximo parón general según el calendario: ninguna liga "
                   f"juega entre el {next_break['last_match']} y el "
                   f"{next_break['next_match']} ({next_break['idle_days']} días "
                   "sin partidos).")
    if not market_pre.empty:
        st.caption("`mercado …` es la probabilidad implícita del promedio de casas "
                   "**antes** del partido, sin margen, la última que se registró. "
                   "Es contexto, no una señal: con la brecha que el modelo trae del "
                   "backtest, una diferencia grande dice que el modelo se equivoca, "
                   "no que el mercado.")


    def table_1x2(df, provisional=False):
        """Fecha y hora local, probabilidades del modelo y, si estan, las del
        mercado pre-partido. Sirve igual para los por jugar y los que esperan;
        a estos ultimos se les pega el marcador provisional si ya se sabe."""
        wide = (df.pivot_table(index=["match_id", "match_date", "home_team",
                                      "away_team"],
                               columns="outcome", values="prob")
                .reset_index().rename(columns=COLS_1X2))
        wide = with_kickoff(wide, fixtures).sort_values(["match_date", "fecha"])
        wide, mcols = with_market_pre(wide)
        extra = []
        if provisional:
            wide["provisional"] = wide["match_id"].map(prov).fillna("—")
            inv = {v: k for k, v in COLS_1X2.items()}

            def _hit(r):
                if r["provisional"] == "—":
                    return "—"
                best = inv[max(ORDER_1X2, key=lambda c: r[c])]
                return "✓" if best == prov_outcome(r["provisional"]) else "✗"
            wide["acertó"] = wide.apply(_hit, axis=1)
            extra = ["provisional", "acertó"]
        view = (wide.rename(columns={"home_team": "local", "away_team": "visitante"})
                [["fecha", "local", "visitante"] + extra + ORDER_1X2 + mcols])
        st.dataframe(view.style.format({c: "{:.1%}" for c in ORDER_1X2}),
                     use_container_width=True, hide_index=True)


    if awaiting:
        st.markdown(f"#### Jugados, esperando resultado ({len(awaiting)})")
        st.caption("Lo que se predijo queda tal cual; el resultado se cruza "
                   "cuando la fuente lo publique. Los que muestran solo la fecha se predijeron sin "
                   "hora confirmada, y esa fecha puede haber sido provisional: si "
                   "el partido se jugó otro día, pasa a «Aplazados» cuando la "
                   "fuente la corrija.")
        table_1x2(preds[preds["match_id"].isin(awaiting)], provisional=True)


    def table_postponed(df):
        """La prediccion emitida para la fecha original, con la fecha nueva al lado.

        No se evalua nunca: se emitio para un partido que ese dia no se jugo. El
        partido se vuelve a predecir con su id nuevo cuando entra en la ventana, y
        esa es la prediccion que cuenta.
        """
        if df.empty:
            return
        tz = viewer_tz()
        wide = (df.pivot_table(index=["match_id", "match_date", "home_team",
                                      "away_team"],
                               columns="outcome", values="prob")
                .reset_index().rename(columns=COLS_1X2))
        wide = with_kickoff(wide, fixtures).sort_values(["match_date", "fecha"])
        wide["nueva fecha"] = [
            fmt_kickoff(postponed[m]["new_kickoff_utc"],
                        postponed[m]["new_match_id"].split("_")[1] + " (hora sin confirmar)",
                        tz)
            for m in wide["match_id"]]
        view = (wide.rename(columns={"home_team": "local", "away_team": "visitante",
                                     "fecha": "fecha original"})
                [["fecha original", "nueva fecha", "local", "visitante"] + ORDER_1X2])
        # Sin hora con la que se predijo = la fecha original nunca fue firme.
        view.insert(2, "motivo", [
            "aplazado · no se evalúa" if postponed[m].get("old_kickoff_utc")
            else "fecha provisional · se evalúa" if m in aliases
            else "fecha provisional · cuenta la nueva"
            for m in wide["match_id"]])
        st.dataframe(view.style.format({c: "{:.1%}" for c in ORDER_1X2}),
                     use_container_width=True, hide_index=True)


    if postponed:
        st.markdown(f"#### Movidos de fecha ({len(postponed)})")
        st.caption("Lo que se predijo queda en el ledger tal cual. Un "
                   "**aplazado** (se predijo con hora confirmada) **no se evalúa**: ese día no se jugó, y el "
                   "partido se predice de nuevo con su fecha nueva. Una **fecha "
                   "provisional corregida** (se predijo sin hora, y la fecha era un "
                   "comodín de la fuente) **sí se evalúa** con el resultado del "
                   "partido real: es el mismo partido, predicho antes de jugarse. "
                   "Si el partido real ya tiene predicción propia, cuenta esa.")
        table_postponed(preds[preds["match_id"].isin(postponed)])
    if upcoming.empty:
        st.write("Nada pendiente ahora mismo.")
    else:
        if awaiting or postponed:
            st.markdown(f"#### Por jugar ({upcoming['match_id'].nunique()})")
        table_1x2(upcoming)

# --- Tablero de decisión ----------------------------------------------------
# Modulo nuevo desde el 2026-10-11. Si Streamlit Cloud no se reinicio despues
# del push que lo trajo, el import falla (regla 9): se avisa y el resto del
# dashboard sigue.
try:
    from marcador import betting
except ImportError:
    betting = None

# Lo que dice "apuesta a esto" solo se muestra en local, con
# MARCADOR_MODO_APUESTAS=1. El dashboard publico mide y avisa; no da picks.
PRIVATE_BETS = os.environ.get("MARCADOR_MODO_APUESTAS") == "1"
OUT_LABEL = {"H": "local", "D": "empate", "A": "visitante",
             "OVER": "más de", "UNDER": "menos de"}
LIGHT = {"verde": "🟢", "amarillo": "🟡", "rojo": "🔴", "gris": "⚪"}

# Los semaforos se calculan antes de abrir la seccion: van en su etiqueta.
lights, light_detail = {}, {}
if betting is None:
    ALERTS.warning("**Tablero de decisión:** necesita un **Reboot app** en "
                   "Streamlit Cloud (llegó un módulo nuevo y el proceso no se "
                   "reinició).")
else:
    prod_versions = {PRODUCTION_MODEL} | set(OU_MODEL.values())
    b_pre = betting.pre_before_kickoff(ledger.read_market_pre(),
                                       ledger.read_fixtures())
    b_sels = betting.selections(ledger.read_predictions(), b_pre, prod_versions)
    b_results = {r["match_id"]: r for r in ledger.read_results()}
    for market in betting.PRICED_MARKETS:
        lights[market], light_detail[market] = betting.traffic_light(
            b_sels, b_results, b_pre, market)
decision_summary = ("necesita Reboot app" if betting is None else
                    " · ".join(f"{m} {LIGHT[s]}" for m, s in lights.items())
                    + (" · sin ventaja demostrada: no apostar"
                       if "verde" not in lights.values() else ""))

with section("decision", decision_summary):
    if betting is None:
        st.write("Esta sección necesita un **Reboot app** en Streamlit Cloud.")
    else:
        st.caption("Una probabilidad alta no es una buena apuesta: el favorito al "
                   "80 % ya lo paga la casa a 1.20. Lo que decide es si el modelo "
                   "le gana **al mercado**, medido con bootstrap pareado (regla 6). "
                   "Sin 🟢, la recomendación es no apostar.")
        cols = st.columns(len(betting.PRICED_MARKETS) + 1)
        for col, market in zip(cols, betting.PRICED_MARKETS):
            state, detail = lights[market], light_detail[market]
            advice = betting.ADVICE[state]
            if state == "verde" and not PRIVATE_BETS:
                advice = "Ventaja demostrada en vivo."
            # Tres niveles: el mercado y su semaforo, lo que hay que hacer, y
            # los intervalos que lo respaldan, que son el detalle.
            col.markdown(f"#### {market} {LIGHT[state]}")
            col.markdown(advice)
            lines = []
            for ref, res in detail.items():
                if res:
                    d, lo, hi, _, n = res
                    lines.append(f"vs {ref}: {d:+.4f} [{lo:+.4f}, {hi:+.4f}] · n={n}")
            if lines:
                col.caption("  \n".join(lines))
        cols[-1].markdown("#### Tarjetas y tiros ⚪")
        cols[-1].markdown(betting.ADVICE["gris"])
        cols[-1].caption("Le ganan a su frecuencia base; contra la casa no se "
                         "puede medir.")

        # Las 10 mas probables de la proxima jornada. Por jugar = kickoff por
        # delante; "sin resultado" incluiria partidos aplazados.
        now16 = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M")
        ko_map = ({} if fixtures.empty else
                  dict(zip(fixtures["match_id"], fixtures["kickoff_utc"].fillna(""))))
        pend = [x for x in b_sels if x["match_id"] not in b_results
                and (ko_map.get(x["match_id"]) > now16 if ko_map.get(x["match_id"])
                     else x["match_date"] >= now16[:10])]
        if pend:
            nxt = min(x["jornada"] for x in pend)
            only_priced = st.toggle("Solo mercados con precio (1X2 y goles)",
                                    value=True,
                                    help="Sin precio no hay forma de saber si la "
                                         "cuota de la casa paga lo que el modelo dice.")
            top = betting.top_by_jornada([x for x in pend if x["jornada"] == nxt],
                                         priced_only=only_priced)
            # Con menos de 10 ya estan todas las de la jornada: el titulo dice
            # cuantas son y cuantos partidos quedan, en vez de prometer 10.
            title = f"Las {len(top)} más probables · jornada que empieza el {nxt}"
            if top and len(top) < 10:
                n_left = len({x["match_id"] for x in top})
                title += (f" · {'queda' if n_left == 1 else 'quedan'} {n_left} "
                          f"{'partido' if n_left == 1 else 'partidos'} por jugar")
            st.markdown(f"#### {title}")
            if not top:
                st.write("Todavía no hay líneas del mercado para esta jornada.")
            else:
                tv = pd.DataFrame(top)
                tv = with_kickoff(tv, fixtures)
                tv["selección"] = [f"{m} · {OUT_LABEL.get(o, o)}"
                                   for m, o in zip(tv["market"], tv["outcome"])]
                tv["modelo"] = tv["p_model"].map(lambda x: f"{x:.1%}")
                tv["mercado"] = tv["p_pre"].map(
                    lambda x: "—" if x is None or pd.isna(x) else f"{x:.1%}")
                tv["cuota mínima"] = tv["min_odds"].map(lambda x: f"{x:.2f}")
                tv["qué hacer"] = [
                    ("Apostar si la cuota ≥ mínima" if PRIVATE_BETS else "Ventaja demostrada")
                    if lights.get(m) == "verde" else "No apostar"
                    for m in tv["market"]]
                tv["partido"] = tv["home_team"] + " – " + tv["away_team"]
                # La prediccion se congela al emitirse (regla 3): sin esta columna
                # el top 10 se lee como un calculo de ahora. Tras un push sin
                # reboot, betting.selections viejo no trae created_at (regla 9).
                cols = ["qué hacer", "partido", "selección", "cuota mínima",
                        "modelo", "mercado", "fecha"]
                if "created_at" in tv:
                    tz = viewer_tz()
                    tv["emitida"] = [fmt_kickoff(c, "—", tz) if c else "—"
                                     for c in tv["created_at"]]
                    cols.append("emitida")
                # Lo que decide va a la izquierda: en un celular la tabla se
                # corta por la derecha y lo ultimo solo se ve desplazando.
                st.dataframe(tv[cols], use_container_width=True, hide_index=True)
                st.caption("`cuota mínima` = 1 / probabilidad del modelo: a una cuota "
                           "menor la apuesta pierde dinero aunque el modelo tenga "
                           "razón. `mercado` es el promedio de casas sin margen, la "
                           "última línea antes del partido. `emitida` es cuándo se "
                           "calculó la predicción: no se recalcula después, así que "
                           "no ve lo que movió la línea desde entonces. De cada "
                           "partido y mercado sale un solo lado: el que el modelo "
                           "ve más probable.")

        # Paper trading: las reglas aplicadas a lo ya jugado, sin dinero.
        st.markdown("#### Paper trading")
        st.caption("Qué habría pasado apostando 1 unidad con cada regla, sobre "
                   "los partidos ya jugados.")

        def _ci(t):
            m, lo, hi = t
            if m is None:
                return "—"
            if lo is None:
                return f"{m:+.1%} (sin IC)"
            return f"{m:+.1%} [{lo:+.1%}, {hi:+.1%}]"
        pt_rows = []
        for key, (label, sm, _) in betting.paper_trading(b_sels, b_results).items():
            # CLV y el ROI realista primero, por la misma razon que en el top 10.
            pt_rows.append({
                "regla": label, "CLV": _ci(sm["clv"]),
                f"ROI con margen {betting.TYPICAL_MARGIN:.1%}": _ci(sm["roi_net"]),
                "apuestas": sm["n"],
                "acierto": "—" if sm["hit_rate"] is None else f"{sm['hit_rate']:.0%}",
                "ROI sin margen (techo)": _ci(sm["roi_fair"])})
        st.dataframe(pd.DataFrame(pt_rows), use_container_width=True, hide_index=True)
        st.caption("Se calcula del ledger, no se guarda aparte: la predicción y la "
                   "línea del mercado ya están escritas antes del kickoff. La "
                   "apuesta se toma a la línea pre-partido. `techo` es esa cuota "
                   "sin margen, que ninguna casa paga; `con margen` resta el margen "
                   "promedio medido en el histórico. `CLV` es cuánto se movió el "
                   "mercado hacia la apuesta hasta el cierre: positivo es la señal "
                   "temprana de que se sabe algo. Con menos de 30 apuestas no hay "
                   "intervalo (sin IC) y el número es ruido.")

# --- Lo ya jugado -----------------------------------------------------------
if played:
    with section("jugados", f"{len(played)} partidos con resultado oficial"):
        done = preds[preds["match_id"].isin(played)]
        wide = done.pivot_table(index="match_id", columns="outcome",
                                values="prob").reset_index()
        merged = results.merge(wide, on="match_id")
        merged["marcador"] = merged["fthg"].astype(str) + "-" + merged["ftag"].astype(str)
        merged["le dio al resultado"] = [r[r["ftr"]] for _, r in merged.iterrows()]
        # 'acerto' = el resultado real era el mas probable segun el modelo. Es lo
        # primero que pregunta cualquiera, y por eso se muestra; pero es accuracy,
        # y accuracy no decide nada (regla 5): un 34-33-33 que 'acierta' no sabia
        # nada, y un 60% que falla una vez de cada tres esta haciendo su trabajo.
        # Lo que si mide es la columna de al lado: cuanta probabilidad le dio a
        # lo que paso. Ese numero es el que entra al log-loss.
        merged["acerto"] = [
            "✓" if max("HDA", key=lambda o: r[o]) == r["ftr"] else "✗"
            for _, r in merged.iterrows()]
        merged["resultado"] = merged["ftr"].map({"H": "local", "D": "empate",
                                                  "A": "visitante"})
        # El mercado, si el ledger lo trae para ese partido: cuanta probabilidad
        # le dio la cuota de cierre a lo que paso, y la diferencia con el modelo.
        # Es la comparacion que define el proyecto, partido a partido.
        def _mkt(r):
            """(probabilidad, 'cierre'|'pre'|'—'): la cuota de cierre si el
            ledger ya la tiene; si no, la pre-partido; si no, nada."""
            v = r.get("market_" + r["ftr"].lower(), "")
            if v not in ("", None) and v == v:
                return float(v), "cierre"
            if not market_pre.empty and r["match_id"] in market_pre.index:
                v = market_pre.loc[r["match_id"], "pre_" + r["ftr"].lower()]
                if pd.notna(v):
                    return float(v), "pre"
            return None, "—"
        _m = [_mkt(r) for _, r in merged.iterrows()]
        merged["mercado le dio"] = [x[0] for x in _m]
        merged["cuota"] = [x[1] for x in _m]
        merged["vs mercado"] = merged["le dio al resultado"] - merged["mercado le dio"]
        merged = with_kickoff(merged.rename(columns=COLS_1X2), fixtures)
        view = (merged.sort_values(["match_date", "fecha"], ascending=False)
                .rename(columns={"home_team": "local", "away_team": "visitante"})
                [["fecha", "local", "visitante", "marcador", "resultado", "acerto"]
                 + ORDER_1X2 + ["le dio al resultado", "mercado le dio", "cuota", "vs mercado"]])
        st.caption("`acertó` es si el resultado real era el más probable. Es "
                   "contexto, no criterio. Las que cuentan son las tres últimas: "
                   "cuánta probabilidad puso el modelo en lo que pasó, cuánta puso "
                   "el mercado (`cuota` dice si es la de cierre o, mientras no "
                   "llegue, la pre-partido), y la diferencia. **Positivo = el modelo "
                   "vio más que el mercado en ese partido.** Sumado sobre cientos de "
                   "partidos, eso es el log-loss de «Estado en vivo».")
        st.dataframe(view.style.format({c: "{:.1%}" for c in ORDER_1X2}
                                       | {"le dio al resultado": "{:.1%}",
                                          "mercado le dio": "{:.1%}",
                                          "vs mercado": "{:+.1%}"}, na_rep="—")
                     .map(lambda v: ("color: #3fb950" if v > 0 else "color: #f85149")
                          if isinstance(v, float) and v == v else "",
                          subset=["vs mercado"]),
                     use_container_width=True, hide_index=True)

    # --- Calibración --------------------------------------------------------
    with section("calibracion", f"{len(played)} partidos · cuando dice 70 %, ¿pasa 7 de 10?"):
        st.caption("Cuando el modelo dice 70%, ¿pasa 7 de cada 10 veces? "
                   "Los puntos deberían caer sobre la diagonal. Es el gráfico que "
                   "revela si el modelo es exagerado o tímido, que ninguna métrica "
                   "de un solo número muestra.")
        rows = []
        for _, r in done.iterrows():
            actual = results.loc[results["match_id"] == r["match_id"], "ftr"].iloc[0]
            rows.append({"prob": r["prob"], "acerto": int(r["outcome"] == actual)})
        cal = pd.DataFrame(rows)
        cal["bucket"] = (cal["prob"] * 10).astype(int).clip(0, 9) / 10 + 0.05
        grp = cal.groupby("bucket").agg(prometio=("prob", "mean"),
                                        ocurrio=("acerto", "mean"),
                                        n=("acerto", "size")).reset_index()
        grp = grp[grp["n"] >= 3]
        if grp.empty:
            st.write("Aún no hay suficientes predicciones por bucket para dibujarla.")
        else:
            # Streamlit reparte los colores del tema por orden alfabetico de la
            # serie: "frecuencia real" va antes que "ideal" y se lleva el color de
            # accion; la diagonal queda apagada.
            chart = grp.set_index("prometio")[["ocurrio"]].rename(
                columns={"ocurrio": "frecuencia real"})
            chart["ideal"] = chart.index
            st.line_chart(chart)
            st.dataframe(grp.style.format({"prometio": "{:.1%}", "ocurrio": "{:.1%}"}),
                         use_container_width=True, hide_index=True)

# --- Los otros mercados -----------------------------------------------------
# --- Mercados over/under en vivo ---------------------------------------------
# Una seccion por mercado de LIVE_MARKETS. La referencia es la frecuencia base
# (emitida por el loop como base-freq-v1) y, donde la fuente publica cuota
# —solo goles 2.5—, tambien el mercado, leido de results.csv.
def _mkt_ou(r, market_code):
    """La probabilidad de over del mercado para ese partido, si el ledger la
    tiene. Solo goles 2.5 la tiene."""
    if market_code != "GOLES_OU25":
        return None
    v = r.get("market_o25", "")
    return float(v) if v not in ("", None) and v == v else None


def ou_section(key, blurb):
    code_prefix = BY_KEY[key].key.upper() + "_OU"
    df = all_preds[all_preds["market"].str.startswith(code_prefix)]
    if df.empty:
        return
    model = OU_MODEL.get(key, "")
    if not model:
        # Streamlit Cloud puede tener un config.py viejo en memoria (ver README,
        # 'reboot'). Antes que dejar la seccion vacia, se toma la version mas
        # reciente que el ledger tenga para este mercado: el ledger si llega
        # fresco. La anotacion de abajo dice que paso.
        cands = df[df["model_version"] != BASE_MODEL]
        if not cands.empty:
            model = cands.sort_values("created_at")["model_version"].iloc[-1]
    n_up = df.loc[~df["match_id"].isin(played | set(postponed)), "match_id"].nunique()
    n_done = df.loc[df["match_id"].isin(played), "match_id"].nunique()
    with section(key, f"{n_up} por jugar · {n_done} jugados"):
        st.caption(blurb + f" Modelo en producción: `{model}`.")
        df = df.copy()
        df["linea"] = df["market"].str.replace(code_prefix, "", regex=False)
        df["linea"] = ">" + df["linea"].str[0] + "." + df["linea"].str[1]
        lines = sorted(df["linea"].unique())
        d_model = df[(df["model_version"] == model) & (df["outcome"] == "OVER")]
        d_base = df[(df["model_version"] == BASE_MODEL) & (df["outcome"] == "OVER")]

        # Marcador: modelo contra base y, si existe, contra el mercado, por linea.
        live_ou = live[live["market"].str.startswith(code_prefix)] if not live.empty else pd.DataFrame()
        if not live_ou.empty:
            cols = st.columns(len(lines))
            for col, line in zip(cols, lines):
                code = code_prefix + line[1] + line[3]
                m = live_ou[(live_ou["market"] == code) & (live_ou["model_version"] == model)]
                b = live_ou[(live_ou["market"] == code) & (live_ou["model_version"] == BASE_MODEL)]
                if m.empty:
                    continue
                # Cierre si ya llego; si no, pre-partido; si no, la base. Siempre
                # sobre los mismos partidos a los dos lados.
                close = paired(model, code, "market-avgclose-v1", "live@close")
                pre = paired(model, code, "market-pre-v1", "live@pre")
                if close:
                    delta, cap = f"{close[0] - close[1]:+.4f} vs cierre", f"cierre {close[1]:.4f} ({close[2]})"
                elif pre:
                    delta, cap = f"{pre[0] - pre[1]:+.4f} vs mercado pre", f"mercado pre {pre[1]:.4f} ({pre[2]})"
                elif not b.empty:
                    delta, cap = f"{float(m.iloc[0]['log_loss']) - float(b.iloc[0]['log_loss']):+.4f} vs base", None
                else:
                    delta, cap = None, None
                col.metric(f"log-loss {line} · {m.iloc[0]['n_matches']} partidos",
                           f"{float(m.iloc[0]['log_loss']):.4f}", delta, delta_color="inverse")
                if not b.empty:
                    col.caption((cap + " · " if cap else "") + f"base {float(b.iloc[0]['log_loss']):.4f}")

        up = d_model[~d_model["match_id"].isin(played | set(postponed))]
        if not up.empty:
            wide = (up.pivot_table(index=["match_id", "match_date", "home_team", "away_team"],
                                   columns="linea", values="prob").reset_index())
            wide = with_kickoff(wide, fixtures).sort_values(["match_date", "fecha"])
            # Solo goles 2.5 tiene cuota pre-partido en la fuente.
            mcols = []
            if key == "goles":
                wide, mcols = with_market_pre(wide, {"pre_o25": "mercado >2.5"})
            view = (wide.rename(columns={"home_team": "local", "away_team": "visitante"})
                    [["fecha", "local", "visitante"] + lines + mcols])
            st.dataframe(view.style.format({l: "{:.1%}" for l in lines}),
                         use_container_width=True, hide_index=True)

        done = d_model[d_model["match_id"].isin(played)]
        if done.empty:
            return
        # El marcador llega en horas por la API; el total de tarjetas o tiros solo
        # llega cuando la fuente oficial completa la fila. Mientras tanto, decirlo
        # en vez de dejar un selector sobre una tabla vacia.
        have = results[results["match_id"].isin(done["match_id"])]
        if not any(live_markets.actual_total(key, r) is not None for _, r in have.iterrows()):
            st.caption(f"{done['match_id'].nunique()} partidos jugados, pero el total de "
                       f"{BY_KEY[key].label.lower()} solo llega cuando la fuente oficial "
                       "completa la fila (cuota de cierre, tarjetas y tiros). Todavía no.")
            return
        pick = (st.selectbox("Línea", lines, index=min(1, len(lines) - 1), key=f"{key}_line")
                if len(lines) > 1 else lines[0])
        code = code_prefix + pick[1] + pick[3]
        m_w = done[done["linea"] == pick].set_index("match_id")["prob"]
        b_w = d_base[d_base["linea"] == pick].set_index("match_id")["prob"]
        res = results[results["match_id"].isin(m_w.index)].copy()
        res["total"] = [live_markets.actual_total(key, r) for _, r in res.iterrows()]
        res = res[res["total"].notna()]
        if res.empty:
            return
        thr = float(pick[1:])
        over = res["total"] > thr
        p_m, p_b = res["match_id"].map(m_w), res["match_id"].map(b_w)
        p_k = pd.Series([_mkt_ou(r, code) for _, r in res.iterrows()], index=res.index, dtype=float)
        # Lo que cada uno le dio a lo que paso: P(over) si hubo over, si no
        # 1 - P(over). La misma columna 'le dio al resultado' del 1X2.
        res["modelo le dio"] = p_m.where(over, 1 - p_m)
        res["base le dio"] = p_b.where(over, 1 - p_b)
        res["mercado le dio"] = p_k.where(over, 1 - p_k)
        has_mkt = res["mercado le dio"].notna().any()
        ref_col = "mercado le dio" if has_mkt else "base le dio"
        res["vs " + ("mercado" if has_mkt else "base")] = res["modelo le dio"] - res[ref_col]
        res["paso"] = over.map({True: "over", False: "under"})
        res = with_kickoff(res, fixtures)
        total_label = BY_KEY[key].label.lower()
        cols_show = ["fecha", "local", "visitante", "total", "paso", "modelo le dio",
                     "base le dio"] + (["mercado le dio"] if has_mkt else []) + \
                    ["vs " + ("mercado" if has_mkt else "base")]
        view = (res.sort_values(["match_date", "fecha"], ascending=False)
                .rename(columns={"home_team": "local", "away_team": "visitante",
                                 "total": total_label})[
                    [c if c != "total" else total_label for c in cols_show]])
        vs_col = cols_show[-1]
        st.dataframe(view.style.format({"modelo le dio": "{:.1%}", "base le dio": "{:.1%}",
                                        "mercado le dio": "{:.1%}", vs_col: "{:+.1%}"},
                                       na_rep="—")
                     .map(lambda v: ("color: #3fb950" if v > 0 else "color: #f85149")
                          if isinstance(v, float) and v == v else "", subset=[vs_col]),
                     use_container_width=True, hide_index=True)


ou_section("goles",
           "El único mercado nuevo con cuota de cierre en la fuente, y por eso "
           "el único donde se puede saber si el modelo le gana **al mercado** y "
           "no solo a la frecuencia base. En la Premier perdía por 0.0038; con "
           "cinco ligas en vivo se va a saber si eso es real.")
ou_section("tiros_puerta",
           "Mismo motor, otra columna. `>8.5` es la probabilidad de que el "
           "partido tenga nueve o más tiros a puerta entre los dos equipos. "
           "Sin cuota en la fuente: se mide contra la frecuencia base. En cinco "
           "ligas es el segundo mercado de mayor ganancia sobre la base.")
ou_section("tarjetas",
           "Mismo motor, otra columna. `>3.5` es la probabilidad de que el "
           "partido tenga cuatro amarillas o más. La referencia es la "
           "frecuencia base de la liga —no hay cuota de tarjetas en la "
           "fuente—, así que aquí se sabe si el modelo aporta, no cuánto "
           "le falta para lo alcanzable. En cinco ligas es el mercado de "
           "mayor ganancia sobre la base.")

# --- Salud de la fuente de fixtures ------------------------------------------
health = pd.DataFrame(ledger.read_health())
if not health.empty:
    h = health.copy()
    # overdue existe desde el 2026-12-08; antes la columna no esta (regla 9:
    # el ledger puede ir por delante o por detras del codigo desplegado).
    # fallback, desde el 2026-12-08 (tarde): la liga se leyo de la API.
    for col in ("overdue", "fallback"):
        if col not in h:
            h[col] = ""
        h[col] = h[col].fillna("")
    h["checked_at"] = h["checked_at"].str[:16].str.replace("T", " ")
    h["file_age_hours"] = pd.to_numeric(h["file_age_hours"], errors="coerce")
    last = h["checked_at"].max()
    latest = h[h["checked_at"] == last]
    problems = h[(h["error"] != "") | (h["unknown_teams"] != "")
                 | ~h["overdue"].isin(["", "0"])]

    # Una corrida con problema en el historial es contexto; uno en la ULTIMA
    # corrida es algo que hay que arreglar, y sube arriba de las secciones.
    # Una liga rota que el respaldo cubre no cuesta predicciones: no sube a
    # la cabecera (regla 14), se dice en la etiqueta. Un nombre sin alias si
    # sube aunque haya respaldo: ese partido no se predice con ninguna fuente.
    covered = latest[(latest["fallback"] != "")
                     & ~latest["fallback"].str.startswith("fallo")]
    now_bad = problems[(problems["checked_at"] == last)
                       & (~problems["league"].isin(covered["league"])
                          | (problems["unknown_teams"] != ""))]
    covered_txt = ", ".join(LEAGUES.get(c, c) for c in covered["league"])
    if not now_bad.empty:
        ALERTS.warning("**Fuente de fixtures:** la última corrida tiene "
                       f"{len(now_bad)} {'liga' if len(now_bad) == 1 else 'ligas'} con error, nombre sin alias o "
                       "partidos sin marcador. Detalle en «Salud de la fuente "
                       "de fixtures».")
    with section("salud_fixtures",
                 f"última corrida {last} UTC · "
                 + ("sin problemas" if now_bad.empty else f"{len(now_bad)} {'liga' if len(now_bad) == 1 else 'ligas'} con problema")
                 + (f" · {covered_txt} por respaldo" if covered_txt else "")):
        st.caption("Una fila por corrida y liga, desde el ledger. `sin hora` son "
                   "partidos en la ventana cuya hora la liga aún no confirmó; "
                   "`archivo hace` es cuánto llevaba el archivo sin regenerarse. "
                   "Un error o un nombre sin alias aquí es un partido que no se "
                   "predijo. `jugados sin marcador` cuenta partidos de las dos "
                   "últimas semanas jugados hace más de 48 h que el archivo aún "
                   "no cierra: si no es cero, la fuente está congelada y un "
                   "cambio de fecha no va a llegar. `respaldo` dice por qué esa "
                   "liga se leyó de football-data.org en vez de la fuente "
                   "principal: sus partidos se predicen igual, pero la fuente "
                   "principal sigue rota.")
        c1, c2, c3 = st.columns(3)
        c1.metric("Corridas registradas", h["checked_at"].nunique())
        c2.metric("Última", last + " UTC")
        c3.metric("Corridas con problema", problems["checked_at"].nunique(),
                  delta=None if problems.empty else "revisar", delta_color="inverse")
        view = (latest.rename(columns={"league": "liga", "upcoming": "en ventana",
                                       "unconfirmed": "sin hora",
                                       "file_last_date": "archivo hasta",
                                       "file_age_hours": "archivo hace (h)",
                                       "unknown_teams": "sin alias",
                                       "overdue": "jugados sin marcador",
                                       "fallback": "respaldo"})
                [["liga", "en ventana", "sin hora", "archivo hasta",
                  "archivo hace (h)", "jugados sin marcador", "respaldo",
                  "error", "sin alias"]])
        view["liga"] = view["liga"].map(lambda c: LEAGUES.get(c, c))
        st.dataframe(view, use_container_width=True, hide_index=True)
        if not problems.empty:
            # Historial: contexto, no alarma. Lo de la ultima corrida ya
            # subio a la cabecera.
            st.caption(f"{len(problems)} filas con error, nombre sin alias o "
                       "partidos sin marcador en el historial. Última: "
                       + problems["checked_at"].max())

# --- Salud de la fuente de resultados ----------------------------------------
rhealth = pd.DataFrame(ledger.read_results_health())
if not rhealth.empty:
    r = rhealth.copy()
    r["checked_at"] = r["checked_at"].str[:16].str.replace("T", " ")
    r["file_age_hours"] = pd.to_numeric(r["file_age_hours"], errors="coerce")
    r["awaiting"] = pd.to_numeric(r["awaiting"], errors="coerce").fillna(0).astype(int)
    last = r["checked_at"].max()
    latest = r[r["checked_at"] == last]
    problems = r[r["error"] != ""]
    now_bad = problems[problems["checked_at"] == last]
    if not now_bad.empty:
        ALERTS.warning("**Fuente de resultados:** la última corrida falló al "
                       f"bajar {len(now_bad)} {'liga' if len(now_bad) == 1 else 'ligas'}. Detalle en «Salud de la "
                       "fuente de resultados».")
    with section("salud_resultados",
                 f"fuente hasta {latest['file_last_date'].max() or '—'} · "
                 f"{int(latest['awaiting'].sum())} esperando resultado"
                 + ("" if now_bad.empty else f" · {len(now_bad)} {'liga' if len(now_bad) == 1 else 'ligas'} con error")):
        st.caption("Una fila por corrida del marcador y liga, desde el ledger. "
                   "`fuente hasta` es la fecha del último partido con resultado "
                   "que traía el archivo; `archivo hace` cuánto llevaba sin "
                   "regenerarse; `esperando` cuántos partidos predichos ya se "
                   "jugaron y la fuente aún no publica. Si `esperando` es mayor que "
                   "cero y `archivo hace` crece, el atraso es de la fuente, "
                   "no del sistema.")
        c1, c2, c3 = st.columns(3)
        c1.metric("Última revisión", last + " UTC")
        c2.metric("Fuente hasta", latest["file_last_date"].max() or "—")
        c3.metric("Esperando resultado", int(latest["awaiting"].sum()),
                  delta=None if problems.empty else "revisar", delta_color="inverse")
        view = (latest.rename(columns={"league": "liga", "played": "jugados en la fuente",
                                       "file_last_date": "fuente hasta",
                                       "file_age_hours": "archivo hace (h)",
                                       "awaiting": "esperando"})
                [["liga", "jugados en la fuente", "fuente hasta",
                  "archivo hace (h)", "esperando", "error"]])
        view["liga"] = view["liga"].map(lambda c: LEAGUES.get(c, c))
        st.dataframe(view, use_container_width=True, hide_index=True)
        # Un archivo que lleva cientos de horas sin regenerarse asusta, y durante
        # un paron es lo esperable: no hubo partidos que publicar. Se dice cuando
        # la fuente llega justo hasta el ultimo partido antes de un paron.
        if not calendar.empty:
            src_last = latest["file_last_date"].max()
            gen = calendar[(calendar["league"] == "ALL")
                           & (calendar["last_match"] == src_last)]
            if not gen.empty:
                nxt_match = gen.iloc[0]["next_match"]
                txt = (f"La fuente llega hasta el {src_last}, el último día antes "
                       f"del parón general que termina el {nxt_match}: las horas de "
                       "`archivo hace` incluyen el parón, en el que no había nada "
                       "que publicar.")
                if today_iso >= nxt_match:
                    txt += (f" Lo jugado desde el {nxt_match} sí está pendiente: "
                            "eso es el atraso normal de la fuente, que publica "
                            "días después.")
                st.caption(txt)
        if not problems.empty:
            st.caption(f"{len(problems)} filas con error al bajar la fuente en el "
                       "historial. Última: " + problems["checked_at"].max())

mk_path = ledger.LEDGER_DIR / "markets.csv"
if mk_path.exists():
    with section("otros", "medición del backtest, no del vivo"):
        st.caption("El mismo motor apuntado a otra columna. `w` es cuánto se le "
                   "cree al modelo frente a la frecuencia base: bajo significa que "
                   "la señal es débil en ese mercado. Corners, tarjetas y tiros no "
                   "tienen cuota en la fuente, así que se miden solo contra la "
                   "base — se sabe si aportan, no cuánto les falta.")
        mk = pd.DataFrame(ledger._read(mk_path))
        if not mk.empty:
            mk = mk.astype({"linea": float, "n": int, "w": float,
                            "log_loss_base": float, "log_loss_encogido": float,
                            "gana_a_base": float, "p_value": float})
            mk["veredicto"] = ["gana a la base" if (c == "si" and g > 0) else "no concluyente"
                               for c, g in zip(mk["concluyente"], mk["gana_a_base"])]
            st.dataframe(mk[["etiqueta", "linea", "w", "log_loss_base",
                             "log_loss_encogido", "gana_a_base", "p_value",
                             "veredicto"]]
                         .rename(columns={"etiqueta": "mercado",
                                          "log_loss_base": "base",
                                          "log_loss_encogido": "modelo",
                                          "gana_a_base": "gana", "p_value": "p"}),
                         use_container_width=True, hide_index=True)

        # La misma medicion sobre las cinco ligas. La tabla de arriba es de una
        # sola y se deja como se publico; esta es la que manda, y dice otra cosa.
        mm_path = ledger.LEDGER_DIR / "markets_multi.csv"
        if mm_path.exists():
            mm = pd.DataFrame(ledger._read(mm_path))
            if not mm.empty:
                mm = mm.astype({"linea": float, "n": int, "w": float,
                                "log_loss_base": float, "log_loss_encogido": float,
                                "gana_a_base": float, "p_value": float})
                mm["veredicto"] = ["gana a la base" if (c == "si" and g > 0) else "no concluyente"
                                   for c, g in zip(mm["concluyente"], mm["gana_a_base"])]
                st.markdown("#### Sobre las cinco ligas")
                st.caption("~3.500 partidos en vez de 760. Con una liga solo "
                           "tarjetas era concluyente; con cinco lo son los cuatro mercados. `w por liga` muestra "
                           "cuánto se le cree al modelo en cada una: la Premier es "
                           "la que más, y de ahí venía el `w` original.")
                st.dataframe(mm[["etiqueta", "linea", "w", "w_por_liga", "n",
                                 "log_loss_base", "log_loss_encogido",
                                 "gana_a_base", "p_value", "veredicto"]]
                             .rename(columns={"etiqueta": "mercado",
                                              "w_por_liga": "w por liga",
                                              "log_loss_base": "base",
                                              "log_loss_encogido": "modelo",
                                              "gana_a_base": "gana", "p_value": "p"}),
                             use_container_width=True, hide_index=True)

# --- Referencia del backtest ------------------------------------------------
if not test.empty:
    with section("backtest", f"{len(test)} modelos en las temporadas de prueba"):
        st.caption("Temporadas de prueba de la F2. Es el contexto sin el cual un "
                   "log-loss suelto no dice nada.")
        view = test[["model_version", "log_loss", "brier", "accuracy", "n_matches"]]
        view = view.astype({"log_loss": float, "brier": float,
                            "accuracy": float}).sort_values("log_loss")
        st.dataframe(view.rename(columns={"model_version": "modelo",
                                          "n_matches": "partidos"}),
                     use_container_width=True, hide_index=True)

theme.watermark()
