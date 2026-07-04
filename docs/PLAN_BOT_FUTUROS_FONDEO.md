# Plan: Bot de Trading de Futuros para Cuentas de Fondeo

**Objetivo:** Diseñar y construir un bot intradía de futuros (1–2 trades/día) capaz de pasar evaluaciones de empresas de fondeo (prop firms) con gestión de riesgo estricta, operando sobre plataformas gratuitas o de costo mínimo, con tasa de acierto objetivo ≥ 60% y un ratio costo/beneficio excelente.

---

## 1. Contexto: qué exige una prueba de fondeo

Las evaluaciones de las prop firms de futuros (Topstep, Apex, MyFundedFutures, TradeDay, Earn2Trade, etc.) comparten una estructura similar. El bot debe estar diseñado **alrededor de estas reglas**, no solo alrededor de la estrategia:

| Regla típica | Ejemplo (cuenta 50K) | Implicación para el bot |
|---|---|---|
| Profit target | +$3,000 | No hace falta "ganar mucho por día", solo ser consistente |
| Trailing drawdown | $2,000 (sigue el equity máximo) | La métrica de riesgo #1: el bot debe rastrearlo en tiempo real |
| Pérdida diaria máxima | $1,000 (o no existe, según firma) | Kill switch diario obligatorio |
| Regla de consistencia | Ningún día > 30–50% del profit total | Limitar la ganancia diaria objetivo (ej. tope de +$400/día) |
| Mínimo de días operados | 2–7 días | El bot debe operar casi a diario, aunque sea 1 micro contrato |
| Horario | Cerrar antes del cierre de sesión (típ. 15:55 CT) | Flat forzado a hora fija |

**Punto crítico — automatización y cumplimiento:** cada firma tiene políticas distintas sobre bots. Topstep (vía TopstepX/ProjectX API) permite operar por API con supervisión; Apex prohíbe la automatización 100% desatendida; otras exigen que el trader supervise cada orden. El plan asume un modo **semi-automático supervisado**: el bot genera la señal, calcula tamaño/stop/target y ejecuta o pide confirmación, con el operador presente. **Antes de conectar el bot a una evaluación real, verificar los términos de la firma elegida** — violar esta regla anula la cuenta aunque se alcance el target.

### Instrumentos recomendados

- **MES (Micro E-mini S&P 500):** riesgo por tick $1.25, liquidez excelente, margen intradía ~$50. Es el instrumento ideal para calibrar riesgo fino.
- **MNQ (Micro Nasdaq):** más volátil, mejor para estrategias de momentum, riesgo por tick $0.50.
- Escalar a ES/NQ (mini) solo cuando el colchón de drawdown lo permita.

---

## 2. Estrategia de trading (1–2 trades/día, winrate ≥ 60%)

Para lograr acierto de 60–70% de forma realista, la estrategia debe ser **selectiva** (pocas señales de alta calidad) y con **ratio R:R moderado** (1:1 a 1.5:1). Es matemáticamente más fácil sostener 60–65% de acierto con targets cercanos que 45% con targets lejanos, y encaja mejor con las reglas de consistencia de las prop firms.

### Estrategia base: Apertura + VWAP (dos setups complementarios)

**Setup A — Opening Range Breakout filtrado (ORB):**
1. Definir el rango de los primeros 15 minutos de la sesión regular (9:30–9:45 ET).
2. Operar la ruptura **solo si** coincide con el sesgo de tendencia (precio vs. VWAP y vs. apertura diaria) y el rango no es anormalmente amplio (filtro de volatilidad con ATR).
3. Stop: extremo opuesto del rango o 1×ATR(14) de 5 min, lo que sea menor. Target: 1.2–1.5R.

**Setup B — Reversión a VWAP en tendencia:**
1. En días con tendencia definida, esperar un retroceso del precio hasta la banda de VWAP.
2. Entrar a favor de la tendencia con confirmación (vela de rechazo / delta de volumen).
3. Stop corto detrás de la banda; target en el extremo previo. R:R ~1:1 con winrate esperado alto.

**Filtros de "no operar" (tan importantes como las señales):**
- Días de noticias de alto impacto (FOMC, CPI, NFP) → no operar o solo después del dato (calendario económico gratuito vía API).
- Rango nocturno anormal o gaps extremos → sesión descartada.
- Ya se ejecutaron 2 trades, o se alcanzó el tope de ganancia/pérdida diaria → apagado.

### Expectativa matemática de referencia

Con riesgo fijo de 1R por trade, R:R 1.2 y winrate 62%:

```
E = 0.62 × 1.2R − 0.38 × 1R = +0.364R por trade
```

Con R = $150 (cuenta 50K, riesgo ~0.3% del nominal, 15% del límite diario), ~40 trades/mes → esperanza de ~+$2,180/mes brutos. Una evaluación con target de $3,000 se pasa en 6–8 semanas de forma conservadora, sin violar consistencia. **Estos números son hipótesis a validar en backtest, no promesas.**

---

## 3. Gestión de riesgo (el corazón del bot)

Módulo `risk_manager` con vetos jerárquicos — cualquier "no" bloquea la orden:

1. **Trailing drawdown tracker:** replica el cálculo exacto de la firma (algunas lo calculan sobre equity intra-trade, otras sobre cierre). Zona roja configurable: si el colchón restante < 40%, el riesgo por trade se reduce a la mitad; < 25%, solo se permite 1 micro.
2. **Límite de pérdida diaria propio** (más estricto que el de la firma): p. ej. 50% del daily loss limit oficial. Al tocarlo → flat + bloqueo hasta el día siguiente.
3. **Tope de ganancia diaria** (por consistencia): al alcanzarlo → flat + bloqueo.
4. **Máximo 2 trades/día**, sin re-entradas tras 2 pérdidas.
5. **Position sizing dinámico:** contratos = floor(riesgo_permitido / (stop_ticks × valor_tick)). Nunca promediar en contra, nunca mover el stop en contra.
6. **Flat forzado** 10 min antes del cierre y antes de noticias programadas.
7. **Kill switch de infraestructura:** si se pierde el websocket o hay órdenes en estado desconocido → cancelar todo, cerrar posición a mercado, alertar por Telegram.

Todo parámetro de riesgo vive en configuración (`risk.yaml`), nunca hardcodeado, para adaptar el mismo bot a distintas firmas y tamaños de cuenta.

---

## 4. Arquitectura técnica (costo ~$0)

```
┌────────────────────────────────────────────────────────┐
│                        BOT (Python)                     │
│                                                        │
│  data_feed ──► strategy ──► risk_manager ──► executor  │
│     │              │             │              │      │
│     ▼              ▼             ▼              ▼      │
│  websocket     señales      vetos/sizing    API bróker │
│  (Tradovate/   (ORB, VWAP)  (DD, límites)  (demo→eval) │
│   ProjectX)                                            │
│                                                        │
│  journal (SQLite) ── métricas ── alertas Telegram      │
└────────────────────────────────────────────────────────┘
```

### Stack (todo gratuito)

| Componente | Herramienta | Costo |
|---|---|---|
| Lenguaje | Python 3.11+ (asyncio) | $0 |
| Datos en vivo + ejecución demo | **API de Tradovate** (cuenta demo gratuita, REST + WebSocket) o **ProjectX/TopstepX API** si la firma elegida es Topstep | $0 |
| Datos históricos para backtest | Barras 1m/5m desde la propia API demo de Tradovate; complementar con créditos gratuitos de Databento (~$125 al registrarse) para historia profunda de CME | $0 |
| Backtesting | `vectorbt` o motor propio ligero (mismo código de estrategia que producción) | $0 |
| Base de datos / journal | SQLite | $0 |
| Alertas y control remoto | Bot de Telegram (`python-telegram-bot`) — patrón ya probado en este repo | $0 |
| Hosting | La propia PC durante la sesión (2.5 h/día); opcional VPS gratuito (Oracle Cloud Free Tier) | $0 |
| Gráficas de validación manual | TradingView plan gratuito | $0 |

**El único costo real del proyecto es la evaluación de fondeo** (típ. $35–$165/mes según firma y promociones; Apex y MyFundedFutures suelen tener descuentos de 80%). Ratio costo/beneficio: con una inversión total < $100 se accede a una cuenta cuyo primer payout típico es $1,000–$2,000+.

### Módulos del código

```
futures_bot/
├── config/           # risk.yaml, strategy.yaml, firm_rules.yaml (reglas por prop firm)
├── data/             # websocket feed, agregador de barras, calendario económico
├── strategy/         # orb.py, vwap_reversion.py — funciones puras (testeables)
├── risk/             # drawdown_tracker.py, limits.py, sizing.py
├── execution/        # tradovate_client.py / projectx_client.py, order_manager.py
├── journal/          # SQLite: cada trade con contexto completo, métricas diarias
├── notify/           # telegram.py: señales, confirmación semi-auto, kill switch remoto
└── backtest/         # runner que reutiliza strategy/ y risk/ sin cambios
```

Principio clave: **la estrategia y el riesgo son funciones puras** que reciben barras y estado, y devuelven decisiones. Así el mismo código corre en backtest, simulado y en vivo — elimina la fuente #1 de discrepancias backtest/real.

---

## 5. Fases del proyecto

### Fase 0 — Preparación (1 semana)
- Elegir prop firm objetivo y **leer sus reglas de automatización** (recomendado empezar el análisis con Topstep por su API oficial ProjectX, y comparar con Apex/MFFU por precio).
- Crear cuenta demo de Tradovate; validar acceso a API (auth, market data, órdenes).
- Codificar `firm_rules.yaml` con las reglas exactas de 2–3 firmas candidatas.

### Fase 1 — Datos + backtest (2–3 semanas)
- Descargar 2+ años de barras de 1 min de MES/MNQ.
- Implementar estrategia y motor de riesgo como funciones puras; backtest con comisiones y slippage realistas (1 tick de slippage por lado, ~$1.34/lado en micros).
- **Criterio de avance:** winrate ≥ 58% out-of-sample (walk-forward), máx. drawdown de la curva < 60% del trailing drawdown de la firma, y que la simulación *pase la evaluación* en ≥ 80% de ventanas históricas de 2 meses.

### Fase 2 — Paper trading en vivo (4 semanas mínimo)
- Bot conectado a demo de Tradovate en tiempo real, con reglas de la firma simuladas localmente.
- Comparar cada trade real-demo vs. lo que dijo el backtest ese día (detectar sesgos de datos/latencia).
- **Criterio de avance:** 4 semanas consecutivas cumpliendo todas las reglas simuladas y equity positiva, con winrate ≥ 60%.

### Fase 3 — Evaluación real (1–2 meses)
- Comprar la evaluación (aprovechar promoción). Modo semi-automático supervisado.
- Riesgo reducido al 70% del validado en paper las primeras 2 semanas.
- Registrar todo en el journal; revisión semanal de métricas.

### Fase 4 — Cuenta fondeada
- Mismas reglas, riesgo aún más conservador el primer mes (el drawdown en fondeada suele ser más estricto y los payouts tienen mínimos de días).
- Retirar temprano y frecuente; escalar contratos solo con colchón > 1.5× drawdown.

---

## 6. Métricas de éxito y control

Panel diario (Telegram + journal):

- Winrate acumulado (objetivo ≥ 60%, alarma < 55% en ventana de 20 trades)
- Esperanza en R por trade, profit factor (objetivo > 1.4)
- Colchón de trailing drawdown restante (%)
- % del profit total que representa el mejor día (consistencia, mantener < 30%)
- Adherencia: nº de vetos del risk manager y cero violaciones de reglas de firma

**Regla de re-evaluación:** si el winrate real en 40 trades cae bajo 52%, se detiene la operación y se vuelve a Fase 1/2 con los datos nuevos. El bot nunca "recupera pérdidas" cambiando el riesgo.

---

## 7. Riesgos y mitigaciones

| Riesgo | Mitigación |
|---|---|
| La firma prohíbe/limita bots | Modo semi-automático supervisado; confirmar por escrito con soporte antes de la Fase 3 |
| Sobreajuste del backtest | Walk-forward, out-of-sample estricto, pocas variables (< 6 parámetros), Fase 2 obligatoria |
| Discrepancia demo vs. real (fills, latencia) | Slippage pesimista en backtest; micros (liquidez altísima); órdenes limit donde sea posible |
| Trailing drawdown intra-trade (Apex-style) | El tracker replica el cálculo exacto de cada firma desde `firm_rules.yaml` |
| Caída de conexión con posición abierta | Kill switch + stop de protección SIEMPRE en el servidor del bróker (orden bracket/OCO nativa) |
| Cambio de régimen de mercado | Filtros de volatilidad; regla de re-evaluación de la sección 6 |

---

## 8. Presupuesto total estimado

| Concepto | Costo |
|---|---|
| Desarrollo, datos, backtesting, paper trading | $0 |
| Hosting/alertas | $0 |
| Evaluación 50K (con promoción) | $35–$100 |
| **Total hasta cuenta fondeada** | **< $100** |

Con un primer objetivo de payout de $1,000–$2,000, el ratio costo/beneficio objetivo es ≥ 10:1, con el riesgo monetario acotado estrictamente al precio de la evaluación.
