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
        f"💰 <b>Stake sugerido (Quarter Kelly):</b> {kelly_info['stake_pct']}% del bankroll\n"
        f"   → Con bankroll ${bankroll:,.0f} COP → apostar ${kelly_info['stake_amount']:,} COP\n\n"
        f"⚠️ <i>Verificar cuota actual en Betplay/Wplay antes de apostar</i>\n"
        f"🔗 <i>Edge mínimo recomendado: 5%</i>"
    )
    return msg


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

        sent = 0
        for i, (prediction, match) in enumerate(pending):
            text = format_value_bet_alert(match, prediction, bankroll)
            # Footer solo en el último mensaje
            if i == len(pending) - 1:
                text += format_odds_api_footer()
            msg_id = send_message_sync(text)

            # Registrar alerta enviada
            alert = Alert(
                prediction_id=prediction.id,
                match_id=match.id,
                message_text=text,
                telegram_message_id=msg_id,
            )
            db.add(alert)
            sent += 1

        log.info(f"Alertas enviadas: {sent} nuevas (de {len(value_bets)} value bets totales)")
        return sent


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
