import asyncio
import os
import tempfile

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, ConversationHandler, MessageHandler, filters
from database.db import get_db
from database.models import UserBet, Prediction, Match
from database.queries import (
    get_todays_value_bets, get_roi_stats, get_roi_by_league,
    save_expense, get_expenses_current_month, get_expenses_last_days, get_expenses_summary,
)
from bot.alerts import format_value_bet_alert, MARKET_NAMES
from config import DEFAULT_BANKROLL, TELEGRAM_TOKEN, GOOGLE_DRIVE_FOLDER_ID, GOOGLE_SHEETS_ID
from utils.logger import log

# Estados para ConversationHandler
REGISTRAR_PREDICTION, REGISTRAR_MONTO, REGISTRAR_CUOTA, REGISTRAR_BOOKMAKER = range(4)
RESULTADO_BET, RESULTADO_VALOR = range(4, 6)
BANKROLL_VALOR = 6

# Bankroll en memoria (persiste por sesión)
_user_bankroll: dict[int, float] = {}


def get_bankroll(user_id: int) -> float:
    return _user_bankroll.get(user_id, DEFAULT_BANKROLL)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = (
        "🤖 <b>BetCol — Bot de Análisis de Apuestas</b>\n\n"
        "Analizo partidos de fútbol con el modelo Dixon-Coles y te envío "
        "alertas cuando encuentro <b>value bets</b> con edge ≥ 5%.\n\n"
        "⚠️ <b>Importante:</b> Este bot NUNCA apuesta automáticamente. "
        "Siempre verificas la cuota en Betplay/Wplay antes de apostar.\n\n"
        "<b>Apuestas:</b>\n"
        "/analizar — Analiza partidos próximos (todos los edges)\n"
        "/analizar_hoy — Igual pero solo partidos de hoy\n"
        "/hoy — Value bets detectadas hoy (edge ≥ 5%)\n"
        "/stats — Estadísticas generales\n"
        "/roi — ROI detallado por liga\n"
        "/registrar — Registrar una apuesta realizada\n"
        "/resultado — Registrar resultado de una apuesta\n"
        "/bankroll — Configurar tu bankroll actual\n"
        "/diagnostico — Estado del sistema y pipeline\n\n"
        "<b>Gastos (foto de recibo):</b>\n"
        "Envía una foto — El bot extrae comercio, monto y categoría\n"
        "/gastos — Resumen de gastos del mes actual\n"
        "/gastos_semana — Gastos de los últimos 7 días\n\n"
        "📊 Mercados: Over/Under 2.5 | BTTS | 1X2\n"
        "⚽ Ligas: Premier League, La Liga, Serie A, Bundesliga, Ligue 1"
    )
    await update.message.reply_text(msg, parse_mode="HTML")


async def cmd_diagnostico(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Diagnóstico completo del estado del pipeline."""
    await update.message.reply_text("🔍 Analizando estado del sistema...", parse_mode="HTML")

    from database.models import Match, Odds, Prediction
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import func
    from config import MIN_EDGE, ODDS_API_KEY

    with get_db() as db:
        total_hist = db.query(Match).filter(Match.status == "finished").count()
        total_sched = db.query(Match).filter(Match.status == "scheduled").count()
        total_odds = db.query(Odds).count()
        total_value = db.query(Prediction).filter(Prediction.is_value_bet == True).count()

        leagues = db.query(Match.league, func.count(Match.id)).filter(
            Match.status == "finished"
        ).group_by(Match.league).all()

        now = datetime.now(timezone.utc)
        cutoff = now + timedelta(days=3)
        upcoming = db.query(Match).filter(
            Match.status == "scheduled",
            Match.match_date >= now,
            Match.match_date <= cutoff,
        ).all()

        upcoming_con_cuotas = sum(
            1 for m in upcoming
            if db.query(Odds).filter(Odds.match_id == m.id).first()
        )

        # Próximos 10 partidos (hasta 7 días) para mostrar en diagnóstico
        from database.queries import get_upcoming_matches
        next_matches = get_upcoming_matches(db, days_ahead=7)[:10]

        # Total scheduled en DB (sin límite de fecha) para diagnóstico
        total_sched_all = db.query(Match).filter(Match.status == "scheduled").count()

        best_pred = db.query(Prediction).order_by(Prediction.edge.desc()).first()

    api_ok = "✅" if ODDS_API_KEY else "❌ NO CONFIGURADA"

    import pytz
    BOGOTA_TZ = pytz.timezone("America/Bogota")

    lines = [
        "📊 <b>Diagnóstico del Sistema</b>\n",
        "<b>Base de Datos:</b>",
        f"  • Partidos históricos: <b>{total_hist}</b> {'✅' if total_hist >= 100 else '❌ insuficiente (mín 100)'}",
        f"  • Partidos scheduled (total DB): {total_sched_all}",
        f"  • Registros de cuotas: {total_odds}",
        f"  • Value bets guardadas: {total_value}",
        "",
        "<b>Próximos 7 días (ventana de análisis):</b>",
        f"  • Partidos en agenda: {len(upcoming)}",
        f"  • Con cuotas disponibles: {upcoming_con_cuotas} {'✅' if upcoming_con_cuotas > 0 else '⚠️'}",
    ]

    if next_matches:
        lines.append("")
        lines.append("<b>Próximos partidos en DB:</b>")
        for m in next_matches:
            mdate = m.match_date
            if mdate.tzinfo:
                mdate = mdate.astimezone(BOGOTA_TZ)
            has_odds = "📊" if db.query(Odds).filter(Odds.match_id == m.id).first() else "❌"
            lines.append(f"  {has_odds} {mdate.strftime('%d/%m %H:%M')} COL — {m.home_team} vs {m.away_team} ({m.league})")
    else:
        lines.append("  ⚠️ Sin partidos en los próximos 7 días")

    lines += [
        "",
        "<b>Históricos por liga:</b>",
    ]

    for league, cnt in sorted(leagues, key=lambda x: x[1], reverse=True):
        lines.append(f"  • {league}: {cnt}")

    if not leagues:
        lines.append("  ❌ Sin datos — descarga histórica pendiente")

    lines += [
        "",
        "<b>Configuración:</b>",
        f"  • Odds API Key: {api_ok}",
        f"  • Edge mínimo: {MIN_EDGE*100:.0f}%",
        "",
        "<b>Mejor edge encontrado:</b>",
    ]

    if best_pred:
        lines.append(
            f"  {best_pred.market} @ {best_pred.best_odds:.2f} → "
            f"edge={best_pred.edge*100:+.1f}% ({best_pred.bookmaker})"
        )
    else:
        lines.append("  Sin predicciones generadas aún")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_hoy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _check_bootstrap_ready(update):
        return
    user_id = update.effective_user.id
    bankroll = get_bankroll(user_id)

    with get_db() as db:
        value_bets = get_todays_value_bets(db)

    if not value_bets:
        await update.message.reply_text(
            "📭 <b>Sin value bets hoy</b>\n\nNo se detectaron oportunidades con edge ≥ 5% para hoy.",
            parse_mode="HTML",
        )
        return

    await update.message.reply_text(
        f"🎯 <b>{len(value_bets)} value bet(s) para hoy:</b>",
        parse_mode="HTML",
    )

    with get_db() as db:
        for prediction, match in value_bets:
            msg = format_value_bet_alert(match, prediction, bankroll)
            await update.message.reply_text(msg, parse_mode="HTML")


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with get_db() as db:
        stats = get_roi_stats(db)

    if stats["total_bets"] == 0:
        await update.message.reply_text(
            "📊 Aún no hay apuestas registradas.\nUsa /registrar para añadir una.",
            parse_mode="HTML",
        )
        return

    emoji_roi = "🟢" if stats["roi"] >= 0 else "🔴"
    msg = (
        f"📊 <b>Estadísticas generales</b>\n\n"
        f"Total apuestas: <b>{stats['total_bets']}</b>\n"
        f"✅ Ganadas: {stats['wins']} | ❌ Perdidas: {stats['losses']}\n"
        f"Win rate: <b>{stats['win_rate']:.1f}%</b>\n\n"
        f"💰 Total apostado: ${stats['total_staked']:,.0f} COP\n"
        f"📈 Ganancia/Pérdida: ${stats['total_pl']:+,.0f} COP\n"
        f"{emoji_roi} ROI: <b>{stats['roi']:+.2f}%</b>"
    )
    await update.message.reply_text(msg, parse_mode="HTML")


async def cmd_roi(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with get_db() as db:
        by_league = get_roi_by_league(db)

    if not by_league:
        await update.message.reply_text("Sin datos de ROI por liga aún.", parse_mode="HTML")
        return

    lines = ["📊 <b>ROI por liga</b>\n"]
    for league, s in sorted(by_league.items(), key=lambda x: x[1]["roi"], reverse=True):
        emoji = "🟢" if s["roi"] >= 0 else "🔴"
        lines.append(
            f"{emoji} <b>{league}</b>\n"
            f"   ROI: {s['roi']:+.1f}% | Win rate: {s['win_rate']:.1f}%\n"
            f"   Apuestas: {s['bets']} | P/L: ${s['pl']:+,.0f} COP\n"
        )

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


# --- Conversación: registrar apuesta ---

async def cmd_registrar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with get_db() as db:
        value_bets = get_todays_value_bets(db)

    if not value_bets:
        await update.message.reply_text(
            "No hay value bets activas hoy para registrar.\n"
            "Puedes registrar igualmente enviando el ID de predicción si lo tienes."
        )
        context.user_data["bets_list"] = []
    else:
        lines = ["<b>Value bets activas (selecciona el número):</b>\n"]
        bets_list = []
        for i, (pred, match) in enumerate(value_bets, 1):
            market = MARKET_NAMES.get(pred.market, pred.market)
            lines.append(f"{i}. {match.home_team} vs {match.away_team} — {market} @ {pred.best_odds:.2f}")
            bets_list.append(pred.id)
        context.user_data["bets_list"] = bets_list
        await update.message.reply_text("\n".join(lines), parse_mode="HTML")

    await update.message.reply_text("Ingresa el número de la apuesta (o el ID de predicción directo):")
    return REGISTRAR_PREDICTION


async def registrar_prediction(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    bets_list = context.user_data.get("bets_list", [])

    try:
        idx = int(text)
        if bets_list and 1 <= idx <= len(bets_list):
            context.user_data["prediction_id"] = bets_list[idx - 1]
        else:
            context.user_data["prediction_id"] = idx
    except ValueError:
        await update.message.reply_text("Ingresa un número válido.")
        return REGISTRAR_PREDICTION

    await update.message.reply_text("¿Cuánto apostaste? (monto en COP, ej: 50000)")
    return REGISTRAR_MONTO


async def registrar_monto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        monto = float(update.message.text.strip().replace(",", "").replace(".", ""))
        context.user_data["stake"] = monto
    except ValueError:
        await update.message.reply_text("Ingresa un monto numérico válido (ej: 50000).")
        return REGISTRAR_MONTO

    await update.message.reply_text("¿A qué cuota apostaste? (ej: 1.95)")
    return REGISTRAR_CUOTA


async def registrar_cuota(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        cuota = float(update.message.text.strip().replace(",", "."))
        context.user_data["odds"] = cuota
    except ValueError:
        await update.message.reply_text("Ingresa una cuota válida (ej: 1.95).")
        return REGISTRAR_CUOTA

    await update.message.reply_text("¿En qué bookmaker? (ej: Betplay, Wplay, otro)")
    return REGISTRAR_BOOKMAKER


async def registrar_bookmaker(update: Update, context: ContextTypes.DEFAULT_TYPE):
    bookmaker = update.message.text.strip()
    prediction_id = context.user_data.get("prediction_id")
    stake = context.user_data.get("stake")
    odds = context.user_data.get("odds")

    with get_db() as db:
        pred = db.query(Prediction).filter(Prediction.id == prediction_id).first()
        if not pred:
            await update.message.reply_text(f"No encontré predicción con ID {prediction_id}.")
            return ConversationHandler.END

        bet = UserBet(
            prediction_id=pred.id,
            match_id=pred.match_id,
            stake_amount=stake,
            odds_taken=odds,
            bookmaker=bookmaker,
            result="pending",
        )
        db.add(bet)
        db.flush()
        bet_id = bet.id

    await update.message.reply_text(
        f"✅ Apuesta registrada (ID: {bet_id})\n"
        f"Monto: ${stake:,.0f} COP @ {odds:.2f} en {bookmaker}\n\n"
        "Usa /resultado cuando conozcas el resultado.",
        parse_mode="HTML",
    )
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("Operación cancelada.")
    return ConversationHandler.END


# --- Conversación: registrar resultado ---

async def cmd_resultado(update: Update, context: ContextTypes.DEFAULT_TYPE):
    with get_db() as db:
        pending = db.query(UserBet).filter(UserBet.result == "pending").all()
        if not pending:
            await update.message.reply_text("No tienes apuestas pendientes de resultado.")
            return ConversationHandler.END

        lines = ["<b>Apuestas pendientes:</b>\n"]
        ids = []
        for bet in pending:
            match = db.query(Match).filter(Match.id == bet.match_id).first()
            match_str = f"{match.home_team} vs {match.away_team}" if match else "Partido desconocido"
            lines.append(f"{bet.id}. {match_str} — ${bet.stake_amount:,.0f} @ {bet.odds_taken:.2f}")
            ids.append(bet.id)
        context.user_data["pending_ids"] = ids

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")
    await update.message.reply_text("Ingresa el ID de la apuesta:")
    return RESULTADO_BET


async def resultado_bet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        bet_id = int(update.message.text.strip())
        context.user_data["bet_id"] = bet_id
    except ValueError:
        await update.message.reply_text("Ingresa un ID numérico.")
        return RESULTADO_BET

    await update.message.reply_text("Resultado: escribe 'win', 'loss' o 'void'")
    return RESULTADO_VALOR


async def resultado_valor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    resultado = update.message.text.strip().lower()
    if resultado not in ("win", "loss", "void"):
        await update.message.reply_text("Escribe 'win', 'loss' o 'void'.")
        return RESULTADO_VALOR

    bet_id = context.user_data.get("bet_id")

    with get_db() as db:
        bet = db.query(UserBet).filter(UserBet.id == bet_id).first()
        if not bet:
            await update.message.reply_text(f"No encontré apuesta con ID {bet_id}.")
            return ConversationHandler.END

        bet.result = resultado
        if resultado == "win":
            bet.profit_loss = bet.stake_amount * (bet.odds_taken - 1)
            pl_str = f"+${bet.profit_loss:,.0f} COP"
        elif resultado == "loss":
            bet.profit_loss = -bet.stake_amount
            pl_str = f"-${bet.stake_amount:,.0f} COP"
        else:
            bet.profit_loss = 0
            pl_str = "devuelto"

    emoji = "✅" if resultado == "win" else ("❌" if resultado == "loss" else "↩️")
    await update.message.reply_text(
        f"{emoji} Resultado registrado: <b>{resultado.upper()}</b>\nP/L: {pl_str}",
        parse_mode="HTML",
    )
    return ConversationHandler.END


# --- Bankroll ---

async def cmd_bankroll(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    current = get_bankroll(user_id)
    await update.message.reply_text(
        f"Tu bankroll actual es <b>${current:,.0f} COP</b>.\n\nIngresa el nuevo monto:",
        parse_mode="HTML",
    )
    return BANKROLL_VALOR


async def bankroll_valor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user_id = update.effective_user.id
    try:
        valor = float(update.message.text.strip().replace(",", "").replace(".", ""))
        _user_bankroll[user_id] = valor
        await update.message.reply_text(
            f"✅ Bankroll actualizado a <b>${valor:,.0f} COP</b>",
            parse_mode="HTML",
        )
    except ValueError:
        await update.message.reply_text("Ingresa un monto numérico (ej: 500000).")
    return ConversationHandler.END


def _compute_analysis(only_today: bool) -> dict:
    """
    Función SÍNCRONA pura con todo el cómputo pesado.
    Se ejecuta en un thread separado vía asyncio.to_thread().
    Retorna un dict con los resultados listos para enviar.
    """
    import pandas as pd
    from datetime import datetime, timedelta, timezone
    import pytz
    from database.models import Match
    from database.queries import get_upcoming_matches
    from data.odds_api import get_best_odds_by_market
    from models.model_cache import get_or_train_model
    from config import MIN_EDGE

    BOGOTA_TZ = pytz.timezone("America/Bogota")
    MARKET_LABELS = {
        "over_2.5":  "Ov2.5",
        "under_2.5": "Un2.5",
        "btts_yes":  "BTTS✓",
        "btts_no":   "BTTS✗",
        "home_win":  "Local",
        "draw":      "Empate",
        "away_win":  "Visit.",
    }
    MARKETS = [
        ("over_2.5", "over_2.5"),
        ("under_2.5", "under_2.5"),
        ("btts_yes", "btts_yes"),
        ("btts_no", "btts_no"),
        ("home_win", "1x2_home"),
        ("draw", "1x2_draw"),
        ("away_win", "1x2_away"),
    ]

    # Las cuotas ya están en la DB (descargadas por el scheduler y el bootstrap).
    # NO se llama a fetch_and_save_all_odds() aquí para evitar conflictos de
    # escritura concurrente en SQLite con el scheduler/bootstrap.

    # 1. Cargar históricos e IDs de partidos próximos (sesión corta, sin entrenar modelo)
    with get_db() as db:
        historical = (
            db.query(Match)
            .filter(Match.status == "finished", Match.home_goals != None)
            .order_by(Match.match_date.desc())
            .limit(10000)
            .all()
        )

        if len(historical) < 100:
            return {"error": f"Sin datos suficientes: {len(historical)} partidos históricos (mínimo 100)."}

        now = datetime.now(timezone.utc)
        if only_today:
            now_col = now.astimezone(BOGOTA_TZ)
            start = now_col.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
            end = start + timedelta(days=1)
            matches_raw = (
                db.query(Match)
                .filter(Match.status == "scheduled",
                        Match.match_date >= start,
                        Match.match_date < end)
                .order_by(Match.match_date)
                .all()
            )
        else:
            matches_raw = get_upcoming_matches(db, days_ahead=3)

        if not matches_raw:
            return {"empty": True, "only_today": only_today}

        # Serializar lo que necesitamos ANTES de cerrar la sesión
        historical_rows = [
            {"HomeTeam": m.home_team, "AwayTeam": m.away_team,
             "FTHG": m.home_goals, "FTAG": m.away_goals, "Date": m.match_date}
            for m in historical
        ]
        matches_data = [
            {
                "id": m.id,
                "home_team": m.home_team,
                "away_team": m.away_team,
                "match_date": m.match_date,
                "league": m.league,
            }
            for m in matches_raw
        ]
        n_historical = len(historical)

    # 3. Obtener modelo (desde caché si existe, o entrenar por primera vez)
    df = pd.DataFrame(historical_rows)
    try:
        model = get_or_train_model(df)
    except Exception as e:
        return {"error": f"Error entrenando modelo: {e}"}

    # 4. Calcular predicciones y edges (nueva sesión corta solo para leer cuotas)
    results = []
    matches_sin_cuotas = []

    with get_db() as db:
        from database.queries import get_notified_markets_for_match
        for match in matches_data:
            odds = get_best_odds_by_market(db, match["id"])
            if not odds:
                matches_sin_cuotas.append(f"{match['home_team']} vs {match['away_team']}")
                continue

            try:
                pred = model.predict_match(match["home_team"], match["away_team"])
            except Exception as e:
                log.warning(f"[ANALIZAR] Error prediciendo {match['home_team']} vs {match['away_team']}: {e}")
                continue

            # Mercados ya notificados para este partido (en Alert table)
            notified = get_notified_markets_for_match(db, match["id"])

            new_vb_lines  = []   # value bets nuevas (nunca notificadas)
            seen_vb_lines = []   # value bets ya notificadas antes
            other_lines   = []   # mercados sin edge positivo suficiente
            new_vb_data   = []   # datos para guardar en DB después de mostrar
            best_edge = -999

            for model_key, odds_key in MARKETS:
                if odds_key not in odds:
                    continue
                mp   = pred.get(model_key, 0)
                best = odds[odds_key]["odds"]
                bm   = odds[odds_key]["bookmaker"]
                edge = (mp * best) - 1
                best_edge = max(best_edge, edge)
                line = (
                    f"  {MARKET_LABELS.get(model_key, model_key)}: "
                    f"mod={mp*100:.0f}% cuota={best:.2f}({bm}) "
                    f"edge={edge*100:+.1f}%"
                )
                if edge >= MIN_EDGE:
                    if model_key in notified:
                        seen_vb_lines.append(line + " ✅ (ya notificado)")
                    else:
                        new_vb_lines.append(line + " ✅ NUEVO")
                        new_vb_data.append({
                            "match_id": match["id"],
                            "market": model_key,
                            "model_prob": mp,
                            "best_odds": best,
                            "bookmaker": bm,
                            "edge": edge,
                        })
                elif edge >= 0:
                    other_lines.append(line + " 🟡")
                else:
                    other_lines.append(line)

            match_date_col = match["match_date"]
            if match_date_col.tzinfo:
                match_date_col = match_date_col.astimezone(BOGOTA_TZ)
            time_str = match_date_col.strftime("%H:%M")

            hw = pred.get("home_win", 0)
            dr = pred.get("draw", 0)
            aw = pred.get("away_win", 0)
            results.append({
                "match_id":   match["id"],
                "match_line": (
                    f"⚽ <b>{match['home_team']} vs {match['away_team']}</b> — {time_str} COL\n"
                    f"xG {pred['home_expected_goals']:.2f}–{pred['away_expected_goals']:.2f}"
                    f" | 1X2: {hw*100:.0f}%/{dr*100:.0f}%/{aw*100:.0f}%"
                ),
                "new_vb_lines":  new_vb_lines,
                "seen_vb_lines": seen_vb_lines,
                "other_lines":   other_lines,
                "new_vb_data":   new_vb_data,
                "best_edge":     best_edge,
                "match_date":    match["match_date"],
                "league":        match["league"],
            })

    # Ordenar cronológicamente: primero por fecha, luego por liga
    results.sort(key=lambda x: (x["match_date"], x["league"]))
    return {
        "results": results,
        "matches_sin_cuotas": matches_sin_cuotas,
        "n_historical": n_historical,
        "min_edge": MIN_EDGE,
    }


async def _run_analysis(update: Update, only_today: bool = False):
    """
    Handler async: responde inmediatamente, corre el cómputo en un thread
    separado (asyncio.to_thread) para no bloquear el event loop, y envía
    un mensaje único consolidado apto para copiar y pegar en otro proyecto AI.
    """
    import asyncio
    from datetime import datetime
    import pytz

    scope = "hoy" if only_today else "próximos 3 días"
    await update.message.reply_text(
        f"⚙️ <b>Analizando partidos ({scope})...</b>\n"
        "Entrenando modelo Dixon-Coles, espera ~30 segundos.",
        parse_mode="HTML",
    )

    try:
        data = await asyncio.wait_for(
            asyncio.to_thread(_compute_analysis, only_today),
            timeout=180.0,
        )
    except asyncio.TimeoutError:
        log.error("[ANALIZAR] Timeout: _compute_analysis tardó más de 180 segundos.")
        await update.message.reply_text(
            "⏱️ <b>Timeout</b>: el análisis tardó demasiado (>2 min).\n"
            "El modelo puede estar ocupado con otra tarea. Intenta en 1 minuto.",
            parse_mode="HTML",
        )
        return
    except Exception as e:
        log.error(f"[ANALIZAR] Excepción en _compute_analysis: {e}", exc_info=True)
        await update.message.reply_text(
            f"❌ <b>Error al analizar</b>\n\n<code>{type(e).__name__}: {e}</code>\n\n"
            "Usa /diagnostico para verificar el estado del sistema.",
            parse_mode="HTML",
        )
        return

    if "error" in data:
        await update.message.reply_text(f"❌ {data['error']}", parse_mode="HTML")
        return

    if "empty" in data:
        scope_str = "hoy" if data["only_today"] else "los próximos 3 días"
        await update.message.reply_text(
            f"📭 No hay partidos scheduled para {scope_str} en la DB.\n"
            "Puede que las cuotas aún no se hayan descargado. "
            "Prueba en unos minutos o usa /diagnostico para verificar qué partidos hay en DB.",
            parse_mode="HTML",
        )
        return

    results           = data["results"]
    matches_sin_cuotas = data["matches_sin_cuotas"]
    n_hist            = data["n_historical"]
    min_edge          = data["min_edge"]

    if not results:
        msg = (
            "📭 Ningún partido tiene cuotas disponibles aún.\n\n"
            "Espera a que el scheduler descargue las cuotas (8 AM o 2 PM COL) "
            "o usa /diagnostico para verificar qué partidos hay en DB."
        )
        if matches_sin_cuotas:
            msg += f"\n\nPartidos sin cuotas ({len(matches_sin_cuotas)}):\n"
            msg += "\n".join(f"  • {m}" for m in matches_sin_cuotas[:10])
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    # ── Construir mensaje único — agrupado por fecha y liga ─────────────────
    BOGOTA_TZ = pytz.timezone("America/Bogota")
    now_str = datetime.now(BOGOTA_TZ).strftime("%d/%m %H:%M")
    DIAS_ES = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]

    new_vb_count  = sum(len(r["new_vb_lines"])  for r in results)
    seen_vb_count = sum(len(r["seen_vb_lines"]) for r in results)

    lines = [
        f"📊 <b>BetCol — {scope} | {now_str} COL</b>",
        f"<i>Dixon-Coles · {n_hist} históricos · {len(results)} partidos"
        + (f" · ✅ {new_vb_count} nuevas" if new_vb_count else "")
        + (f" · 🔁 {seen_vb_count} ya notificadas" if seen_vb_count else "") + "</i>",
    ]

    current_date_key = None
    current_league   = None
    all_new_vb_data  = []   # para guardar en DB al final

    for r in results:
        dt = r["match_date"]
        if hasattr(dt, "tzinfo") and dt.tzinfo:
            dt = dt.astimezone(BOGOTA_TZ)
        date_key     = dt.strftime("%Y-%m-%d")
        date_display = f"{DIAS_ES[dt.weekday()]} {dt.strftime('%d/%m')}"
        league       = r["league"]

        # Cabecera de fecha
        if date_key != current_date_key:
            lines += ["", f"━━ 📅 <b>{date_display}</b> ━━"]
            current_date_key = date_key
            current_league   = None

        # Cabecera de liga
        if league != current_league:
            lines.append(f"<b>{league}</b>")
            current_league = league

        lines.append(r["match_line"])

        if r["new_vb_lines"]:
            lines += r["new_vb_lines"]
            all_new_vb_data += r["new_vb_data"]
        elif r["seen_vb_lines"]:
            # No repetir detalle, solo indicar que ya fue notificado
            lines.append(f"  🔁 Value bet ya notificada — usa /hoy para ver detalle")
        else:
            lines.append(f"  mejor edge: {r['best_edge']*100:+.1f}%")

    # Resumen de ya notificadas (compacto al final)
    seen_matches = [r for r in results if r["seen_vb_lines"] and not r["new_vb_lines"]]
    if seen_matches:
        lines += ["", f"🔁 <b>Ya notificados anteriormente ({seen_vb_count} mercados):</b>"]
        for r in seen_matches:
            dt = r["match_date"]
            if hasattr(dt, "tzinfo") and dt.tzinfo:
                dt = dt.astimezone(BOGOTA_TZ)
            lines.append(f"  • {r['match_line'].split(chr(10))[0]} ({r['league']})")

    # Partidos sin cuotas
    if matches_sin_cuotas:
        sin_str = ", ".join(matches_sin_cuotas[:5])
        if len(matches_sin_cuotas) > 5:
            sin_str += f" (+{len(matches_sin_cuotas)-5} más)"
        lines += ["", f"⚠️ Sin cuotas: {sin_str}"]

    # ── Enviar en chunks de máx 3800 chars (límite Telegram ~4096) ──────────
    MAX_LEN = 3800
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

    for chunk in chunks:
        try:
            await update.message.reply_text(chunk, parse_mode="HTML")
        except Exception:
            plain = (chunk.replace("<b>", "").replace("</b>", "")
                         .replace("<i>", "").replace("</i>", ""))
            await update.message.reply_text(plain)

    # Guardar nuevas value bets en DB para no repetirlas en futuras llamadas
    if all_new_vb_data:
        _save_analizar_alerts(all_new_vb_data)
        log.info(f"[ANALIZAR] {len(all_new_vb_data)} nuevas value bets registradas en Alert table.")


def _save_analizar_alerts(vb_data: list):
    """Guarda predicciones + alertas para las value bets mostradas via /analizar."""
    from database.models import Prediction as PredModel, Alert as AlertModel
    try:
        with get_db() as db:
            for item in vb_data:
                # Upsert de Prediction (para obtener/crear el ID)
                existing = db.query(PredModel).filter(
                    PredModel.match_id == item["match_id"],
                    PredModel.market  == item["market"],
                ).first()
                if existing:
                    existing.model_probability = item["model_prob"]
                    existing.best_odds         = item["best_odds"]
                    existing.bookmaker         = item["bookmaker"]
                    existing.edge              = item["edge"]
                    existing.is_value_bet      = True
                    db.flush()
                    pred_id = existing.id
                else:
                    new_pred = PredModel(
                        match_id          = item["match_id"],
                        market            = item["market"],
                        model_probability = item["model_prob"],
                        best_odds         = item["best_odds"],
                        bookmaker         = item["bookmaker"],
                        edge              = item["edge"],
                        is_value_bet      = True,
                    )
                    db.add(new_pred)
                    db.flush()
                    pred_id = new_pred.id

                # Solo crear Alert si no existe ya
                already = db.query(AlertModel).filter(
                    AlertModel.prediction_id == pred_id
                ).first()
                if not already:
                    db.add(AlertModel(
                        prediction_id     = pred_id,
                        match_id          = item["match_id"],
                        message_text      = f"/analizar: {item['market']} edge={item['edge']*100:+.1f}%",
                    ))
    except Exception as e:
        log.error(f"[ANALIZAR] Error guardando alerts: {e}")


async def _check_bootstrap_ready(update: Update) -> bool:
    """Retorna True si el bot está listo. Si no, avisa al usuario y retorna False."""
    # IMPORTANTE: importar desde 'state', NO desde 'main'.
    # Cuando Python ejecuta `python main.py`, ese módulo es '__main__'.
    # Si importamos `from main import X`, Python carga main.py de NUEVO como
    # módulo separado, creando un Event distinto que nunca se activa.
    # 'state' es siempre el mismo módulo independientemente de cómo se invoque.
    from state import bootstrap_ready
    if not bootstrap_ready.is_set():
        await update.message.reply_text(
            "⏳ <b>El bot aún está iniciando...</b>\n\n"
            "Está descargando datos históricos y entrenando el modelo "
            "(tarda ~60 segundos la primera vez).\n\n"
            "Te avisaré con un ✅ cuando esté listo. Intenta de nuevo en un momento.",
            parse_mode="HTML",
        )
        return False
    return True


async def cmd_analizar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Analiza todos los partidos con cuotas disponibles (próximos 3 días)."""
    if not await _check_bootstrap_ready(update):
        return
    await _run_analysis(update, only_today=False)


async def cmd_analizar_hoy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Analiza solo los partidos de hoy."""
    if not await _check_bootstrap_ready(update):
        return
    await _run_analysis(update, only_today=True)


# ─── Gastos: handler de foto ──────────────────────────────────────────────────

async def handle_receipt_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe una foto, extrae datos del recibo y los guarda en Drive + Sheets + DB."""
    await update.message.reply_text(
        "Procesando recibo...",
        parse_mode="HTML",
    )

    # Descargar la foto en la mejor resolución disponible
    photo = update.message.photo[-1]
    tg_file = await photo.get_file()

    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tmp:
        tmp_path = tmp.name

    try:
        await tg_file.download_to_drive(tmp_path)

        # Análisis + conversión de moneda (bloqueante → correr en thread)
        from receipt.parser import process_receipt, format_receipt_message
        data = await asyncio.to_thread(process_receipt, tmp_path)

        drive_url = None
        sheets_ok = False

        # Subir a Google Drive si está configurado
        if GOOGLE_DRIVE_FOLDER_ID:
            try:
                from storage.drive import upload_receipt, build_filename
                import calendar

                filename = build_filename(data, tmp_path)
                year = data["date"][:4]
                month_num = int(data["date"][5:7])
                month_names = [
                    "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
                    "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
                ]
                month = month_names[month_num]
                drive_url = await asyncio.to_thread(
                    upload_receipt, tmp_path, filename, year, month
                )
            except Exception as e:
                log.error(f"Error subiendo a Drive: {e}")
                await update.message.reply_text(
                    f"Advertencia: no se pudo subir a Drive ({e}). El gasto se guardó localmente.",
                    parse_mode="HTML",
                )

        # Registrar en Google Sheets si está configurado
        if GOOGLE_SHEETS_ID:
            try:
                from storage.sheets import append_expense
                await asyncio.to_thread(append_expense, data, drive_url)
                sheets_ok = True
            except Exception as e:
                log.error(f"Error registrando en Sheets: {e}")

        # Guardar en DB local
        with get_db() as db:
            save_expense(db, data, drive_url, photo.file_id)

        # Responder con resumen
        from receipt.parser import format_receipt_message
        msg = format_receipt_message(data, drive_url)
        if sheets_ok:
            msg += "\n\nGuardado en Google Sheets"
        await update.message.reply_text(msg, parse_mode="HTML")

    except Exception as e:
        log.error(f"Error procesando recibo: {e}", exc_info=True)
        await update.message.reply_text(
            f"No pude procesar el recibo: <code>{e}</code>",
            parse_mode="HTML",
        )
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


async def cmd_gastos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Resumen de gastos del mes actual."""
    with get_db() as db:
        expenses = get_expenses_current_month(db)

    if not expenses:
        await update.message.reply_text(
            "Sin gastos registrados este mes.\nEnvíame una foto de un recibo para empezar.",
            parse_mode="HTML",
        )
        return

    summary = get_expenses_summary(expenses)

    cat_lines = "\n".join(
        f"  • {cat}: ${total:,.0f} COP"
        for cat, total in summary["by_category"].items()
    )

    recent = expenses[:5]
    recent_lines = "\n".join(
        f"  {e.date[5:]} {e.merchant} ${e.amount_cop:,.0f}"
        for e in recent
    )

    from datetime import datetime
    now = datetime.now()
    month_name = [
        "", "Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio",
        "Julio", "Agosto", "Septiembre", "Octubre", "Noviembre", "Diciembre"
    ][now.month]

    msg = (
        f"<b>Gastos {month_name} {now.year}</b>\n\n"
        f"Total: <b>${summary['total_cop']:,.0f} COP</b>\n"
        f"Transacciones: {summary['count']}\n\n"
        f"<b>Por categoría:</b>\n{cat_lines}\n\n"
        f"<b>Últimos registros:</b>\n{recent_lines}"
    )
    await update.message.reply_text(msg, parse_mode="HTML")


async def cmd_gastos_semana(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Resumen de gastos de los últimos 7 días."""
    with get_db() as db:
        expenses = get_expenses_last_days(db, days=7)

    if not expenses:
        await update.message.reply_text(
            "Sin gastos en los últimos 7 días.",
            parse_mode="HTML",
        )
        return

    summary = get_expenses_summary(expenses)
    cat_lines = "\n".join(
        f"  • {cat}: ${total:,.0f} COP"
        for cat, total in summary["by_category"].items()
    )
    expense_lines = "\n".join(
        f"  {e.date[5:]} {e.merchant} ${e.amount_cop:,.0f}"
        for e in expenses
    )

    msg = (
        f"<b>Gastos ultimos 7 dias</b>\n\n"
        f"Total: <b>${summary['total_cop']:,.0f} COP</b>\n"
        f"Transacciones: {summary['count']}\n\n"
        f"<b>Por categoría:</b>\n{cat_lines}\n\n"
        f"<b>Detalle:</b>\n{expense_lines}"
    )
    await update.message.reply_text(msg, parse_mode="HTML")


def build_application() -> Application:
    """Construye y configura la aplicación de Telegram."""
    app = Application.builder().token(TELEGRAM_TOKEN).build()

    # Comandos simples
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("hoy", cmd_hoy))
    app.add_handler(CommandHandler("analizar", cmd_analizar))
    app.add_handler(CommandHandler("analizar_hoy", cmd_analizar_hoy))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("roi", cmd_roi))
    app.add_handler(CommandHandler("diagnostico", cmd_diagnostico))

    # Gastos: fotos y comandos
    app.add_handler(MessageHandler(filters.PHOTO, handle_receipt_photo))
    app.add_handler(CommandHandler("gastos", cmd_gastos))
    app.add_handler(CommandHandler("gastos_semana", cmd_gastos_semana))

    # Conversación: registrar apuesta
    registrar_conv = ConversationHandler(
        entry_points=[CommandHandler("registrar", cmd_registrar)],
        states={
            REGISTRAR_PREDICTION: [MessageHandler(filters.TEXT & ~filters.COMMAND, registrar_prediction)],
            REGISTRAR_MONTO: [MessageHandler(filters.TEXT & ~filters.COMMAND, registrar_monto)],
            REGISTRAR_CUOTA: [MessageHandler(filters.TEXT & ~filters.COMMAND, registrar_cuota)],
            REGISTRAR_BOOKMAKER: [MessageHandler(filters.TEXT & ~filters.COMMAND, registrar_bookmaker)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(registrar_conv)

    # Conversación: registrar resultado
    resultado_conv = ConversationHandler(
        entry_points=[CommandHandler("resultado", cmd_resultado)],
        states={
            RESULTADO_BET: [MessageHandler(filters.TEXT & ~filters.COMMAND, resultado_bet)],
            RESULTADO_VALOR: [MessageHandler(filters.TEXT & ~filters.COMMAND, resultado_valor)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(resultado_conv)

    # Conversación: bankroll
    bankroll_conv = ConversationHandler(
        entry_points=[CommandHandler("bankroll", cmd_bankroll)],
        states={
            BANKROLL_VALOR: [MessageHandler(filters.TEXT & ~filters.COMMAND, bankroll_valor)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    app.add_handler(bankroll_conv)

    return app
