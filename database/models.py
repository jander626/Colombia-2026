from sqlalchemy import (
    Column, Integer, Text, Float, Boolean, DateTime, ForeignKey
)
from sqlalchemy.orm import declarative_base
from datetime import datetime, timezone

Base = declarative_base()


class Team(Base):
    __tablename__ = "teams"

    id = Column(Integer, primary_key=True, autoincrement=True)
    name = Column(Text, nullable=False, unique=True)
    league = Column(Text, nullable=False)
    attack_rating = Column(Float, default=1.0)
    defence_rating = Column(Float, default=1.0)
    last_updated = Column(DateTime)


class Match(Base):
    __tablename__ = "matches"

    id = Column(Integer, primary_key=True, autoincrement=True)
    league = Column(Text, nullable=False)
    home_team = Column(Text, nullable=False)
    away_team = Column(Text, nullable=False)
    match_date = Column(DateTime, nullable=False)
    status = Column(Text, default="scheduled")  # scheduled, live, finished
    home_goals = Column(Integer)
    away_goals = Column(Integer)
    home_xg = Column(Float)
    away_xg = Column(Float)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class Odds(Base):
    __tablename__ = "odds"

    id = Column(Integer, primary_key=True, autoincrement=True)
    match_id = Column(Integer, ForeignKey("matches.id"))
    bookmaker = Column(Text, nullable=False)
    market = Column(Text, nullable=False)  # 'over_2.5', 'under_2.5', 'btts_yes', 'btts_no', '1x2_home', '1x2_draw', '1x2_away'
    odds_value = Column(Float, nullable=False)
    implied_probability = Column(Float, nullable=False)
    captured_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class Prediction(Base):
    __tablename__ = "predictions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    match_id = Column(Integer, ForeignKey("matches.id"))
    market = Column(Text, nullable=False)
    model_probability = Column(Float, nullable=False)
    best_odds = Column(Float)
    bookmaker = Column(Text)
    edge = Column(Float)  # (model_prob * odds) - 1
    is_value_bet = Column(Boolean, default=False)
    suggested_stake = Column(Float)  # Porcentaje del bankroll (Kelly)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class Alert(Base):
    __tablename__ = "alerts"

    id = Column(Integer, primary_key=True, autoincrement=True)
    prediction_id = Column(Integer, ForeignKey("predictions.id"))
    match_id = Column(Integer, ForeignKey("matches.id"))
    message_text = Column(Text, nullable=False)
    sent_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    telegram_message_id = Column(Integer)


class AppConfig(Base):
    """Tabla clave-valor para configuración persistente del bot."""
    __tablename__ = "app_config"

    key = Column(Text, primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class UserBet(Base):
    __tablename__ = "user_bets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    prediction_id = Column(Integer, ForeignKey("predictions.id"))
    match_id = Column(Integer, ForeignKey("matches.id"))
    stake_amount = Column(Float, nullable=False)  # En COP
    odds_taken = Column(Float, nullable=False)
    bookmaker = Column(Text)
    result = Column(Text)  # 'win', 'loss', 'void', 'pending'
    profit_loss = Column(Float)
    notes = Column(Text)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class FundamentalBet(Base):
    __tablename__ = "fundamental_bets"

    id = Column(Integer, primary_key=True, autoincrement=True)
    match_id = Column(Integer, ForeignKey("matches.id"), nullable=True)
    prediction_id = Column(Integer, ForeignKey("predictions.id"), nullable=True)

    # Info del partido (guardada directamente)
    match_date = Column(DateTime, nullable=False)
    home_team = Column(Text, nullable=False)
    away_team = Column(Text, nullable=False)
    league = Column(Text)

    # Detalle de la apuesta
    market = Column(Text, nullable=False)        # over_2.5, away_win, etc.
    market_label = Column(Text)                  # "Under 2.5", "Visitante"
    cuota = Column(Float)
    edge = Column(Float)
    prob_modelo = Column(Float)

    # Análisis fundamental
    stars = Column(Integer)                      # 1-5
    stake_rec = Column(Text)                     # alto/medio/pequeño/muy_pequeño/pasar
    contexto_clave = Column(Text)

    # Resultado (se llena automáticamente cuando termina el partido)
    resultado = Column(Text, default="pending")  # pending/win/loss/void
    profit_loss = Column(Float)

    analysis_date = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
