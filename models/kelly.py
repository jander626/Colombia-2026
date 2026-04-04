class KellyCriterion:
    def __init__(self, fraction: float = 0.25, max_stake_pct: float = 0.05):
        """
        fraction: fracción de Kelly a usar (0.25 = quarter Kelly, recomendado).
        max_stake_pct: máximo % del bankroll por apuesta (5% como tope de seguridad).
        """
        self.fraction = fraction
        self.max_stake_pct = max_stake_pct

    def calculate_stake(self, model_prob: float, decimal_odds: float, bankroll: float) -> dict:
        """
        Calcular stake óptimo según Quarter Kelly.

        f* = fraction * (b*p - q) / b
        donde b = odds - 1, p = prob ganar, q = prob perder (1 - p)
        """
        b = decimal_odds - 1
        if b <= 0:
            return {"stake_pct": 0, "stake_amount": 0, "full_kelly_pct": 0}

        p = model_prob
        q = 1 - p

        full_kelly = (b * p - q) / b
        adjusted = full_kelly * self.fraction

        if adjusted <= 0:
            return {"stake_pct": 0, "stake_amount": 0, "full_kelly_pct": round(full_kelly * 100, 2)}

        stake_pct = min(adjusted, self.max_stake_pct)
        stake_amount = bankroll * stake_pct

        return {
            "stake_pct": round(stake_pct * 100, 2),
            "stake_amount": round(stake_amount),
            "full_kelly_pct": round(full_kelly * 100, 2),
        }
