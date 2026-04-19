import asyncio
from datetime import datetime
import pytz
from telegram import Bot
from telegram.error import TelegramError
from database.db import get_db
from database.models import Alert, Prediction, Match
from database.queries import get_todays_value_bets, get_upcoming_value_bets, alert_already_sent, alert_already_sent_for_market
from models.kelly import KellyCriterion
from config import TELEGRAM_TOKEN, TELEGRAM_CHAT_ID, DEFAULT_BANKROLL, KELLY_FRACTION, MAX_STAKE_PCT
from utils.logger import log

BOGOTA_TZ = pytz.timezone("America/Bogota")

MARKET_NAMES = {
    "over_2.5": "Over 2.5 Goles ⬆️",
    "under_2.5": "Under 2.5 Goles ⬇️",
    "btts_yes": "Ambos Anotan (BTTS) ✅",
    "btts_no": "NO Ambos Anotan ❌",
    "home_win": "Victoria Local 🏠",
    "draw": "Empate 🤝",
    "away_win": "Victoria Visitante ✈️",
}

kelly = KellyCriterion(fraction=KELLY_FRACTION, max_stake_pct=MAX_STAKE_PCT)


def format_value_bet_alert(match: Match, prediction: Prediction, bankroll: float = DEFAULT_BANKROLL) -> str:
    """Genera mensaje de alerta formateado para Telegram (HTML)."""
    kelly_info = kelly.calculate_stake(
        model_prob=prediction.model_probability,
        decimal_odds=prediction.best_odds or 2.0,
        bankroll=bankroll,
    )

    market_label = MARKET_NAMES.get(prediction.market, prediction.market)

    # Convertir fecha a hora Colombia
    match_date = match.match_date
    if match_date.tzinfo is not None:
        match_date_col = match_date.astimezone(BOGOTA_TZ)
    else:
        # Naive datetime desde DB → asumir UTC, luego convertir a COL
        match_date_col = pytz.utc.localize(match_date).astimezone(BOGOTA_TZ)

    date_str = match_date_col.strftime("%A %d %b %Y — %I:%M %p COL")

    implied_prob = 1 / (prediction.best_odds or 2.0)

    msg = (
        f"🎯 <b>VALUE BET DETECTADA</b>\n\n"
        f"⚽ {match.league}\n"
        f"🏟️ {match.home_team} vs {match.away_team}\n"
        f"📅 {date_str}\n\n"
        f"📊 <b>Mercado:</b> {market_label}\n"
        f"📈 <b>Cuota referencia ({prediction.bookmaker or 'N/A'}):</b> {prediction.best_odds:.2f}\n"
        f"🤖 <b>Prob. modelo:</b> {prediction.model_probability * 100:.1f}%\n"
        f"💹 <b>Prob. implícita cuota:</b> {implied_prob * 100:.1f}%\n"
        f"✅ <b>Edge estimado:</b> +{prediction.edge * 100:.1f}%\n\n"
        f"💰 <b>Stake sugerido:</b> {stake_tier(prediction.edge, bankroll)[0]} "
        f"· {stake_tier(prediction.edge, bankroll)[1]*100:.0f}% "
        f"· ${_fmt_cop(stake_tier(prediction.edge, bankroll)[2])} COP\n"
        f"   <i>(Kelly ref: {kelly_info['stake_pct']}% · ${kelly_info['stake_amount']:,} COP)</i>\n\n"
        f"⚠️ <i>Verificar cuota actual en Betplay/Wplay antes de apostar</i>\n"
        f"🔗 <i>Edge mínimo recomendado: 5%</i>"
    )
    return msg


MARKET_SHORT = {
    "over_2.5":  "Over2.5",
    "under_2.5": "Under2.5",
    "btts_yes":  "BTTS Sí",
    "btts_no":   "BTTS No",
    "home_win":  "Local",
    "draw":      "Empate",
    "away_win":  "Visitante",
}


# Tiers de stake según edge. Bankroll 500.000 COP → 5% = 25k, 3% = 15k, 1% = 5k.
# Coincide con el framework del proyecto de Claude (alto/medio/pequeño).
def stake_tier(edge: float, bankroll: float) -> tuple[str, float, int]:
    """Devuelve (label, pct, amount_cop) según el edge."""
    if edge >= 0.08:
        pct = 0.05
        return ("🔥 ALTO", pct, int(bankroll * pct))
    if edge >= 0.05:
        pct = 0.03
        return ("💪 MEDIO", pct, int(bankroll * pct))
    pct = 0.01
    return ("🎲 PEQUEÑO", pct, int(bankroll * pct))


def _fmt_cop(amount: int) -> str:
    """Formatea entero como '25.000' (separador de miles con punto, estilo CO)."""
    return f"{amount:,.0f}".replace(",", ".")


def format_bets_consolidated(bets: list, bankroll: float = DEFAULT_BANKROLL,
                              seen_markets: set = None) -> str:
    """
    Formatea todas las value bets en UN solo mensaje HTML.
    Agrupa múltiples mercados del mismo partido en pocas líneas.
    Fácil de leer en móvil y copiar/pegar en Claude AI.
    seen_markets: set de "match_id:market" ya notificados (para /analizar).
    """
    DIAS_ES = {0: "Lunes", 1: "Martes", 2: "Miércoles", 3: "Jueves",
               4: "Viernes", 5: "Sábado", 6: "Domingo"}
    now_str = datetime.now(BOGOTA_TZ).strftime("%d/%m %H:%M")
    if seen_markets is None:
        seen_markets = set()

    # Agrupar bets por (date_key, league, match_id)
    from collections import defaultdict
    groups = defaultdict(list)
    match_meta = {}

    for prediction, match in sorted(bets, key=lambda pb: pb[1].match_date):
        match_date = match.match_date
        if match_date.tzinfo:
            mdate_col = match_date.astimezone(BOGOTA_TZ)
        else:
            mdate_col = pytz.utc.localize(match_date).astimezone(BOGOTA_TZ)

        date_key = mdate_col.strftime("%Y-%m-%d")
        key = (date_key, match.league, match.id)
        groups[key].append(prediction)
        match_meta[match.id] = (match, mdate_col)

    new_count  = sum(1 for pred, match in bets
                     if f"{match.id}:{pred.market}" not in seen_markets)
    seen_count = len(bets) - new_count

    header_parts = [f"Dixon-Coles · {new_count} nueva(s)"]
    if seen_count:
        header_parts.append(f"🔁 {seen_count} ya enviada(s)")

    lines = [
        f"🎯 <b>BetAnalyzer — {now_str} COL</b>",
        f"<i>{' · '.join(header_parts)}</i>",
    ]

    current_date = None
    current_league = None

    for (date_key, league, match_id), preds in groups.items():
        match, mdate_col = match_meta[match_id]
        date_label = f"{DIAS_ES[mdate_col.weekday()]} {mdate_col.strftime('%d/%m')}"
        time_str = mdate_col.strftime("%H:%M")

        if date_key != current_date:
            lines += ["", f"━━ <b>{date_label}</b> ━━"]
            current_date = date_key
            current_league = None

        if league != current_league:
            lines.append(f"<i>{league}</i>")
            current_league = league

        lines.append(f"⚽ <b>{match.home_team} vs {match.away_team}</b> · {time_str}")

        for pred in sorted(preds, key=lambda p: -p.edge):
            mk = f"{match_id}:{pred.market}"
            is_seen = mk in seen_markets
            mshort = MARKET_SHORT.get(pred.market, pred.market)
            icon = "🔁" if is_seen else ("✅" if pred.edge >= 0.08 else "🟡")
            tier_label, tier_pct, tier_cop = stake_tier(pred.edge, bankroll)
            lines.append(
                f"  {icon} <b>{mshort}</b> · cuota {pred.best_odds:.2f} · "
                f"mod {pred.model_probability*100:.0f}% · edge +{pred.edge*100:.1f}%"
            )
            lines.append(
                f"     → {tier_label} · {tier_pct*100:.0f}% · ${_fmt_cop(tier_cop)} COP"
            )

    lines += ["", "─────────────────────",
              f"💼 Bankroll referencia: ${_fmt_cop(int(bankroll))} COP",
              "🔥 ALTO 5% · 💪 MEDIO 3% · 🎲 PEQUEÑO 1%",
              "⚠️ <i>Verifica cuota en Betplay/Wplay antes de apostar</i>"]
    return "\n".join(lines)


def _send_chunks(text: str, parse_mode: str = "HTML") -> int | None:
    """Envía texto en chunks si supera el límite de Telegram (4096 chars)."""
    MAX_LEN = 3800
    if len(text) <= MAX_LEN:
        return send_message_sync(text, parse_mode)

    lines = text.split("\n")
    chunks, current, cur_len = [], [], 0
    for line in lines:
        line_len = len(line) + 1
        if cur_len + line_len > MAX_LEN and current:
            chunks.append("\n".join(current))
            current, cur_len = [line], line_len
        else:
            current.append(line)
            cur_len += line_len
    if current:
        chunks.append("\n".join(current))

    msg_id = None
    for chunk in chunks:
        msg_id = send_message_sync(chunk, parse_mode)
    return msg_id


def format_no_bets_message() -> str:
    return (
        "📭 <b>Sin value bets hoy</b>\n\n"
        "No se detectaron oportunidades con edge ≥ 5% para los partidos de hoy.\n"
        "Se revisarán de nuevo a las 2:30 PM COL."
    )


async def send_telegram_message(text: str, parse_mode: str = "HTML") -> int | None:
    """Envía un mensaje por Telegram y retorna el message_id."""
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        log.warning("Telegram no configurado (TELEGRAM_TOKEN o TELEGRAM_CHAT_ID vacíos).")
        return None

    bot = Bot(token=TELEGRAM_TOKEN)
    try:
        message = await bot.send_message(
            chat_id=TELEGRAM_CHAT_ID,
            text=text,
            parse_mode=parse_mode,
        )
        log.info(f"Mensaje enviado a Telegram (id={message.message_id})")
        return message.message_id
    except TelegramError as e:
        log.error(f"Error enviando mensaje Telegram: {e}")
        return None


def send_message_sync(text: str, parse_mode: str = "HTML") -> int | None:
    """Wrapper síncrono para enviar mensajes."""
    return asyncio.run(send_telegram_message(text, parse_mode))


def format_odds_api_footer() -> str:
    """Genera línea de estado de la Odds API para adjuntar al final de las alertas."""
    import state
    from config import ODDS_API_KEY_INDEX, ODDS_API_KEYS
    remaining = state.odds_api_remaining
    consumed = state.odds_api_last_consumed

    if remaining is None:
        return ""

    consumed_str = f"consumidos en este ciclo: {consumed}" if consumed is not None else ""

    # Calcular siguiente key para mostrar en warnings
    def _next_key_hint():
        if ODDS_API_KEY_INDEX <= 0:
            return ""
        total = len([v for v in ODDS_API_KEYS.values() if v])
        if total == 0:
            return ""
        next_idx = (ODDS_API_KEY_INDEX % total) + 1
        return f" → próxima: Key #{next_idx}"

    if remaining <= 50:
        hint = _next_key_hint()
        status = f"🚨 <b>ATENCIÓN: solo quedan {remaining} requests</b>{hint} — actualiza en Railway"
    elif remaining <= 100:
        hint = _next_key_hint()
        status = f"⚠️ <b>Requests bajos: {remaining} restantes</b>{hint}"
    else:
        key_label = f" (Key #{ODDS_API_KEY_INDEX})" if ODDS_API_KEY_INDEX > 0 else ""
        status = f"✅ Requests restantes: <b>{remaining}</b>{key_label}"

    parts = [f"\n─────────────────────\n📡 <i>Odds API — {status}"]
    if consumed_str:
        parts.append(f"  ({consumed_str})</i>")
    else:
        parts.append("</i>")

    return "".join(parts)


def send_daily_alerts(bankroll: float = DEFAULT_BANKROLL):
    """Job principal: envía alertas de value bets de los próximos 3 días.
    Usa deduplicación por (match_id, market) para sobrevivir a redeploys."""
    log.info("Enviando alertas diarias de value bets (próximos 3 días)...")

    with get_db() as db:
        value_bets = get_upcoming_value_bets(db, days_ahead=3)

        # Filtrar los ya notificados por match+market (robusto ante redeploys)
        pending = [
            (pred, match) for pred, match in value_bets
            if not alert_already_sent_for_market(db, match.id, pred.market)
        ]

        if not pending:
            already = len(value_bets) - len(pending)
            if value_bets:
                log.info(f"Todas las {len(value_bets)} value bets ya fueron notificadas anteriormente.")
            else:
                msg = format_no_bets_message() + format_odds_api_footer()
                send_message_sync(msg)
                log.info("Mensaje 'sin value bets' enviado.")
            return 0

        # Enviar todas las value bets en UN solo mensaje consolidado
        text = format_bets_consolidated(pending, bankroll)
        text += format_odds_api_footer()
        msg_id = _send_chunks(text)

        # Registrar todas las alertas como enviadas
        for prediction, match in pending:
            alert = Alert(
                prediction_id=prediction.id,
                match_id=match.id,
                message_text=f"consolidated: {prediction.market} edge={prediction.edge*100:+.1f}%",
                telegram_message_id=msg_id,
            )
            db.add(alert)

        log.info(f"Alertas enviadas: {len(pending)} nuevas consolidadas en 1 mensaje (de {len(value_bets)} value bets totales)")
        return len(pending)


def send_weekly_report():
    """Envía resumen semanal de rendimiento."""
    from database.queries import get_roi_stats, get_roi_by_league

    with get_db() as db:
        stats = get_roi_stats(db)
        by_league = get_roi_by_league(db)

    if stats["total_bets"] == 0:
        msg = "📊 <b>Resumen Semanal</b>\n\nAún no hay apuestas registradas esta semana."
        send_message_sync(msg)
        return

    league_lines = ""
    for league, s in by_league.items():
        emoji = "🟢" if s["roi"] >= 0 else "🔴"
        league_lines += f"  {emoji} {league}: {s['roi']:+.1f}% ROI ({s['bets']} apuestas)\n"

    msg = (
        f"📊 <b>Resumen Semanal</b>\n\n"
        f"📈 <b>Rendimiento general</b>\n"
        f"  Total apuestas: {stats['total_bets']}\n"
        f"  Ganadas: {stats['wins']} | Perdidas: {stats['losses']}\n"
        f"  Win rate: {stats['win_rate']:.1f}%\n"
        f"  Total apostado: ${stats['total_staked']:,.0f} COP\n"
        f"  Ganancia/Pérdida: ${stats['total_pl']:+,.0f} COP\n"
        f"  ROI: {stats['roi']:+.2f}%\n\n"
        f"🏆 <b>Por liga</b>\n{league_lines}"
    )
    send_message_sync(msg)
    log.info("Resumen semanal enviado.")
