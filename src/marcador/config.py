"""Configuración del proyecto. Un solo lugar donde cambiar el alcance."""
import os
from pathlib import Path

# Raíz del proyecto: dos niveles arriba de este archivo.
# Se calcula en vez de escribirse para que no haya una ruta absoluta en el repo.
ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
DB_PATH = DATA_DIR / "marcador.sqlite"

# --- Alcance -----------------------------------------------------------------
# Una sola liga. Ampliar después es fácil; empezar ancho es como uno se atora.
# Códigos de football-data.co.uk.
#
# POR QUE CINCO Y NO UNA. El proyecto arrancó con la Premier sola, y fue la
# decisión correcta para empezar: ampliar después es fácil, empezar ancho es
# como uno se atora. Dejó de serlo cuando el gate de la F4 rechazó una mejora
# real (-0.0026 de log-loss) por falta de potencia: con 790 partidos solo puede
# declarar concluyentes diferencias de 0.0060 o mayores, y validar aquella
# habría exigido once temporadas de una liga.
#
# Cinco ligas dan ~1750 partidos por temporada en vez de 380. El bloque del
# gate pasa de 790 a ~5000, que es justo el umbral que hacía falta.
LEAGUES = {
    "E0": "Premier League",
    "SP1": "LaLiga",
    "D1": "Bundesliga",
    "I1": "Serie A",
    "F1": "Ligue 1",
}

# Liga por defecto para lo que todavía mira una sola (el árbitro, por ejemplo,
# solo existe en E0).
LEAGUE = "E0"

# Temporadas en el formato de la fuente: "2425" = temporada 2024/25.
SEASONS = ["1516", "1617", "1718", "1819", "1920", "2021",
           "2122", "2223", "2324", "2425", "2526", "2627"]

# La temporada en curso. Es la unica que se re-baja en cada corrida del loop:
# las cerradas ya no cambian.
CURRENT_SEASON = SEASONS[-1]

# --- Fuente rapida de RESULTADOS: football-data.org (API v4) -----------------
# Desde el 2026-09-14. El marcador oficial de football-data.co.uk tardo una
# semana en publicarse la primera jornada en vivo; esta API lo da en horas.
# Solo trae el marcador: la cuota de cierre, las tarjetas y los tiros siguen
# llegando por football-data.co.uk y COMPLETAN la fila cuando aparezcan.
# El token es personal y nunca va al repo: variable de entorno o `.env`
# (en .gitignore). En Actions llega como secret.
RESULTS_API_BASE = "https://api.football-data.org/v4"
RESULTS_API_CODES = {"E0": "PL", "SP1": "PD", "D1": "BL1", "I1": "SA", "F1": "FL1"}
RESULTS_API_TOKEN_VAR = "FOOTBALL_DATA_TOKEN"


def results_api_token() -> str | None:
    """El token, del entorno o de `.env` en la raiz. None si no hay."""
    tok = os.environ.get(RESULTS_API_TOKEN_VAR)
    if tok:
        return tok.strip()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() == RESULTS_API_TOKEN_VAR and v.strip():
                return v.strip().strip("'\"")
    return None


# --- Fuente ------------------------------------------------------------------
# OJO: el subdominio www.football-data.co.uk responde 503 a peticiones
# programáticas. El dominio pelado sí responde. Verificado al construir F1.
BASE_URL = "https://football-data.co.uk/mmz4281"

# --- Proximos partidos ---------------------------------------------------------
# Desde el 2026-09-10 vienen de fixturedownload.com, un archivo por liga con la
# temporada COMPLETA. Football-data.co.uk sigue siendo la fuente del historico,
# de los resultados y de las cuotas de cierre — eso no cambia, y es lo que
# obliga a traducir los nombres de equipo (ver aliases.py).
#
# POR QUE SE CAMBIO. El archivo de fixtures de football-data.co.uk es una foto
# de ~3 dias que la fuente regenera cuando quiere. El 2026-09-10 llevaba 49 h
# congelada, cubria hasta el 10, y la jornada de las cinco ligas arrancaba el
# 11. Ninguna frecuencia de job arregla eso: el horizonte lo fija la fuente.
#
# LO QUE NO SE PUDO VERIFICAR. fixturedownload.com no publica terminos de uso
# (solo tiene /privacy) ni dice de donde saca los datos. Se usa como puente,
# detras de una capa de proveedor (fixtures.py) para que cambiar a una API con
# terminos explicitos sea reemplazar una funcion.
FIXTURES_BASE_URL = "https://fixturedownload.com/download"

# Codigo de liga nuestro -> nombre del archivo en la fuente de fixtures.
FIXTURE_SOURCES = {
    "E0": "epl",
    "SP1": "la-liga",
    "D1": "bundesliga",
    "I1": "serie-a",
    "F1": "ligue-1",
}

# Cuantos dias hacia adelante se PREDICE, y sobre cuantos se reporta salud.
#
# Con la fuente anterior no hacia falta: mostraba tres dias y ese era el tope.
# Con la temporada completa a la vista, sin tope se predeciria un partido de
# mayo con el modelo de septiembre — y como una prediccion escrita no se
# reemplaza (regla 3), esa seria la que contaria. Cada partido se predice lo
# mas cerca posible del kickoff, no lo mas pronto posible. Tres dias, con el
# job cada cuatro horas, da unas 18 oportunidades de emitir antes del partido
# y mantiene la frescura comparable a la del backtest (reajuste semanal).
#
# Y sobre la hora: la fuente pone 00:00 cuando la liga aun no la confirmo.
# Medido el 2026-09-10: 309 de 380 partidos de LaLiga la tenian sin confirmar,
# pero los de los dias siguientes la tenian toda. La senal de salud ya no es
# "cuando se escribio el archivo", es "los partidos que vienen, ¿tienen hora?".
FIXTURES_LOOKAHEAD_DAYS = 3

# Cuantas horas despues del kickoff un partido sin marcador en el archivo de
# fixtures deja de ser "aun no lo actualizan" y pasa a ser "el archivo esta
# congelado". La edad del archivo no sirve de alarma: la Premier paso semanas
# normales con 200+ h sin regenerarse. Lo que si delata el congelamiento es
# que lo jugado no aparece: del 2026-10-17 al 2026-12-08 el archivo de la
# Premier no se movio, las fechas cambiadas no llegaron y cinco predicciones
# quedaron firmadas con el dia equivocado (ledger/postponed.csv).
FIXTURES_OVERDUE_HOURS = 48

# Cuantos dias entre dos fechas con partido de una liga cuentan como paron
# (fecha FIFA, copa, fin de ano) y no como una semana normal. Entre jornadas
# consecutivas hay a lo sumo ~5 dias; 8 no se da sin un paron de por medio.
# Medido el 2026-10-11 sobre el calendario 26/27 de las cinco ligas: todos
# los huecos de 8+ dias son parones o fines de semana de copa.
BREAK_MIN_DAYS = 8

# --- Fuente ANTERIOR de fixtures (football-data.co.uk) ------------------------
# Ya no se usa en produccion. Se conserva la URL y las funciones de ingest.py
# que la leen para poder volver a medirla si hiciera falta.
#
# Partidos por jugar, todas las ligas en un solo archivo. Es el UNICO archivo
# de proximos partidos que publica la fuente: no hay version con mas horizonte.
#
# Es una FOTO, no una ventana que rueda con el dia. La fuente regenera el
# archivo cada cierto tiempo y cubre los dias siguientes al momento de
# escribirlo.
#
# Medido el 2026-09-10 a las 03:12 UTC: last-modified del martes 08/09 a las
# 18:07 UTC —33 horas antes— cubriendo del 08 al 10 de septiembre. Que una liga
# no aparezca significa que su jornada cae fuera de esa foto, no que no se
# juegue.
#
# Por eso el job de predecir corre dos veces al dia, para recoger la foto nueva
# poco despues de que se escriba. Y por eso 05_score.py comprueba despues de
# cada jornada si algun partido se jugo sin prediccion.
FIXTURES_URL = "https://football-data.co.uk/fixtures.csv"

# Cuantas horas puede llevar el archivo sin regenerarse antes de considerarlo
# rancio.
#
# POR QUE HACE FALTA UN UMBRAL. Hasta el 2026-09-10, una corrida sin partidos
# imprimia "No hay partidos por jugar sin prediccion" y terminaba en verde, y
# ese mensaje era IDENTICO en los dos casos que hay que distinguir:
#
#   · no juega nadie en los proximos dias         -> correcto, nada que hacer
#   · la fuente lleva dias sin regenerar el archivo -> se estan perdiendo jornadas
#
# Medido ese dia: el archivo llevaba 34 horas con el mismo last-modified y
# cubria hasta el 10 de septiembre, con la jornada de las cinco ligas
# arrancando el 11. Tres corridas en verde, ninguna capaz de decirlo.
#
# 24 h porque la foto observada cubre unos tres dias: mientras se regenere a
# diario, ninguna jornada se cae. Pasado ese punto el margen empieza a comerse
# la ventana y hay que enterarse.
FIXTURES_STALE_HOURS = 24

# Muchos servidores rechazan un user-agent de librería. Este es el mínimo que
# la fuente acepta.
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


def league_label(code: str) -> str:
    return LEAGUES.get(code, code)


def season_url(season: str, league: str = LEAGUE) -> str:
    return f"{BASE_URL}/{season}/{league}.csv"


# --- Ledger ------------------------------------------------------------------
# Las predicciones NO pueden vivir solo en data/, que esta en .gitignore: el
# runner de GitHub Actions se destruye al terminar y se perderian. Se guardan
# en texto, versionadas, y eso ademas convierte al historial de git en la
# prueba de que la prediccion existia antes del partido — mas fuerte que una
# columna created_at que el propio sistema escribe.
#
# Solo van predicciones, resultados minimos y metricas: datos derivados. El
# volcado crudo de la fuente sigue fuera del repo (regla 2 de CLAUDE.md).
# El override por variable de entorno existe para poder correr el dashboard o
# los scripts contra otro ledger (una prueba, una copia) sin tocar el real.
LEDGER_DIR = Path(os.environ.get("MARCADOR_LEDGER_DIR", ROOT / "ledger"))
LEDGER_PREDICTIONS = LEDGER_DIR / "predictions.csv"
LEDGER_RESULTS = LEDGER_DIR / "results.csv"
LEDGER_METRICS = LEDGER_DIR / "metrics.csv"
LEDGER_MISSED = LEDGER_DIR / "missed.csv"
# La hora de cada partido va APARTE de las predicciones. Una prediccion es
# inmutable; la hora de un partido no (se aplazan, se mueven de dia). Mezclar
# las dos en un archivo obligaria a reescribir filas de prediccion para
# corregir un dato que no es de la prediccion.
LEDGER_FIXTURES = LEDGER_DIR / "fixtures.csv"
# Una fila por corrida y por liga con lo que la fuente de fixtures traia en ese
# momento. Hasta el 2026-09-11 esto solo quedaba en el log de Actions, que
# expira: no habia forma de responder "cuantas veces estuvo mal la fuente" con
# datos. Es lo que permite juzgar la fuente nueva contra la vieja, y detectar
# una degradacion antes de que se pierda una jornada.
LEDGER_HEALTH = LEDGER_DIR / "source_health.csv"
# Lo mismo para la fuente de RESULTADOS (football-data.co.uk), una fila por
# corrida de 05_score y liga: cuando regenero la fuente su archivo y hasta que
# fecha trae resultados. Sin esto, "0 partidos jugados" en el dashboard no
# distingue "no se jugo nada" de "se jugo y la fuente aun no lo publica".
LEDGER_RESULTS_HEALTH = LEDGER_DIR / "results_health.csv"
# Cuotas PRE-partido (probabilidad implicita sin margen, promedio de casas),
# una fila por partido cada vez que la opinion del mercado cambia. Viene de
# la fuente anterior de fixtures (football-data.co.uk/fixtures.csv), que para
# esto sigue sirviendo: mismo vocabulario que el historico. Ver market_pre.py.
LEDGER_MARKET_PRE = LEDGER_DIR / "market_pre.csv"
# Partidos predichos que se jugaron en OTRA fecha. El match_id lleva la fecha,
# asi que un aplazamiento deja la prediccion vieja sin resultado para siempre;
# este archivo dice a que id nuevo se movio, sin tocar predictions.csv.
LEDGER_POSTPONED = LEDGER_DIR / "postponed.csv"
# Los parones de la temporada, derivados del calendario completo de la fuente
# de fixtures: una fila por hueco de BREAK_MIN_DAYS o mas, por liga y para las
# cinco juntas. Existe por el 2026-10-11: una triple fecha FIFA dejo 19 dias
# sin un solo partido, y eso se leyo como un fallo cuando el calendario lo
# traia desde agosto. Se reescribe entero en cada corrida (el calendario se
# mueve); no publica partidos, solo las fechas de cada hueco (regla 2).
LEDGER_CALENDAR = LEDGER_DIR / "calendar.csv"

# --- Mercados en vivo ademas del 1X2 ----------------------------------------
# Tarjetas amarillas, goles over/under 2.5 y tiros a puerta. Tarjetas fue el
# primero, y la razon original era medida sobre una
# liga: en la F5 (08_markets.py, Premier) era el UNICO mercado que le ganaba a
# la frecuencia base de forma concluyente. Al medir sobre las cinco ligas
# (12_markets_multi.py, 2026-09-10) los cuatro mercados resultaron ganarle,
# con ~3500 partidos donde antes habia 760 — el corolario de la regla 6, otra
# vez. Tarjetas sigue siendo el de mayor ganancia (+0.028 en 3.5); tiros a
# puerta (+0.021 en 9.5) es el siguiente candidato a emitirse en vivo.
#
# `w` es cuanto se le cree al modelo frente a la base: p = w*modelo +
# (1-w)*base. Se eligio con las perdidas de las CINCO ligas juntas en el
# bloque de afinado (12_markets_multi.py, 2026-09-10).
#
# HISTORIA DEL w, porque cambio el mismo dia que salio a produccion. La F5 lo
# habia elegido sobre la Premier: 0.9 / 0.8 / 0.8. Al re-afinar por liga, la
# Premier volvio a elegir exactamente eso — y las otras cuatro eligieron entre
# 0.3 y 0.7. El w heredado no era 'el del mercado', era el de la unica liga
# que se habia mirado, y sobreconfiaba en el modelo en las demas. Las
# primeras 43 predicciones de tarjetas salieron con el viejo (`w-f5`) y son
# inmutables; desde el cambio se emite con `w-5l`, y 05_score evalua a los
# dos. Los w por liga estan en ledger/markets_multi.csv.
#
# Este mercado NO tiene gate: no hay retador de tarjetas ni promocion. Por eso
# vive aqui y no en champion.json, que es lo que el gate escribe. Y NO tiene
# techo de mercado: la fuente no publica cuota de tarjetas, asi que en vivo se
# mide solo contra la base, que se emite como un modelo mas (`base-freq-v1`)
# para que el marcador la evalue igual que a cualquiera.
LIVE_MARKETS = {
    "tarjetas": {
        "lines": (2.5, 3.5, 4.5),
        "w": {2.5: 0.7, 3.5: 0.6, 4.5: 0.6},
        # La base del blend es la temporada en curso con 50 partidos de
        # prior (todo lo anterior), no el historial entero: 17_ou_base.py,
        # -0.0084 [-0.0126, -0.0043] por partido en 2425-2627. Cambia el
        # nombre (w-5l -> w-5l-t50) porque cambia el modelo (regla 3).
        "season_prior_k": 50,
        "version_suffix": "w-5l-t50",
    },
    # Goles over/under, SOLO la linea 2.5, y por una razon distinta a la de
    # tarjetas: es el unico mercado nuevo con cuota de cierre en la fuente.
    # Contra la frecuencia base cualquier modelo decente gana; contra el mercado
    # es la prueba de verdad, y en la Premier el modelo perdia por 0.0038. Con
    # cinco ligas el marcador en vivo puede decir si eso es real. Las lineas
    # 1.5 y 3.5 no tienen cuota y solo se mediran contra la base, que es lo que
    # tarjetas ya hace; se dejan fuera para que el mercado tenga un proposito.
    # w=0.7 es el de 12_markets_multi.py sobre cinco ligas. El sufijo lleva el
    # nombre del mercado porque el motor de goles usa rho y el slug quedaria
    # peligrosamente parecido al del campeon del 1X2.
    "goles": {
        "lines": (2.5,),
        "w": {2.5: 0.7},
        # Sin season_prior_k a proposito: en goles la base de temporada no
        # cambia nada (+0.0000 [-0.0006, +0.0006], 17_ou_base.py). El sesgo
        # de nivel de la 2627 viene del modelo crudo, no de la base.
        "version_suffix": "goles-w-5l",
    },
    # Tiros a puerta: el segundo mercado de mayor ganancia sobre la base en
    # cinco ligas (+0.021 en 9.5). Sin cuota en la fuente, asi que se mide
    # solo contra la base, como tarjetas. w de 12_markets_multi.py.
    "tiros_puerta": {
        "lines": (7.5, 8.5, 9.5),
        "w": {7.5: 0.6, 8.5: 0.7, 9.5: 0.7},
        # Misma base de temporada que tarjetas: -0.0038 [-0.0065, -0.0010].
        "season_prior_k": 50,
        "version_suffix": "sot-w-5l-t50",
    },
}
BASE_MODEL_VERSION = "base-freq-v1"

# Modelo que emite las predicciones en vivo. Se cambia solo cuando la F4
# promueva uno nuevo, y ese cambio queda en el historial de git.
PRODUCTION_MODEL = "dixon-coles-xi0020-reg002-v1"
PRODUCTION_XI = 0.002
PRODUCTION_REG = 0.002
PRODUCTION_USE_RHO = True


def season_label(season: str) -> str:
    """'2425' -> '2024/25'. Solo para mostrar, nunca para guardar."""
    return f"20{season[:2]}/{season[2:]}"
