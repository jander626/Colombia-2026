from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, ConversationHandler, MessageHandler, filters
from database.db import get_db
from database.models import UserBet, Prediction, Match
from database.queries import get_todays_value_bets, get_roi_stats, get_roi_by_league
from bot.alerts import format_value_bet_alert, MARKET_NAMES
from config import DEFAULT_BANKROLL, TELEGRAM_TOKEN
from utils.logger import log

# Estados para ConversationHandler
REGISTRAR_PREDICTION, REGISTRAR_MONTO, REGISTRAR_CUOTA, REGISTRAR_BOOKMAKER = range(4)
RESULTADO_BET, RESULTADO_VALOR = range(4, 6)
BANKROLL_VALOR = 6
GUARDAR_TEXTO, GUARDAR_CONFIRMAR = range(7, 9)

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
        "Siempre verificás la cuota en Betplay/Wplay antes de apostar.\n\n"
        "<b>📊 Análisis:</b>\n"
        "/analizar — Value bets próximos 3 días\n"
        "/analizar_hoy — Value bets solo de hoy\n"
        "/hoy — Value bets guardadas hoy (rápido, sin recalcular)\n"
        "/buscar Arsenal — Partidos próximos de un equipo\n"
        "/proximos — Todos los partidos en agenda (7 días)\n\n"
        "<b>📈 Seguimiento:</b>\n"
        "/stats — Estadísticas generales de tus apuestas\n"
        "/roi — ROI detallado por liga\n"
        "/apuestas — Historial de apuestas registradas\n"
        "/registrar — Registrar una apuesta realizada\n"
        "/resultado — Registrar resultado de una apuesta\n"
        "/bankroll — Configurar tu bankroll\n\n"
        "<b>⚙️ Sistema:</b>\n"
        "/api — Requests restantes de Odds API\n"
        "/forzar — Fuerza predicciones + alertas ahora\n"
        "/diagnostico — Estado completo del sistema\n\n"
        "📊 Mercados: Over/Under 2.5 | BTTS | 1X2\n"
        "⚽ Ligas: Premier, La Liga, Serie A, Bundesliga, Ligue 1 + más"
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
        next_matches_raw = get_upcoming_matches(db, days_ahead=7)[:10]

        # Total scheduled en DB (sin límite de fecha) para diagnóstico
        total_sched_all = db.query(Match).filter(Match.status == "scheduled").count()

        best_pred_raw = db.query(Prediction).order_by(Prediction.edge.desc()).first()

        # Serializar objetos ORM antes de cerrar la sesión
        next_matches_data = [
            {
                "match_date": m.match_date,
                "home_team": m.home_team,
                "away_team": m.away_team,
                "league": m.league,
                "has_odds": db.query(Odds).filter(Odds.match_id == m.id).first() is not None,
            }
            for m in next_matches_raw
        ]
        best_pred_data = (
            {
                "market": best_pred_raw.market,
                "best_odds": best_pred_raw.best_odds,
                "edge": best_pred_raw.edge,
                "bookmaker": best_pred_raw.bookmaker,
            }
            if best_pred_raw else None
        )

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

    if next_matches_data:
        lines.append("")
        lines.append("<b>Próximos partidos en DB:</b>")
        for m in next_matches_data:
            mdate = m["match_date"]
            if mdate.tzinfo:
                mdate = mdate.astimezone(BOGOTA_TZ)
            else:
                mdate = pytz.utc.localize(mdate).astimezone(BOGOTA_TZ)
            has_odds = "📊" if m["has_odds"] else "❌"
            lines.append(f"  {has_odds} {mdate.strftime('%d/%m %H:%M')} COL — {m['home_team']} vs {m['away_team']} ({m['league']})")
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

    if best_pred_data:
        lines.append(
            f"  {best_pred_data['market']} @ {best_pred_data['best_odds']:.2f} → "
            f"edge={best_pred_data['edge']*100:+.1f}% ({best_pred_data['bookmaker']})"
        )
    else:
        lines.append("  Sin predicciones generadas aún")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_hoy(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _check_bootstrap_ready(update):
        return
    user_id = update.effective_user.id
    bankroll = get_bankroll(user_id)

    from bot.alerts import format_bets_consolidated
    with get_db() as db:
        value_bets = get_todays_value_bets(db)

        if not value_bets:
            await update.message.reply_text(
                "📭 <b>Sin value bets hoy</b>\n\nNo se detectaron oportunidades con edge ≥ 5% para hoy.",
                parse_mode="HTML",
            )
            return

        msg = format_bets_consolidated(value_bets, bankroll)

    MAX_LEN = 3800
    if len(msg) <= MAX_LEN:
        await update.message.reply_text(msg, parse_mode="HTML")
    else:
        lines = msg.split("\n")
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
            await update.message.reply_text(chunk, parse_mode="HTML")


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
    import pytz
    from database.queries import get_upcoming_value_bets
    BOGOTA_TZ = pytz.timezone("America/Bogota")

    try:
        with get_db() as db:
            value_bets = get_upcoming_value_bets(db, days_ahead=3)

            if not value_bets:
                await update.message.reply_text(
                    "📭 <b>Sin value bets activas en los próximos 3 días.</b>\n\n"
                    "Usa /analizar para recalcular las predicciones primero.",
                    parse_mode="HTML",
                )
                return ConversationHandler.END

            MAX_SHOW = 20
            total = len(value_bets)
            shown = value_bets[:MAX_SHOW]

            lines = [f"<b>Selecciona la apuesta que realizaste:</b> (mostrando {len(shown)} de {total})\n"]
            bets_list = []
            for i, (pred, match) in enumerate(shown, 1):
                mdate = match.match_date
                if mdate.tzinfo:
                    mdate_col = mdate.astimezone(BOGOTA_TZ)
                else:
                    mdate_col = pytz.utc.localize(mdate).astimezone(BOGOTA_TZ)
                date_str = mdate_col.strftime("%d/%m %H:%M")
                market = MARKET_NAMES.get(pred.market, pred.market)
                lines.append(
                    f"<b>{i}.</b> {match.home_team} vs {match.away_team}\n"
                    f"   📅 {date_str} COL · {market} @ {pred.best_odds:.2f} · edge +{pred.edge*100:.1f}%"
                )
                bets_list.append(pred.id)

            if total > MAX_SHOW:
                lines.append(f"\n⚠️ <i>Hay {total - MAX_SHOW} apuestas más. Si la tuya no aparece, usa /buscar &lt;equipo&gt;</i>")
    except Exception as e:
        await update.message.reply_text(f"❌ Error consultando apuestas: <code>{e}</code>", parse_mode="HTML")
        return ConversationHandler.END

    context.user_data["bets_list"] = bets_list
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")
    await update.message.reply_text("Escribe el <b>número</b> de la apuesta:")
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
            seen_vb_data  = []   # datos de value bets ya notificadas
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
                vb_entry = {
                    "match_id": match["id"],
                    "market": model_key,
                    "model_prob": mp,
                    "best_odds": best,
                    "bookmaker": bm,
                    "edge": edge,
                }
                if edge >= MIN_EDGE:
                    if model_key in notified:
                        seen_vb_lines.append(line + " ✅ (ya notificado)")
                        seen_vb_data.append(vb_entry)
                    else:
                        new_vb_lines.append(line + " ✅ NUEVO")
                        new_vb_data.append(vb_entry)
                elif edge >= 0:
                    other_lines.append(line + " 🟡")
                else:
                    other_lines.append(line)

            match_date_col = match["match_date"]
            if match_date_col.tzinfo:
                match_date_col = match_date_col.astimezone(BOGOTA_TZ)
            else:
                match_date_col = pytz.utc.localize(match_date_col).astimezone(BOGOTA_TZ)
            time_str = match_date_col.strftime("%H:%M")

            hw = pred.get("home_win", 0)
            dr = pred.get("draw", 0)
            aw = pred.get("away_win", 0)
            results.append({
                "match_id":   match["id"],
                "home_team":  match["home_team"],
                "away_team":  match["away_team"],
                "match_line": (
                    f"⚽ <b>{match['home_team']} vs {match['away_team']}</b> — {time_str} COL\n"
                    f"xG {pred['home_expected_goals']:.2f}–{pred['away_expected_goals']:.2f}"
                    f" | 1X2: {hw*100:.0f}%/{dr*100:.0f}%/{aw*100:.0f}%"
                ),
                "new_vb_lines":  new_vb_lines,
                "seen_vb_lines": seen_vb_lines,
                "other_lines":   other_lines,
                "new_vb_data":   new_vb_data,
                "seen_vb_data":  seen_vb_data,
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

    # ── Construir y enviar mensaje único usando format_bets_consolidated ──────
    from bot.alerts import format_bets_consolidated, format_odds_api_footer, _send_chunks
    from database.models import Prediction as PredModel, Match as MatchModel

    # 1. Separar nuevas vs ya notificadas y construir seen_markets_set
    all_new_vb_data = []
    seen_markets_set = set()
    all_vb_raw = []  # (match_id, market, is_seen)

    for r in results:
        match_id = r["match_id"]
        for vb in r.get("new_vb_data", []):
            all_new_vb_data.append(vb)
            all_vb_raw.append((match_id, vb["market"]))
        for vb in r.get("seen_vb_data", []):
            seen_markets_set.add(f"{match_id}:{vb['market']}")
            all_vb_raw.append((match_id, vb["market"]))

    # 2. Guardar nuevas en DB PRIMERO (para que existan cuando consultemos ORM)
    if all_new_vb_data:
        _save_analizar_alerts(all_new_vb_data)
        log.info(f"[ANALIZAR] {len(all_new_vb_data)} nuevas value bets registradas en Alert table.")

    # 3. Si no hay ninguna value bet, informar y salir
    if not all_vb_raw:
        scope_str = "hoy" if only_today else "los próximos 3 días"
        best_lines = []
        for r in results[:5]:
            best_lines.append(f"  • {r['home_team']} vs {r['away_team']}: mejor edge {r['best_edge']*100:+.1f}%")
        msg = (
            f"📭 <b>Sin value bets</b> (edge ≥ {min_edge*100:.0f}%) para {scope_str}.\n\n"
            + ("\n".join(best_lines) if best_lines else "")
        )
        await update.message.reply_text(msg, parse_mode="HTML")
        return

    # 4. Consultar ORM objects y formatear DENTRO de la sesión (evita DetachedInstanceError)
    bankroll = get_bankroll(update.effective_user.id)
    msg = None
    with get_db() as db:
        all_vb_pairs = []
        for match_id, market in all_vb_raw:
            pred = db.query(PredModel).filter(
                PredModel.match_id == match_id,
                PredModel.market == market,
            ).first()
            match_obj = db.query(MatchModel).filter(MatchModel.id == match_id).first()
            if pred and match_obj:
                all_vb_pairs.append((pred, match_obj))

        if all_vb_pairs:
            msg = format_bets_consolidated(all_vb_pairs, bankroll, seen_markets=seen_markets_set)
            msg += format_odds_api_footer()

    # 5. Enviar mensaje
    if not msg:
        await update.message.reply_text(
            f"📭 <b>Sin value bets</b> guardadas en DB para {('hoy' if only_today else 'los próximos 3 días')}.\n"
            "Intenta /forzar para recalcular predicciones.",
            parse_mode="HTML",
        )
        return

    MAX_LEN = 3800
    if len(msg) <= MAX_LEN:
        await update.message.reply_text(msg, parse_mode="HTML")
    else:
        lines = msg.split("\n")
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
            await update.message.reply_text(chunk, parse_mode="HTML")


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
                # Convertir np.float64 → float nativo (PostgreSQL no acepta tipos NumPy)
                model_prob = float(item["model_prob"])
                best_odds  = float(item["best_odds"])
                edge       = float(item["edge"])

                if existing:
                    existing.model_probability = model_prob
                    existing.best_odds         = best_odds
                    existing.bookmaker         = item["bookmaker"]
                    existing.edge              = edge
                    existing.is_value_bet      = True
                    db.flush()
                    pred_id = existing.id
                else:
                    new_pred = PredModel(
                        match_id          = item["match_id"],
                        market            = item["market"],
                        model_probability = model_prob,
                        best_odds         = best_odds,
                        bookmaker         = item["bookmaker"],
                        edge              = edge,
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


async def cmd_api(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra el estado actual de la Odds API: requests restantes, última descarga."""
    import state
    import pytz
    from datetime import datetime
    from config import ODDS_API_KEY_INDEX

    BOGOTA_TZ = pytz.timezone("America/Bogota")
    remaining = state.odds_api_remaining
    consumed  = state.odds_api_last_consumed
    last_ts   = state.odds_api_last_fetch_utc

    if remaining is None:
        await update.message.reply_text(
            "📡 <b>Odds API</b>\n\n"
            "No hay datos de requests todavía.\n"
            "Se actualizará en el próximo fetch (8 AM COL) o al reiniciar el bot.",
            parse_mode="HTML",
        )
        return

    if remaining <= 50:
        icon = "🚨"
        status = f"<b>CRÍTICO — solo {remaining} requests restantes</b>"
    elif remaining <= 100:
        icon = "⚠️"
        status = f"<b>BAJO — {remaining} requests restantes</b>"
    else:
        icon = "✅"
        status = f"<b>{remaining} requests restantes</b>"

    key_label = f"Key #{ODDS_API_KEY_INDEX}" if ODDS_API_KEY_INDEX > 0 else "Key configurada"

    lines = [
        f"📡 <b>Odds API — Estado</b>\n",
        f"{icon} {status}",
        f"🔑 {key_label}",
    ]

    if consumed is not None:
        lines.append(f"📉 Consumidos último ciclo: {consumed}")

    if last_ts is not None:
        last_dt = datetime.utcfromtimestamp(last_ts)
        last_col = pytz.utc.localize(last_dt).astimezone(BOGOTA_TZ)
        lines.append(f"🕐 Última descarga: {last_col.strftime('%d/%m %H:%M')} COL")

        # Próxima descarga automática (8 AM siguiente día si ya pasó hoy)
        now_col = datetime.now(BOGOTA_TZ)
        next_fetch = now_col.replace(hour=8, minute=0, second=0, microsecond=0)
        if now_col >= next_fetch:
            from datetime import timedelta
            next_fetch += timedelta(days=1)
        lines.append(f"⏭️ Próxima descarga: {next_fetch.strftime('%d/%m %H:%M')} COL")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_buscar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Busca partidos próximos de un equipo. Uso: /buscar Arsenal"""
    if not context.args:
        await update.message.reply_text(
            "Uso: <b>/buscar nombre_equipo</b>\nEj: /buscar Arsenal",
            parse_mode="HTML",
        )
        return

    import pytz
    from datetime import datetime, timezone, timedelta
    from sqlalchemy import or_
    from database.models import Match, Prediction

    query = " ".join(context.args)
    BOGOTA_TZ = pytz.timezone("America/Bogota")

    with get_db() as db:
        now = datetime.now(timezone.utc)
        matches = (
            db.query(Match)
            .filter(
                Match.status == "scheduled",
                Match.match_date >= now,
                Match.match_date <= now + timedelta(days=14),
                or_(
                    Match.home_team.ilike(f"%{query}%"),
                    Match.away_team.ilike(f"%{query}%"),
                ),
            )
            .order_by(Match.match_date)
            .limit(8)
            .all()
        )

        if not matches:
            await update.message.reply_text(
                f"🔍 No encontré partidos próximos para <b>{query}</b> en los próximos 14 días.",
                parse_mode="HTML",
            )
            return

        lines = [f"🔍 <b>Partidos de '{query}'</b>\n"]

        for m in matches:
            mdate = m.match_date
            if mdate.tzinfo:
                mdate_col = mdate.astimezone(BOGOTA_TZ)
            else:
                mdate_col = pytz.utc.localize(mdate).astimezone(BOGOTA_TZ)

            date_str = mdate_col.strftime("%a %d/%m %H:%M")

            # Predicciones guardadas para este partido
            preds = (
                db.query(Prediction)
                .filter(Prediction.match_id == m.id, Prediction.is_value_bet == True)
                .order_by(Prediction.edge.desc())
                .all()
            )

            lines.append(f"⚽ <b>{m.home_team} vs {m.away_team}</b>")
            lines.append(f"   📅 {date_str} COL — {m.league}")

            if preds:
                from bot.alerts import MARKET_SHORT
                for p in preds:
                    mk = MARKET_SHORT.get(p.market, p.market)
                    icon = "✅" if p.edge >= 0.08 else "🟡"
                    lines.append(
                        f"   {icon} {mk}: mod={p.model_probability*100:.0f}%"
                        f" cuota={p.best_odds:.2f} edge=+{p.edge*100:.1f}%"
                    )
            else:
                lines.append("   📊 Sin value bets detectadas aún")
            lines.append("")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_apuestas(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra el historial de apuestas registradas (últimas 10)."""
    import pytz
    from database.models import UserBet, Match, Prediction

    BOGOTA_TZ = pytz.timezone("America/Bogota")

    with get_db() as db:
        bets = (
            db.query(UserBet)
            .order_by(UserBet.created_at.desc())
            .limit(15)
            .all()
        )

        if not bets:
            await update.message.reply_text(
                "📋 No tienes apuestas registradas aún.\nUsa /registrar para añadir una.",
                parse_mode="HTML",
            )
            return

        pending = [b for b in bets if b.result == "pending"]
        closed  = [b for b in bets if b.result != "pending"]

        lines = ["📋 <b>Mis Apuestas</b>\n"]

        if pending:
            lines.append("<b>⏳ Pendientes:</b>")
            for b in pending:
                match = db.query(Match).filter(Match.id == b.match_id).first()
                pred  = db.query(Prediction).filter(Prediction.id == b.prediction_id).first()
                match_str = f"{match.home_team} vs {match.away_team}" if match else "Partido desconocido"
                market_str = pred.market if pred else "—"
                lines.append(
                    f"  • {match_str}\n"
                    f"    {market_str} @ {b.odds_taken:.2f} — ${b.stake_amount:,.0f} COP ({b.bookmaker})"
                )
            lines.append("")

        if closed:
            total_pl = sum(b.profit_loss or 0 for b in closed)
            wins   = sum(1 for b in closed if b.result == "win")
            losses = sum(1 for b in closed if b.result == "loss")
            pl_icon = "🟢" if total_pl >= 0 else "🔴"

            lines.append(f"<b>📊 Últimas {len(closed)} cerradas:</b>")
            for b in closed[:8]:
                match = db.query(Match).filter(Match.id == b.match_id).first()
                match_str = f"{match.home_team} vs {match.away_team}" if match else "Partido desconocido"
                if b.result == "win":
                    res_str = f"✅ WIN +${b.profit_loss:,.0f}"
                elif b.result == "loss":
                    res_str = f"❌ LOSS -${b.stake_amount:,.0f}"
                else:
                    res_str = "↩️ VOID"
                lines.append(f"  • {match_str} — {res_str}")

            lines += [
                "",
                f"{pl_icon} <b>Balance: ${total_pl:+,.0f} COP</b> "
                f"({wins}W / {losses}L)",
            ]

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_proximos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Lista todos los partidos en agenda los próximos 7 días con su estado de cuotas."""
    import pytz
    from datetime import datetime, timezone, timedelta
    from database.models import Match, Odds, Prediction

    BOGOTA_TZ = pytz.timezone("America/Bogota")
    DIAS_ES = {0: "Lun", 1: "Mar", 2: "Mié", 3: "Jue",
               4: "Vie", 5: "Sáb", 6: "Dom"}

    with get_db() as db:
        now = datetime.now(timezone.utc)
        matches = (
            db.query(Match)
            .filter(
                Match.status == "scheduled",
                Match.match_date >= now,
                Match.match_date <= now + timedelta(days=7),
            )
            .order_by(Match.match_date)
            .all()
        )

        if not matches:
            await update.message.reply_text(
                "📭 No hay partidos en agenda para los próximos 7 días.\n"
                "Usa /diagnostico para más detalles.",
                parse_mode="HTML",
            )
            return

        lines = [f"📅 <b>Próximos 7 días — {len(matches)} partidos</b>\n"]
        current_date = None

        for m in matches:
            mdate = m.match_date
            if mdate.tzinfo:
                mdate_col = mdate.astimezone(BOGOTA_TZ)
            else:
                mdate_col = pytz.utc.localize(mdate).astimezone(BOGOTA_TZ)

            date_key = mdate_col.strftime("%Y-%m-%d")
            if date_key != current_date:
                label = f"{DIAS_ES[mdate_col.weekday()]} {mdate_col.strftime('%d/%m')}"
                lines.append(f"\n━ <b>{label}</b>")
                current_date = date_key

            has_odds = db.query(Odds).filter(Odds.match_id == m.id).first() is not None
            vb = (
                db.query(Prediction)
                .filter(Prediction.match_id == m.id, Prediction.is_value_bet == True)
                .order_by(Prediction.edge.desc())
                .first()
            )

            odds_icon = "📊" if has_odds else "❌"
            vb_str = f" 🎯+{vb.edge*100:.0f}%" if vb else ""
            lines.append(
                f"  {odds_icon} {mdate_col.strftime('%H:%M')} "
                f"{m.home_team} vs {m.away_team}{vb_str}"
            )

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


# ── /guardar — Flujo manual: usuario pega análisis del Proyecto Claude ──

async def cmd_guardar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Inicia el flujo: espera que el usuario pegue el análisis."""
    await update.message.reply_text(
        "📋 <b>Pega el análisis completo</b> que te dio tu Proyecto Claude.\n\n"
        "Incluye la tabla resumen y/o el ranking final con ★.\n"
        "Envía /cancel para cancelar.",
        parse_mode="HTML",
    )
    return GUARDAR_TEXTO


async def guardar_texto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Recibe el texto pegado, lo parsea y muestra preview para confirmar."""
    from bot.parser import parse_analysis, enrich_from_db
    from database.models import FundamentalBet
    from datetime import timezone

    text = update.message.text

    # Parsear
    bets = parse_analysis(text)

    if not bets:
        await update.message.reply_text(
            "⚠️ No encontré apuestas ★★★★+ en el texto.\n\n"
            "Asegúrate de pegar el análisis completo con la tabla resumen y/o el ranking.\n"
            "Intenta de nuevo o /cancel para salir.",
            parse_mode="HTML",
        )
        return GUARDAR_TEXTO

    # Enriquecer con datos de DB
    with get_db() as db:
        bets = enrich_from_db(bets, db)

    # Guardar en contexto para confirmar
    context.user_data["guardar_bets"] = bets

    # Preview
    import pytz
    BOGOTA_TZ = pytz.timezone("America/Bogota")
    lines = [f"✅ Encontré <b>{len(bets)}</b> apuesta(s) ★★★★+:\n"]

    for b in bets:
        stars_str = "★" * b["stars"]
        cuota_str = f"@ {b['cuota']:.2f}" if b.get("cuota") else "@ —"
        edge_str = f"edge {b['edge']*100:+.1f}%" if b.get("edge") else ""
        stake_str = f"stake {b['stake_rec']}" if b.get("stake_rec") else ""
        linked = "🔗" if b.get("match_id") else "❓"

        date_str = ""
        if b.get("match_date"):
            mdate = b["match_date"]
            if mdate.tzinfo:
                mdate_col = mdate.astimezone(BOGOTA_TZ)
            else:
                import pytz as _tz
                mdate_col = _tz.utc.localize(mdate).astimezone(BOGOTA_TZ)
            date_str = f" · {mdate_col.strftime('%d/%m %H:%M')}"
        elif b.get("fecha_str"):
            date_str = f" · {b['fecha_str']}"

        lines.append(
            f"{linked} {stars_str} <b>{b['home_team']} vs {b['away_team']}</b>{date_str}\n"
            f"  {b.get('market_label', b.get('market', '—'))} {cuota_str} {edge_str}\n"
            f"  {stake_str}"
        )

    not_linked = sum(1 for b in bets if not b.get("match_id"))
    if not_linked:
        lines.append(
            f"\n❓ <i>{not_linked} apuesta(s) no encontrada(s) en DB "
            f"(se guardan igual, sin auto-resolver resultado).</i>"
        )

    lines.append("\n¿Guardar? Responde <b>sí</b> o <b>no</b>")
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")
    return GUARDAR_CONFIRMAR


async def guardar_confirmar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Guarda en DB si el usuario confirma."""
    respuesta = update.message.text.strip().lower()

    if respuesta not in ("sí", "si", "s", "yes", "y"):
        await update.message.reply_text("❌ Cancelado. Los datos no fueron guardados.")
        context.user_data.pop("guardar_bets", None)
        return ConversationHandler.END

    bets = context.user_data.pop("guardar_bets", [])
    if not bets:
        await update.message.reply_text("❌ No hay datos para guardar.")
        return ConversationHandler.END

    from database.models import FundamentalBet, Match
    from data.results_updater import _resolve_market
    from datetime import datetime, timezone, timedelta
    import pytz as _tz

    nuevas = 0
    actualizadas = 0
    resueltas_ahora = 0

    with get_db() as db:
        today_utc = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        for b in bets:
            match_date = b.get("match_date")
            if match_date and match_date.tzinfo:
                match_date_utc = match_date.astimezone(timezone.utc)
            elif match_date:
                match_date_utc = _tz.utc.localize(match_date)
            else:
                match_date_utc = datetime.now(timezone.utc)

            # ── Upsert: buscar si ya existe esta apuesta (mismo partido+mercado+día) ──
            existing = (
                db.query(FundamentalBet)
                .filter(
                    FundamentalBet.home_team == b["home_team"],
                    FundamentalBet.away_team == b["away_team"],
                    FundamentalBet.market == b.get("market", ""),
                    FundamentalBet.analysis_date >= today_utc,
                )
                .first()
            )

            if existing:
                # Actualizar datos sin tocar el resultado si ya se resolvió
                existing.stars = b["stars"]
                existing.cuota = float(b["cuota"]) if b.get("cuota") else existing.cuota
                existing.edge = float(b["edge"]) if b.get("edge") else existing.edge
                existing.prob_modelo = float(b["prob_modelo"]) if b.get("prob_modelo") else existing.prob_modelo
                existing.contexto_clave = b.get("contexto_clave") or existing.contexto_clave
                existing.stake_rec = b.get("stake_rec") or existing.stake_rec
                fb = existing
                actualizadas += 1
            else:
                fb = FundamentalBet(
                    match_id=b.get("match_id"),
                    prediction_id=b.get("prediction_id"),
                    match_date=match_date_utc,
                    home_team=b["home_team"],
                    away_team=b["away_team"],
                    league=b.get("league", ""),
                    market=b.get("market", ""),
                    market_label=b.get("market_label", ""),
                    cuota=float(b["cuota"]) if b.get("cuota") else None,
                    edge=float(b["edge"]) if b.get("edge") else None,
                    prob_modelo=float(b["prob_modelo"]) if b.get("prob_modelo") else None,
                    stars=b["stars"],
                    stake_rec=b.get("stake_rec", ""),
                    contexto_clave=b.get("contexto_clave", ""),
                    resultado="pending",
                )
                db.add(fb)
                db.flush()   # para obtener fb.match_id si es nuevo
                nuevas += 1

            # ── Auto-resolver si el partido ya terminó ──
            if fb.resultado == "pending" and fb.match_id:
                match_row = db.query(Match).filter(Match.id == fb.match_id).first()
                if (
                    match_row
                    and match_row.status == "finished"
                    and match_row.home_goals is not None
                    and match_row.away_goals is not None
                ):
                    won = _resolve_market(fb.market, match_row.home_goals, match_row.away_goals)
                    if won is not None:
                        fb.resultado = "win" if won else "loss"
                        fb.profit_loss = round(fb.cuota - 1, 4) if won else -1.0
                        resueltas_ahora += 1

    # Construir mensaje de respuesta
    partes = []
    if nuevas:
        partes.append(f"🆕 {nuevas} nueva(s)")
    if actualizadas:
        partes.append(f"🔄 {actualizadas} actualizada(s)")
    resumen = " | ".join(partes) if partes else f"{len(bets)} apuesta(s)"

    extra = ""
    if resueltas_ahora:
        extra = f"\n⚡ {resueltas_ahora} resultado(s) resueltos automáticamente (partido ya terminado)."

    await update.message.reply_text(
        f"✅ <b>Guardado: {resumen}</b>{extra}\n\n"
        "Usa /noticias para verlas y /stats_bot para las estadísticas.\n"
        "Los resultados pendientes se resolverán cuando terminen los partidos.",
        parse_mode="HTML",
    )
    return ConversationHandler.END


async def cmd_noticias(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Muestra el último análisis fundamental guardado."""
    import pytz
    from database.models import FundamentalBet
    from datetime import datetime, timezone, timedelta
    BOGOTA_TZ = pytz.timezone("America/Bogota")

    with get_db() as db:
        today_utc = datetime.now(timezone.utc) - timedelta(hours=24)
        bets = (
            db.query(FundamentalBet)
            .filter(
                FundamentalBet.analysis_date >= today_utc,
                FundamentalBet.stars >= 4,
            )
            .order_by(FundamentalBet.stars.desc(), FundamentalBet.edge.desc())
            .all()
        )

        if not bets:
            await update.message.reply_text(
                "📭 <b>Sin análisis reciente.</b>\n\nUsa /analisis para ejecutarlo ahora.",
                parse_mode="HTML",
            )
            return

        lines = ["🔍 <b>Último Análisis Fundamental</b>\n"]
        for fb in bets:
            stars_str = "★" * fb.stars
            mdate = fb.match_date
            if mdate.tzinfo:
                mdate_col = mdate.astimezone(BOGOTA_TZ)
            else:
                mdate_col = pytz.utc.localize(mdate).astimezone(BOGOTA_TZ)
            date_str = mdate_col.strftime("%d/%m %H:%M")
            resultado_str = {"win": "✅ WIN", "loss": "❌ LOSS", "pending": "⏳"}.get(fb.resultado, "⏳")
            lines.append(
                f"\n{stars_str} <b>{fb.home_team} vs {fb.away_team}</b> — {date_str}\n"
                f"  {fb.market_label} @ {fb.cuota:.2f} · edge {fb.edge*100:+.1f}%\n"
                f"  📝 {fb.contexto_clave}\n"
                f"  stake {fb.stake_rec} · {resultado_str}"
            )

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_stats_bot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Stats automáticas basadas en el análisis fundamental (★★★★+)."""
    from database.models import FundamentalBet
    from datetime import datetime, timezone

    with get_db() as db:
        bets = (
            db.query(FundamentalBet)
            .filter(FundamentalBet.stars >= 4)
            .all()
        )

        if not bets:
            await update.message.reply_text(
                "📊 <b>Sin datos de análisis fundamental aún.</b>\n\nEl análisis corre automáticamente cada día a las 9:15 COL.\nO usa /analisis para ejecutarlo ahora.",
                parse_mode="HTML",
            )
            return

        total = len(bets)
        terminadas = [b for b in bets if b.resultado in ("win", "loss")]
        pendientes = [b for b in bets if b.resultado == "pending"]
        wins = [b for b in terminadas if b.resultado == "win"]
        losses = [b for b in terminadas if b.resultado == "loss"]

        if terminadas:
            win_rate = len(wins) / len(terminadas) * 100
            total_pl = sum(b.profit_loss or 0 for b in terminadas)
            roi = (total_pl / len(terminadas)) * 100
        else:
            win_rate = 0
            total_pl = 0
            roi = 0

        emoji_roi = "🟢" if roi >= 0 else "🔴"

        # Stats por estrellas
        stars5 = [b for b in terminadas if b.stars == 5]
        stars4 = [b for b in terminadas if b.stars == 4]

        lines = [
            "📊 <b>Stats Análisis Fundamental (★★★★+)</b>\n",
            f"Total recomendadas: <b>{total}</b>",
            f"✅ Terminadas: {len(terminadas)} | ⏳ Pendientes: {len(pendientes)}",
        ]

        if terminadas:
            lines += [
                f"\n<b>Resultados:</b>",
                f"  ✅ Ganadas: {len(wins)} | ❌ Perdidas: {len(losses)}",
                f"  Win rate: <b>{win_rate:.1f}%</b>",
                f"  {emoji_roi} ROI: <b>{roi:+.1f}%</b> (flat stake 1u)",
                f"  P/L total: <b>{total_pl:+.2f}u</b>",
            ]

            if stars5:
                s5_wins = sum(1 for b in stars5 if b.resultado == "win")
                s5_roi = (sum(b.profit_loss or 0 for b in stars5) / len(stars5)) * 100
                lines.append(f"\n★★★★★ ({len(stars5)} apuestas): {s5_wins}W/{len(stars5)-s5_wins}L · ROI {s5_roi:+.1f}%")

            if stars4:
                s4_wins = sum(1 for b in stars4 if b.resultado == "win")
                s4_roi = (sum(b.profit_loss or 0 for b in stars4) / len(stars4)) * 100
                lines.append(f"★★★★ ({len(stars4)} apuestas): {s4_wins}W/{len(stars4)-s4_wins}L · ROI {s4_roi:+.1f}%")

    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def cmd_analisis(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Fuerza el análisis fundamental ahora."""
    await update.message.reply_text(
        "🔍 Ejecutando análisis fundamental...\n"
        "Esto puede tomar 30-60 segundos.",
        parse_mode="HTML",
    )
    try:
        import asyncio
        from bot.fundamental_analysis import run_fundamental_analysis
        saved = await asyncio.to_thread(run_fundamental_analysis)
        if saved == 0:
            await update.message.reply_text(
                "⚠️ No se encontraron apuestas recomendadas (★★★★+).\n"
                "Revisa /noticias para ver el análisis completo.",
                parse_mode="HTML",
            )
        else:
            await update.message.reply_text(
                f"✅ Análisis completado. <b>{saved}</b> apuesta(s) recomendada(s) guardadas.\n"
                f"Usa /noticias para verlas.",
                parse_mode="HTML",
            )
    except Exception as e:
        await update.message.reply_text(
            f"❌ Error en el análisis: <code>{e}</code>",
            parse_mode="HTML",
        )


async def cmd_forzar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Fuerza la ejecución de predicciones y envío de alertas ahora mismo."""
    import asyncio
    from scheduler.jobs import run_predictions, send_daily_alerts_job

    await update.message.reply_text(
        "⚙️ <b>Forzando ejecución...</b>\n\n"
        "1️⃣ Recalculando predicciones (Dixon-Coles)...",
        parse_mode="HTML",
    )

    try:
        await asyncio.wait_for(
            asyncio.to_thread(run_predictions),
            timeout=180.0,
        )
    except asyncio.TimeoutError:
        await update.message.reply_text("⏱️ Timeout al calcular predicciones (>3 min).", parse_mode="HTML")
        return
    except Exception as e:
        await update.message.reply_text(f"❌ Error en predicciones: <code>{e}</code>", parse_mode="HTML")
        return

    await update.message.reply_text("2️⃣ Enviando alertas...", parse_mode="HTML")

    try:
        await asyncio.to_thread(send_daily_alerts_job)
        await update.message.reply_text("✅ <b>Listo.</b> Alertas enviadas arriba ↑", parse_mode="HTML")
    except Exception as e:
        await update.message.reply_text(f"❌ Error enviando alertas: <code>{e}</code>", parse_mode="HTML")


# ── /calibracion — diagnóstico de calibración del modelo ────────────────
async def cmd_calibracion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """
    Compara probabilidad predicha del modelo vs win rate real, agrupado por
    liga y mercado. Un delta muy negativo (ej. predice 60%, gana 40%) indica
    el modelo está sobreconfiando ese mercado en esa liga.
    """
    from database.models import Prediction, Match
    from data.results_updater import _resolve_market
    from datetime import datetime, timezone, timedelta

    await update.message.reply_text(
        "📐 Calculando calibración sobre los últimos 90 días...",
        parse_mode="HTML",
    )

    cutoff = datetime.now(timezone.utc) - timedelta(days=90)

    with get_db() as db:
        rows = (
            db.query(Prediction, Match)
            .join(Match, Prediction.match_id == Match.id)
            .filter(
                Match.status == "finished",
                Match.home_goals.isnot(None),
                Match.away_goals.isnot(None),
                Match.match_date >= cutoff,
            )
            .all()
        )

        if not rows:
            await update.message.reply_text(
                "📊 Sin predicciones resueltas aún en los últimos 90 días.",
                parse_mode="HTML",
            )
            return

        # Agrupar por (liga, mercado)
        buckets: dict[tuple[str, str], list[tuple[float, bool]]] = {}
        for pred, match in rows:
            if pred.model_probability is None:
                continue
            won = _resolve_market(pred.market, match.home_goals, match.away_goals)
            if won is None:
                continue
            key = (match.league or "?", pred.market)
            buckets.setdefault(key, []).append((float(pred.model_probability), bool(won)))

    if not buckets:
        await update.message.reply_text(
            "📊 No se pudo resolver ningún mercado en las predicciones pasadas.",
            parse_mode="HTML",
        )
        return

    # Construir tabla ordenada por delta (peor calibración arriba = overconfident)
    stats = []
    for (league, market), items in buckets.items():
        n = len(items)
        if n < 5:
            continue
        avg_pred = sum(p for p, _ in items) / n
        win_rate = sum(1 for _, w in items if w) / n
        delta = win_rate - avg_pred
        stats.append({
            "league":   league,
            "market":   market,
            "n":        n,
            "pred":     avg_pred,
            "real":     win_rate,
            "delta":    delta,
        })

    if not stats:
        await update.message.reply_text(
            "📊 No hay suficientes muestras (mín. 5 por combinación) para calibrar.",
            parse_mode="HTML",
        )
        return

    # Resumen global por mercado (todas las ligas juntas)
    global_by_market: dict[str, list[tuple[float, bool]]] = {}
    for (_, market), items in buckets.items():
        global_by_market.setdefault(market, []).extend(items)

    global_stats = []
    for market, items in global_by_market.items():
        n = len(items)
        if n < 10:
            continue
        avg_pred = sum(p for p, _ in items) / n
        win_rate = sum(1 for _, w in items if w) / n
        global_stats.append({
            "market": market,
            "n":      n,
            "pred":   avg_pred,
            "real":   win_rate,
            "delta":  win_rate - avg_pred,
        })
    global_stats.sort(key=lambda x: x["delta"])

    # Detalles por liga-mercado: peor calibración primero
    stats.sort(key=lambda x: x["delta"])

    def _fmt_delta(d: float) -> str:
        if d >= 0.02:
            return f"🟢 {d*100:+.1f}%"
        elif d <= -0.05:
            return f"🔴 {d*100:+.1f}%"
        elif d <= -0.02:
            return f"🟡 {d*100:+.1f}%"
        return f"⚪ {d*100:+.1f}%"

    lines = [
        "📐 <b>Calibración del modelo (últimos 90d)</b>",
        "<i>Delta = win real − prob predicha</i>",
        "<i>🔴 ≤ -5% → el modelo sobreconfía este mercado</i>",
        "",
        "<b>━ GLOBAL POR MERCADO ━</b>",
    ]
    for s in global_stats:
        lines.append(
            f"• <b>{s['market']}</b> (n={s['n']}) · "
            f"pred {s['pred']*100:.0f}% vs real {s['real']*100:.0f}% → {_fmt_delta(s['delta'])}"
        )

    lines.append("")
    lines.append("<b>━ PEOR CALIBRACIÓN (liga × mercado) ━</b>")
    for s in stats[:15]:
        liga_short = (s["league"] or "?")[:25]
        lines.append(
            f"• {liga_short} / <b>{s['market']}</b> (n={s['n']}) · "
            f"pred {s['pred']*100:.0f}% vs real {s['real']*100:.0f}% → {_fmt_delta(s['delta'])}"
        )

    msg = "\n".join(lines)
    if len(msg) > 4000:
        msg = msg[:3980] + "\n... (truncado)"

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
    app.add_handler(CommandHandler("api", cmd_api))
    app.add_handler(CommandHandler("buscar", cmd_buscar))
    app.add_handler(CommandHandler("apuestas", cmd_apuestas))
    app.add_handler(CommandHandler("proximos", cmd_proximos))
    app.add_handler(CommandHandler("forzar", cmd_forzar))
    app.add_handler(CommandHandler("noticias", cmd_noticias))
    app.add_handler(CommandHandler("analisis", cmd_analisis))
    app.add_handler(CommandHandler("stats_bot", cmd_stats_bot))
    app.add_handler(CommandHandler("calibracion", cmd_calibracion))

    # Conversación: guardar análisis fundamental (pegado manual)
    guardar_conv = ConversationHandler(
        entry_points=[CommandHandler("guardar", cmd_guardar)],
        states={
            GUARDAR_TEXTO:    [MessageHandler(filters.TEXT & ~filters.COMMAND, guardar_texto)],
            GUARDAR_CONFIRMAR:[MessageHandler(filters.TEXT & ~filters.COMMAND, guardar_confirmar)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
        conversation_timeout=600,
    )
    app.add_handler(guardar_conv)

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
        allow_reentry=True,
        conversation_timeout=300,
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
        allow_reentry=True,
        conversation_timeout=300,
    )
    app.add_handler(resultado_conv)

    # Conversación: bankroll
    bankroll_conv = ConversationHandler(
        entry_points=[CommandHandler("bankroll", cmd_bankroll)],
        states={
            BANKROLL_VALOR: [MessageHandler(filters.TEXT & ~filters.COMMAND, bankroll_valor)],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
        allow_reentry=True,
        conversation_timeout=300,
    )
    app.add_handler(bankroll_conv)

    return app
