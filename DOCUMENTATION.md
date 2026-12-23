# BetCol — Documentación Técnica Completa

**Bot de análisis de apuestas deportivas con modelo estadístico Dixon-Coles**
Desplegado en Railway · Interfaz Telegram · Datos: football-data.co.uk + The Odds API

---

## Tabla de Contenidos

1. [Visión General](#1-visión-general)
2. [Arquitectura del Sistema](#2-arquitectura-del-sistema)
3. [Configuración (`config.py`)](#3-configuración-configpy)
4. [Base de Datos](#4-base-de-datos)
5. [Modelo Predictivo](#5-modelo-predictivo)
6. [Value Betting y Kelly Criterion](#6-value-betting-y-kelly-criterion)
7. [Fuentes de Datos](#7-fuentes-de-datos)
8. [Scheduler de Jobs](#8-scheduler-de-jobs)
9. [Bot de Telegram](#9-bot-de-telegram)
10. [Flujo Completo de una Apuesta](#10-flujo-completo-de-una-apuesta)
11. [Bugs Identificados y Corregidos](#11-bugs-identificados-y-corregidos)
12. [Variables de Entorno](#12-variables-de-entorno)

---

## 1. Visión General

BetCol es un bot de Telegram que analiza partidos de fútbol y detecta **value bets**: apuestas donde la probabilidad real de un resultado (calculada por el modelo) es mayor que la probabilidad implícita en la cuota del bookmaker.

**Flujo de alto nivel:**

```
football-data.co.uk → Datos históricos → Modelo Dixon-Coles
The Odds API        → Cuotas en vivo  → Value Finder
                                              ↓
                                   Kelly Criterion (tamaño apuesta)
                                              ↓
                                   Alertas Telegram al usuario
```

**Stack técnico:**
- Python 3.x con `python-telegram-bot` v20+
- SQLAlchemy ORM (SQLite en dev, PostgreSQL en Railway)
- APScheduler (cron jobs)
- scipy/numpy para el modelo estadístico
- Railway para hosting continuo

---

## 2. Arquitectura del Sistema

```
betting-bot/
├── main.py                 # Entry point: polling Telegram + scheduler + bootstrap
├── config.py               # Variables de entorno y ligas configuradas
├── state.py                # bootstrap_ready (threading.Event)
│
├── bot/
│   ├── handlers.py         # Comandos Telegram (ConversationHandler)
│   └── alerts.py           # Envío proactivo de alertas
│
├── data/
│   ├── football_data.py    # Descarga CSV de football-data.co.uk
│   ├── odds_api.py         # Fetch de cuotas desde The Odds API
│   └── results_updater.py  # Actualiza resultados de partidos
│
├── database/
│   ├── db.py               # Conexión SQLAlchemy, context manager get_db()
│   ├── models.py           # Tablas ORM (7 modelos)
│   └── queries.py          # Consultas reutilizables
│
├── models/
│   ├── poisson_model.py    # Dixon-Coles (núcleo predictivo)
│   ├── model_cache.py      # Caché en memoria del modelo entrenado
│   ├── value_finder.py     # Detecta value bets comparando modelo vs cuotas
│   └── kelly.py            # Cálculo de tamaño óptimo de apuesta
│
├── scheduler/
│   └── jobs.py             # 7 cron jobs (fetch, predicciones, alertas, etc.)
│
└── utils/
    └── logger.py           # Logger centralizado
```

### Inicio del sistema (`main.py`)

Al arrancar, `main()` hace tres cosas en paralelo:

1. **Inicializa la DB** (`init_db()`) — crea tablas si no existen
2. **Inicia el scheduler** con APScheduler en background
3. **Lanza el thread de bootstrap** (`_bootstrap_data`) y luego empieza el polling de Telegram

El thread de bootstrap:
- Descarga datos históricos si hay menos de 100 partidos en DB
- Aplica un "smart skip": si se descargaron cuotas en las últimas 20 horas, omite el fetch
- Corre predicciones iniciales
- Si el bot arrancó en horario de alertas (8 AM–11 PM COL), envía las alertas del día
- Al terminar, hace `bootstrap_ready.set()` para desbloquear comandos de usuario

**Guardia `bootstrap_ready`:** Todos los comandos Telegram que requieren datos del modelo verifican este evento antes de responder, evitando errores por datos no cargados.

---

## 3. Configuración (`config.py`)

Todas las variables se leen de variables de entorno (Railway las inyecta automáticamente):

| Variable | Descripción | Default |
|---|---|---|
| `TELEGRAM_TOKEN` | Token del bot | (obligatorio) |
| `TELEGRAM_CHAT_ID` | Chat ID para alertas proactivas | (obligatorio para alertas) |
| `ODDS_API_KEY` | Clave de The Odds API | — |
| `ODDS_API_KEY_1/2/3` | Claves rotativas (3 cuentas) | — |
| `DATABASE_URL` | URL PostgreSQL de Railway | SQLite local |
| `MIN_EDGE` | Edge mínimo para value bets | 0.05 (5%) |
| `KELLY_FRACTION` | Fracción de Kelly (quarter Kelly) | 0.25 |
| `MAX_STAKE_PCT` | Límite máximo de apuesta como % del bankroll | 0.05 (5%) |
| `DEFAULT_BANKROLL` | Bankroll base para cálculos | 500,000 |
| `TIMEZONE` | Zona horaria | America/Bogota |

**Ligas configuradas (11):**

| Liga | Datos históricos | Cuotas en vivo |
|---|---|---|
| Premier League | ✅ E0 | ✅ soccer_epl |
| La Liga | ✅ SP1 | ✅ soccer_spain_la_liga |
| Serie A | ✅ I1 | ✅ soccer_italy_serie_a |
| Bundesliga | ✅ D1 | ✅ soccer_germany_bundesliga |
| Ligue 1 | ✅ F1 | ✅ soccer_france_ligue_one |
| Eredivisie | ✅ N1 | ✅ soccer_netherlands_eredivisie |
| Primeira Liga | ✅ P1 | ✅ soccer_portugal_primeira_liga |
| Süper Lig | ✅ T1 | ✅ soccer_turkey_super_league |
| Belgian First Division | ✅ B1 | ✅ soccer_belgium_first_div |
| Champions League | ❌ sin históricos | ✅ soccer_uefa_champs_league |
| Europa League | ❌ sin históricos | ✅ soccer_uefa_europa_league |

> **Nota:** Champions League y Europa League no tienen datos históricos propios. Los equipos participantes se incluyen a través de sus ligas domésticas; equipos desconocidos usan los valores por defecto del modelo (ataque=0, defensa=0).

---

## 4. Base de Datos

### Modelos ORM (`database/models.py`)

**Team**
```
id, name (unique), league, created_at
```

**Match**
```
id, league, home_team, away_team, match_date (UTC),
status (scheduled|finished|cancelled),
home_goals, away_goals, created_at
```

**Odds**
```
id, match_id (FK), bookmaker, market, odds_value,
implied_probability, captured_at, created_at
```
- `market` puede ser: `over_2.5`, `under_2.5`, `btts_yes`, `btts_no`, `1x2_home`, `1x2_draw`, `1x2_away`
- Cada fetch crea nuevas filas con el timestamp `captured_at`

**Prediction**
```
id, match_id (FK), market, model_probability, best_odds,
bookmaker, edge, is_value_bet, suggested_stake, created_at
```

**Alert**
```
id, match_id (FK), market, alert_type, message, sent_at, created_at
```

**AppConfig**
```
id, key (unique), value, updated_at
```
- Usado para persistir `last_odds_fetch_ts` entre redeploys

**UserBet**
```
id, match_id (FK), market, odds, stake, result (pending|won|lost|void),
profit_loss, created_at
```

### Context Manager (`database/db.py`)

```python
with get_db() as db:
    # db es una Session de SQLAlchemy
    # commit automático al salir
    # rollback automático en excepción
```

- SQLite: timeout 30 segundos
- PostgreSQL: `DATABASE_URL` de Railway (prefijo `postgres://` → `postgresql://` automáticamente)

---

## 5. Modelo Predictivo

### Dixon-Coles Poisson (`models/poisson_model.py`)

El núcleo del sistema es el modelo **Dixon-Coles** (1997), una extensión bivariada del modelo de Poisson independiente para predecir resultados de fútbol.

#### Formulación matemática

Para un partido con local `i` y visitante `j`:

```
λ_home = exp(α_i + β_j + γ)   # goles esperados del local
λ_away = exp(α_j + β_i)        # goles esperados del visitante

donde:
  α_i = capacidad ofensiva del equipo i
  β_i = capacidad defensiva del equipo i
  γ   = ventaja de jugar en casa (home_advantage)
```

La probabilidad de un resultado exacto (h, a) es:

```
P(H=h, A=a) = τ(h, a, λ_home, λ_away, ρ) × Poisson(h, λ_home) × Poisson(a, λ_away)
```

La corrección `τ` de Dixon-Coles ajusta los resultados bajos (0-0, 0-1, 1-0, 1-1):

```
τ(0,0) = 1 - λ_home × λ_away × ρ
τ(0,1) = 1 + λ_home × ρ
τ(1,0) = 1 + λ_away × ρ
τ(1,1) = 1 - ρ
τ(h,a) = 1  (para todos los demás)
```

#### Pesos temporales

Los partidos recientes pesan más. El peso de un partido jugado hace `d` días es:

```
w = exp(-ξ × d)    donde ξ = 0.00325
```

#### Optimización

- **Método:** L-BFGS-B (Broyden-Fletcher-Goldfarb-Shanno acotado)
- **Bounds:** ataque/defensa en [-3, 3], home_advantage en [-0.5, 2.0], rho en [-1.0, 1.0]
- **Identificabilidad:** el último equipo se fija en ataque=0, defensa=0 como referencia
- **Punto inicial (x0):** todos en 0.0 excepto home_advantage en 0.25

#### Predicción de un partido

Dado un partido Local vs Visitante:
1. Se obtienen los parámetros de ataque/defensa de cada equipo (0.0 si es desconocido)
2. Se calculan λ_home y λ_away
3. Se construye la **matriz de scores** (8×8 por defecto, hasta 7 goles por equipo)
4. Se aplica la corrección τ a cada celda (0,0), (0,1), (1,0), (1,1)
5. Se normaliza la matriz para que sume 1
6. Se suman las celdas correspondientes a cada mercado:
   - **Over 2.5:** `sum(cells where h+a > 2)`
   - **Under 2.5:** `1 - over_2.5`
   - **BTTS Sí:** `sum(cells where h≥1 AND a≥1)`
   - **1X2:** suma de triángulo superior / diagonal / triángulo inferior

#### Caché del modelo (`models/model_cache.py`)

El modelo se entrena con ~10,000 partidos históricos, lo que toma varios segundos. Para evitar re-entrenamiento en cada predicción:

- El modelo se guarda en memoria con un lock thread-safe
- Se invalida si:
  - Tiene más de **6 horas** de antigüedad
  - El número de partidos históricos cambió en más de 50
- `get_or_train_model(df)` retorna el modelo cacheado o lo re-entrena

---

## 6. Value Betting y Kelly Criterion

### Value Finder (`models/value_finder.py`)

Una apuesta tiene **value** cuando el modelo asigna una probabilidad mayor a la implícita en la cuota:

```
edge = (prob_modelo × cuota_decimal) - 1

Ejemplo:
  modelo dice Over 2.5 = 55%
  cuota bookmaker = 2.10
  edge = (0.55 × 2.10) - 1 = 0.155 = +15.5%  ✅ value bet
```

Umbral mínimo: `MIN_EDGE = 5%` (configurable). La función `find_value_bets()` recibe todos los partidos próximos con sus predicciones y cuotas, y retorna la lista ordenada por edge descendente.

**Mercados analizados:** over_2.5, under_2.5, btts_yes, btts_no, 1x2_home, 1x2_draw, 1x2_away

### Kelly Criterion (`models/kelly.py`)

El tamaño óptimo de apuesta según Kelly:

```
f* = (b × p - q) / b

donde:
  b = beneficio neto por unidad apostada = cuota - 1
  p = probabilidad estimada de ganar (modelo)
  q = 1 - p (probabilidad de perder)
```

BetCol usa **quarter Kelly** (fracción 0.25) para reducir la varianza:

```
stake_pct = 0.25 × f*

Límites:
  - Si stake_pct < 0: no apostar (edge negativo)
  - Si stake_pct > MAX_STAKE_PCT (5%): truncar a 5% del bankroll
```

---

## 7. Fuentes de Datos

### Datos Históricos (`data/football_data.py`)

Descarga CSVs de [football-data.co.uk](https://www.football-data.co.uk) para **5 temporadas** (2021/22 a 2025/26) × **9 ligas** = 45 archivos.

Columnas usadas: `HomeTeam`, `AwayTeam`, `FTHG` (Full Time Home Goals), `FTAG` (Full Time Away Goals), `Date`

Los partidos se guardan en la tabla `Match` con `status = "finished"`.

### Cuotas en Vivo (`data/odds_api.py`)

Usa [The Odds API](https://the-odds-api.com) para obtener cuotas actuales por partido y mercado.

**Rotación de claves:** Soporta 3 API keys (configuradas como `ODDS_API_KEY_1/2/3`). Cuando una key se agota, pasa a la siguiente automáticamente.

**Función crítica — `get_best_odds_by_market(db, match_id)`:**

Retorna las mejores cuotas disponibles por mercado para un partido dado. **Versión corregida** (ver sección 11): usa solo las cuotas del fetch más reciente (`captured_at` más alto), no el máximo histórico.

### Actualizador de Resultados (`data/results_updater.py`)

Actualiza los resultados de partidos que ya terminaron usando los datos de cuotas (que incluyen el marcador final) o buscando por fecha en la DB. Resuelve cada mercado:

- `over_2.5`: `total_goles > 2` (es decir, ≥ 3 goles)
- `under_2.5`: `total_goles <= 2`
- `btts_yes`: ambos equipos anotaron
- `1x2`: comparación de goles

---

## 8. Scheduler de Jobs

7 trabajos automáticos con APScheduler (zona horaria: America/Bogota):

| ID | Hora | Función |
|---|---|---|
| `fetch_odds_am` | 8:00 AM | Descarga cuotas de todas las ligas |
| `run_predictions_am` | 8:30 AM | Corre el modelo en partidos próximos |
| `send_alerts_am` | 9:00 AM | Envía alertas de value bets del día |
| `predictions_pm` | 2:30 PM | Recalcula predicciones + alertas |
| `update_results` | 11:00 PM | Actualiza resultados y P/L del día |
| `retrain_model` | Lunes 7:00 AM | Re-entrena el modelo con datos recientes |
| `weekly_report` | Lunes 7:30 AM | Envía resumen semanal de rendimiento |

Todos tienen `misfire_grace_time=3600` (1 hora): si un redeploy hace que el job se inicie tarde, igual se ejecuta dentro de esa ventana.

---

## 9. Bot de Telegram

### Comandos disponibles

| Comando | Descripción |
|---|---|
| `/start` | Bienvenida e instrucciones |
| `/analizar` | Análisis completo: value bets del día + P/L |
| `/hoy` | Lista de value bets de hoy |
| `/diagnostico` | Estado del sistema (modelo, DB, scheduler) |
| `/registrar` | Registrar una apuesta realizada |
| `/resultado` | Marcar resultado de una apuesta |
| `/bankroll` | Consultar/actualizar bankroll |
| `/apuestas` | Ver apuestas registradas |
| `/proximos` | Partidos próximos con cuotas |
| `/buscar <equipo>` | Buscar estadísticas de un equipo |
| `/api` | Estado de las API keys (cuotas restantes) |
| `/forzar` | Forzar fetch de cuotas + re-predicciones |
| `/cancel` | Cancelar conversación activa |

### ConversationHandler (`bot/handlers.py`)

Los comandos multi-paso (`/registrar`, `/resultado`, `/bankroll`) usan `ConversationHandler` de python-telegram-bot:

**`/registrar` — 4 pasos:**
1. Lista value bets de los próximos 3 días → usuario elige una
2. Confirma la cuota
3. Ingresa el stake
4. Confirma y guarda en `UserBet`

**`/resultado` — 2 pasos:**
1. Lista apuestas pendientes
2. Usuario marca won/lost/void, sistema calcula P/L

**`/bankroll` — 2 pasos:**
1. Muestra bankroll actual
2. Usuario confirma nuevo valor

**Configuración importante:**
- `allow_reentry=True`: permite reiniciar el flujo si se envía el comando de nuevo
- `conversation_timeout=300`: 5 minutos de inactividad cancelan la conversación automáticamente

---

## 10. Flujo Completo de una Apuesta

```
1. 8:00 AM — fetch_and_save_odds()
   └─ The Odds API → tabla Odds (match_id, market, odds_value, captured_at)

2. 8:30 AM — run_predictions()
   ├─ Lee 10,000 partidos históricos de DB
   ├─ Entrena/recupera modelo Dixon-Coles del caché
   ├─ Para cada partido próximo (3 días):
   │   ├─ model.predict_match() → probs para 7 mercados
   │   └─ get_best_odds_by_market() → mejor cuota del fetch más reciente
   ├─ value_finder.find_value_bets() → filtra edge ≥ 5%
   ├─ kelly.calculate_stake() → tamaño óptimo
   └─ Guarda Prediction con is_value_bet=True

3. 9:00 AM — send_daily_alerts_job()
   └─ Telegram: lista de value bets con cuota, edge y stake sugerido

4. Usuario en Telegram → /registrar
   └─ Guarda UserBet(match_id, market, odds, stake)

5. 11:00 PM — update_results_and_pnl()
   └─ Actualiza UserBet.result y UserBet.profit_loss

6. Lunes — weekly_report
   └─ Resumen de apuestas ganadas/perdidas y P/L total
```

---

## 11. Bugs Identificados y Corregidos

### Bug 1: `/registrar` silenciosamente ignorado

**Síntoma:** El usuario enviaba `/registrar` y el bot no respondía nada durante minutos.

**Causa:** `ConversationHandler` sin `allow_reentry=True`. Si una conversación anterior quedó en estado intermedio (por ejemplo, después de enviar `/registrar` y no completar el flujo), re-enviar `/registrar` era ignorado silenciosamente.

**Fix aplicado (`bot/handlers.py` líneas 1213-1245):**
```python
registrar_conv = ConversationHandler(
    entry_points=[CommandHandler("registrar", cmd_registrar)],
    states={...},
    fallbacks=[CommandHandler("cancel", cancel)],
    allow_reentry=True,       # ← NUEVO
    conversation_timeout=300, # ← NUEVO: 5 min timeout
)
```

**Workaround para el usuario:** Enviar `/cancel` para resetear el estado.

---

### Bug 2: Sesgo sistemático hacia Under 2.5

**Síntoma:** Todas las value bets detectadas eran Under 2.5, y todas se perdieron.

**Causa raíz #1 — Rho inicializado en -0.1 (`models/poisson_model.py` línea 139):**

El parámetro `rho` del modelo Dixon-Coles controla la correlación entre los goles del local y visitante. Con `rho = -0.1`:

- `τ(0,0) = 1 - λ_home × λ_away × (-0.1) = 1 + λ_home × λ_away × 0.1` → **infla la probabilidad del 0-0**
- `τ(1,1) = 1 - (-0.1) = 1.1` → **infla la probabilidad del 1-1**

Tanto 0-0 como 1-1 son resultados Under 2.5. El optimizador L-BFGS-B, al partir de `rho=-0.1`, tiende a quedarse en un mínimo local con rho negativo, ampliando artificialmente las probabilidades Under 2.5.

**Fix aplicado:**
```python
# Antes:
[-0.1],  # rho

# Después:
[0.0],   # rho  ← punto inicial neutro, deja que el optimizador encuentre el verdadero rho
```

**Causa raíz #2 — Cuotas históricas en lugar de actuales (`data/odds_api.py`):**

La función `get_best_odds_by_market` ordenaba por `odds_value.desc()` sin filtrar por fecha, retornando la cuota **más alta jamás vista** para ese partido y mercado. Si una cuota Under 2.5 cayó de 2.50 a 1.90 entre el martes y el viernes, el sistema seguía usando 2.50, creando un edge fantasma.

**Fix aplicado:**
```python
# Antes: tomaba el máximo histórico
.order_by(Odds.odds_value.desc()).first()

# Después: toma el mejor precio del fetch más reciente
latest_capture = db.query(func.max(Odds.captured_at)).filter(
    Odds.match_id == match_id
).scalar()

.filter(
    Odds.match_id == match_id,
    Odds.market == market,
    Odds.captured_at == latest_capture,  # ← solo cuotas del último fetch
).order_by(Odds.odds_value.desc()).first()
```

**Causa contribuyente — Equipos desconocidos (CL/EL):**

Para partidos de Champions League y Europa League con equipos no presentes en las 9 ligas históricas, el modelo asigna `ataque=0, defensa=0` a ambos equipos. Con `home_advantage=0.25`:

```
λ_home = exp(0 + 0 + 0.25) = 1.28
λ_away = exp(0 + 0 + 0.0)  = 1.00
```

La probabilidad Under 2.5 (Poisson con λ_total=2.28) es aproximadamente 60%, lo que naturalmente sesga las apuestas hacia Under 2.5 en competencias europeas.

---

## 12. Variables de Entorno

Configurar en Railway → Proyecto → Variables:

```bash
# Obligatorias
TELEGRAM_TOKEN=<token del BotFather>
TELEGRAM_CHAT_ID=<tu chat ID de Telegram>

# API de cuotas (al menos una)
ODDS_API_KEY_1=<key 1 de the-odds-api.com>
ODDS_API_KEY_2=<key 2>  # opcional, rotación automática
ODDS_API_KEY_3=<key 3>  # opcional

# Railway lo agrega automáticamente al crear una DB de PostgreSQL
DATABASE_URL=postgresql://...

# Opcionales (tienen valores por defecto)
MIN_EDGE=0.05            # edge mínimo (5%)
KELLY_FRACTION=0.25      # quarter Kelly
MAX_STAKE_PCT=0.05       # máximo 5% del bankroll por apuesta
DEFAULT_BANKROLL=500000  # bankroll base en COP
TIMEZONE=America/Bogota
```

---

*Última actualización: Diciembre 2026*
