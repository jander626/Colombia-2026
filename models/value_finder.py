from utils.logger import log


# Ligas con promedio histórico de goles por partido ≥ 2.85.
# En estas ligas aplicamos un filtro conservador extra para Under 2.5
# porque el modelo tiende a sobreestimar P(U2.5) por:
#   (a) sesgo de base rate (antes de la calibración por liga),
#   (b) corrección τ de Dixon-Coles que infla 0-0, 1-0, 0-1, 1-1.
HIGH_SCORING_LEAGUES = {
    "Bundesliga",
    "Premier League", "English Premier League", "EPL",
    "Eredivisie",
    "Ligue 1",
    "Championship",
    "Austrian Bundesliga",
    "Swiss Super League",
    "MLS",
    "Norwegian Eliteserien",
    "Swedish Allsvenskan",
}

# Umbral de total xG del modelo para permitir U2.5 en ligas de alto scoring.
# Si el modelo predice home_exp + away_exp > 2.30 en una de estas ligas,
# NO emitimos alerta U2.5 aunque haya edge: el "edge" probablemente es
# falso (el mercado ya descuenta que la liga mete más goles).
HIGH_SCORING_U25_MAX_TOTAL_XG = 2.30


class ValueFinder:
    def __init__(self, min_edge: float = 0.05):
        """min_edge: edge mínimo para considerar value bet (5% por defecto)."""
        self.min_edge = min_edge

    def implied_probability(self, decimal_odds: float) -> float:
        """Convertir cuota decimal a probabilidad implícita."""
        if decimal_odds <= 1.0:
            return 1.0
        return 1 / decimal_odds

    def calculate_edge(self, model_prob: float, decimal_odds: float) -> float:
        """Calcular edge: (prob * odds) - 1. Positivo = value bet."""
        return (model_prob * decimal_odds) - 1

    def find_value_bets(self, predictions: dict, odds_data: dict) -> list:
        """
        Comparar predicciones del modelo con cuotas del mercado.

        predictions: {match_id: {market: probability, ...}}
        odds_data:   {match_id: {market: {"odds": float, "bookmaker": str}}}

        Retorna lista de value bets con edge >= min_edge, ordenada por edge descendente.
        """
        markets_to_check = [
            ("over_2.5", "over_2.5"),
            ("under_2.5", "under_2.5"),
            ("btts_yes", "btts_yes"),
            ("btts_no", "btts_no"),
            ("home_win", "1x2_home"),
            ("draw", "1x2_draw"),
            ("away_win", "1x2_away"),
        ]

        value_bets = []
        blocked_u25 = 0

        for match_id, pred in predictions.items():
            if match_id not in odds_data:
                continue

            league = pred.get("_league")
            total_xg = pred.get("_total_xg",
                                (pred.get("home_expected_goals", 0) + pred.get("away_expected_goals", 0)))

            for model_key, odds_key in markets_to_check:
                if model_key not in pred:
                    continue
                if odds_key not in odds_data[match_id]:
                    continue

                model_prob = pred[model_key]
                odds_info = odds_data[match_id][odds_key]
                best_odds = odds_info["odds"]
                bookmaker = odds_info["bookmaker"]

                if best_odds <= 1.0:
                    continue

                edge = self.calculate_edge(model_prob, best_odds)
                implied_prob = self.implied_probability(best_odds)

                if edge < self.min_edge:
                    continue

                # ── Filtro conservador: U2.5 en ligas de alto scoring ──
                # Si el modelo predice partido relativamente abierto (total_xg > umbral)
                # en una liga conocida por muchos goles, descartar la alerta U2.5.
                # Evita el sesgo documentado de pérdidas consecutivas en Bundesliga/Premier.
                if (
                    model_key == "under_2.5"
                    and league in HIGH_SCORING_LEAGUES
                    and total_xg > HIGH_SCORING_U25_MAX_TOTAL_XG
                ):
                    blocked_u25 += 1
                    log.info(
                        f"[VALUE FILTER] U2.5 bloqueado: {league} total_xg={total_xg:.2f} "
                        f"(> {HIGH_SCORING_U25_MAX_TOTAL_XG:.2f}) — probable falso edge."
                    )
                    continue

                value_bets.append({
                    "match_id": match_id,
                    "market": model_key,
                    "model_probability": round(model_prob, 4),
                    "implied_probability": round(implied_prob, 4),
                    "best_odds": round(best_odds, 2),
                    "bookmaker": bookmaker,
                    "edge": round(edge, 4),
                })

        value_bets.sort(key=lambda x: x["edge"], reverse=True)
        log.info(
            f"Value bets encontradas: {len(value_bets)} (min_edge={self.min_edge*100:.0f}%) "
            f"| Bloqueadas U2.5 por filtro de liga: {blocked_u25}"
        )
        return value_bets
