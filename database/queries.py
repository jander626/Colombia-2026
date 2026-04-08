import json
from datetime import datetime, timedelta, timezone
from sqlalchemy import func
from sqlalchemy.orm import Session
from database.models import Match, Odds, Prediction, Alert, UserBet, Team, Expense


def get_upcoming_matches(db: Session, days_ahead: int = 3):
    """Partidos programados en los próximos N días."""
    now = datetime.now(timezone.utc)
    cutoff = now + timedelta(days=days_ahead)
    return (
        db.query(Match)
        .filter(Match.status == "scheduled", Match.match_date >= now, Match.match_date <= cutoff)
        .order_by(Match.match_date)
        .all()
    )


def get_todays_value_bets(db: Session):
    """Value bets detectadas para hoy."""
    now = datetime.now(timezone.utc)
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=1)
    return (
        db.query(Prediction, Match)
        .join(Match, Prediction.match_id == Match.id)
        .filter(
            Prediction.is_value_bet == True,
            Match.match_date >= start,
            Match.match_date < end,
        )
        .order_by(Prediction.edge.desc())
        .all()
    )


def get_match_by_teams_and_date(db: Session, home: str, away: str, date: datetime):
    """Buscar partido por equipos y fecha (tolerancia ±1 día)."""
    start = date - timedelta(hours=12)
    end = date + timedelta(hours=12)
    return (
        db.query(Match)
        .filter(
            Match.home_team == home,
            Match.away_team == away,
            Match.match_date >= start,
            Match.match_date <= end,
        )
        .first()
    )


def get_best_odds_for_match(db: Session, match_id: int, market: str):
    """Mejor cuota disponible para un partido y mercado."""
    return (
        db.query(Odds)
        .filter(Odds.match_id == match_id, Odds.market == market)
        .order_by(Odds.odds_value.desc())
        .first()
    )


def get_pending_bets(db: Session):
    """Apuestas registradas con resultado pendiente."""
    return db.query(UserBet).filter(UserBet.result == "pending").all()


def get_roi_stats(db: Session):
    """Estadísticas de ROI del usuario."""
    bets = db.query(UserBet).filter(UserBet.result.in_(["win", "loss"])).all()
    if not bets:
        return {"total_bets": 0, "wins": 0, "losses": 0, "win_rate": 0, "total_staked": 0, "total_pl": 0, "roi": 0}

    wins = [b for b in bets if b.result == "win"]
    total_staked = sum(b.stake_amount for b in bets)
    total_pl = sum(b.profit_loss or 0 for b in bets)

    return {
        "total_bets": len(bets),
        "wins": len(wins),
        "losses": len(bets) - len(wins),
        "win_rate": len(wins) / len(bets) * 100,
        "total_staked": total_staked,
        "total_pl": total_pl,
        "roi": (total_pl / total_staked * 100) if total_staked > 0 else 0,
    }


def get_roi_by_league(db: Session):
    """ROI agrupado por liga."""
    bets = (
        db.query(UserBet, Match)
        .join(Match, UserBet.match_id == Match.id)
        .filter(UserBet.result.in_(["win", "loss"]))
        .all()
    )
    stats = {}
    for bet, match in bets:
        league = match.league
        if league not in stats:
            stats[league] = {"bets": 0, "wins": 0, "staked": 0, "pl": 0}
        stats[league]["bets"] += 1
        if bet.result == "win":
            stats[league]["wins"] += 1
        stats[league]["staked"] += bet.stake_amount
        stats[league]["pl"] += bet.profit_loss or 0

    for league in stats:
        s = stats[league]
        s["roi"] = (s["pl"] / s["staked"] * 100) if s["staked"] > 0 else 0
        s["win_rate"] = (s["wins"] / s["bets"] * 100) if s["bets"] > 0 else 0

    return stats


def upsert_match(db: Session, league: str, home_team: str, away_team: str,
                 match_date: datetime, status: str = "scheduled",
                 home_goals: int = None, away_goals: int = None) -> Match:
    """Insertar o actualizar un partido."""
    match = get_match_by_teams_and_date(db, home_team, away_team, match_date)
    if match is None:
        match = Match(
            league=league,
            home_team=home_team,
            away_team=away_team,
            match_date=match_date,
            status=status,
            home_goals=home_goals,
            away_goals=away_goals,
        )
        db.add(match)
        db.flush()
    else:
        if status != "scheduled":
            match.status = status
        if home_goals is not None:
            match.home_goals = home_goals
        if away_goals is not None:
            match.away_goals = away_goals
    return match


def get_historical_matches(db: Session, league: str = None, limit: int = 5000):
    """Partidos históricos finalizados para entrenar el modelo."""
    q = db.query(Match).filter(Match.status == "finished", Match.home_goals != None)
    if league:
        q = q.filter(Match.league == league)
    return q.order_by(Match.match_date.desc()).limit(limit).all()


def alert_already_sent(db: Session, prediction_id: int) -> bool:
    """Verificar si ya se envió alerta para esta predicción."""
    return db.query(Alert).filter(Alert.prediction_id == prediction_id).first() is not None


def get_notified_markets_for_match(db: Session, match_id: int) -> set:
    """Retorna el conjunto de mercados (strings) que ya tienen alerta enviada para este partido."""
    rows = (
        db.query(Prediction.market)
        .join(Alert, Alert.prediction_id == Prediction.id)
        .filter(Prediction.match_id == match_id)
        .all()
    )
    return {r.market for r in rows}


# ─── Gastos / Expenses ────────────────────────────────────────────────────────

def save_expense(db: Session, data: dict, drive_url: str | None, telegram_file_id: str | None) -> Expense:
    """Guarda un gasto en la base de datos local."""
    expense = Expense(
        merchant=data["merchant"],
        date=data["date"],
        category=data["category"],
        items=json.dumps(data.get("items", []), ensure_ascii=False),
        currency_original=data["currency_original"],
        amount_original=data["amount_original"],
        amount_cop=data["amount_cop"],
        drive_url=drive_url,
        notes=data.get("notes", ""),
        telegram_file_id=telegram_file_id,
    )
    db.add(expense)
    db.flush()
    return expense


def get_expenses_current_month(db: Session) -> list[Expense]:
    """Gastos del mes en curso."""
    now = datetime.now(timezone.utc)
    prefix = now.strftime("%Y-%m")
    return (
        db.query(Expense)
        .filter(Expense.date.like(f"{prefix}%"))
        .order_by(Expense.date.desc())
        .all()
    )


def get_expenses_last_days(db: Session, days: int = 7) -> list[Expense]:
    """Gastos de los últimos N días."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")
    return (
        db.query(Expense)
        .filter(Expense.date >= cutoff)
        .order_by(Expense.date.desc())
        .all()
    )


def get_expenses_summary(expenses: list[Expense]) -> dict:
    """Calcula totales y agrupación por categoría para una lista de gastos."""
    total_cop = sum(e.amount_cop for e in expenses)
    by_category: dict[str, float] = {}
    for e in expenses:
        by_category[e.category] = by_category.get(e.category, 0) + e.amount_cop
    return {
        "total_cop": total_cop,
        "count": len(expenses),
        "by_category": dict(sorted(by_category.items(), key=lambda x: x[1], reverse=True)),
    }
