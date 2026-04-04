import numpy as np
import pandas as pd
from scipy.stats import poisson
from scipy.optimize import minimize
from utils.logger import log


class DixonColesModel:
    def __init__(self, xi: float = 0.00325):
        """
        xi: parámetro de decaimiento temporal (0.00325 para datos en días).
        Partidos recientes pesan más en el entrenamiento.
        """
        self.xi = xi
        self.params = None
        self.teams = None
        self._attack = {}
        self._defence = {}
        self._home_adv = 0.25
        self._rho = -0.1

    def _time_weight(self, days_ago: float) -> float:
        return np.exp(-self.xi * days_ago)

    def _tau(self, hg: int, ag: int, home_exp: float, away_exp: float, rho: float) -> float:
        """Corrección bivariada de Dixon-Coles para resultados de pocos goles."""
        if hg == 0 and ag == 0:
            return 1 - home_exp * away_exp * rho
        elif hg == 0 and ag == 1:
            return 1 + home_exp * rho
        elif hg == 1 and ag == 0:
            return 1 + away_exp * rho
        elif hg == 1 and ag == 1:
            return 1 - rho
        return 1.0

    def _neg_log_likelihood(self, params: np.ndarray, matches_df: pd.DataFrame) -> float:
        n_teams = len(self.teams)
        attack = dict(zip(self.teams, params[:n_teams]))
        defence = dict(zip(self.teams, params[n_teams : 2 * n_teams]))
        home_adv = params[-2]
        rho = params[-1]

        log_lik = 0.0
        for _, match in matches_df.iterrows():
            home = match["HomeTeam"]
            away = match["AwayTeam"]
            hg = int(match["FTHG"])
            ag = int(match["FTAG"])
            w = match["weight"]

            home_exp = max(np.exp(attack[home] + defence[away] + home_adv), 0.001)
            away_exp = max(np.exp(attack[away] + defence[home]), 0.001)

            tau = max(self._tau(hg, ag, home_exp, away_exp, rho), 0.001)

            log_lik += w * (
                np.log(tau)
                + np.log(max(poisson.pmf(hg, home_exp), 1e-10))
                + np.log(max(poisson.pmf(ag, away_exp), 1e-10))
            )

        return -log_lik

    def fit(self, matches_df: pd.DataFrame, current_date: pd.Timestamp = None):
        """
        Entrenar el modelo con datos históricos.
        matches_df debe tener: HomeTeam, AwayTeam, FTHG, FTAG, Date (o match_date).
        """
        if current_date is None:
            current_date = pd.Timestamp.now(tz="UTC")

        df = matches_df.copy()

        # Normalizar nombre de columna de fecha
        if "match_date" in df.columns and "Date" not in df.columns:
            df = df.rename(columns={"match_date": "Date"})

        df["Date"] = pd.to_datetime(df["Date"], utc=True, errors="coerce")
        df = df.dropna(subset=["Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG"])
        df["FTHG"] = df["FTHG"].astype(int)
        df["FTAG"] = df["FTAG"].astype(int)

        if current_date.tzinfo is None:
            current_date = pd.Timestamp(current_date, tz="UTC")

        df["days_ago"] = (current_date - df["Date"]).dt.days.clip(lower=0)
        df["weight"] = df["days_ago"].apply(self._time_weight)

        self.teams = sorted(
            set(df["HomeTeam"].tolist() + df["AwayTeam"].tolist())
        )
        n_teams = len(self.teams)

        if n_teams < 2:
            raise ValueError("Se necesitan al menos 2 equipos para entrenar el modelo.")

        log.info(f"Entrenando Dixon-Coles con {len(df)} partidos, {n_teams} equipos...")

        x0 = np.concatenate([
            np.zeros(n_teams),   # attack
            np.zeros(n_teams),   # defence
            [0.25],              # home advantage
            [-0.1],              # rho
        ])

        constraints = [
            {"type": "eq", "fun": lambda p: np.sum(p[:n_teams])},
            {"type": "eq", "fun": lambda p: np.sum(p[n_teams : 2 * n_teams])},
        ]

        result = minimize(
            self._neg_log_likelihood,
            x0,
            args=(df,),
            method="SLSQP",
            constraints=constraints,
            options={"maxiter": 1000, "ftol": 1e-9},
        )

        if not result.success:
            log.warning(f"Optimización terminó con advertencia: {result.message}")

        self.params = result.x
        self._attack = dict(zip(self.teams, self.params[:n_teams]))
        self._defence = dict(zip(self.teams, self.params[n_teams : 2 * n_teams]))
        self._home_adv = self.params[-2]
        self._rho = self.params[-1]

        log.info(f"Modelo entrenado. Home advantage: {self._home_adv:.4f}, rho: {self._rho:.4f}")
        return self

    def predict_match(self, home_team: str, away_team: str, max_goals: int = 7) -> dict:
        """
        Predecir probabilidades para un partido.
        Retorna dict con probabilidades para todos los mercados.
        """
        if self.params is None:
            raise RuntimeError("El modelo no ha sido entrenado. Llama a fit() primero.")

        # Equipos desconocidos: usar promedio del modelo
        attack_home = self._attack.get(home_team, 0.0)
        defence_home = self._defence.get(home_team, 0.0)
        attack_away = self._attack.get(away_team, 0.0)
        defence_away = self._defence.get(away_team, 0.0)

        home_exp = max(np.exp(attack_home + defence_away + self._home_adv), 0.001)
        away_exp = max(np.exp(attack_away + defence_home), 0.001)

        # Matriz de probabilidades de resultados exactos
        score_matrix = np.zeros((max_goals + 1, max_goals + 1))
        for i in range(max_goals + 1):
            for j in range(max_goals + 1):
                base_prob = poisson.pmf(i, home_exp) * poisson.pmf(j, away_exp)
                tau = self._tau(i, j, home_exp, away_exp, self._rho)
                score_matrix[i][j] = base_prob * tau

        # Normalizar para que sume 1
        total = score_matrix.sum()
        if total > 0:
            score_matrix /= total

        prob_home_win = sum(
            score_matrix[i][j]
            for i in range(max_goals + 1)
            for j in range(max_goals + 1)
            if i > j
        )
        prob_draw = sum(score_matrix[i][i] for i in range(max_goals + 1))
        prob_away_win = sum(
            score_matrix[i][j]
            for i in range(max_goals + 1)
            for j in range(max_goals + 1)
            if i < j
        )

        prob_over_25 = sum(
            score_matrix[i][j]
            for i in range(max_goals + 1)
            for j in range(max_goals + 1)
            if i + j > 2
        )
        prob_under_25 = 1 - prob_over_25

        prob_btts_yes = sum(
            score_matrix[i][j]
            for i in range(1, max_goals + 1)
            for j in range(1, max_goals + 1)
        )
        prob_btts_no = 1 - prob_btts_yes

        return {
            "home_expected_goals": round(home_exp, 3),
            "away_expected_goals": round(away_exp, 3),
            "home_win": round(prob_home_win, 4),
            "draw": round(prob_draw, 4),
            "away_win": round(prob_away_win, 4),
            "over_2.5": round(prob_over_25, 4),
            "under_2.5": round(prob_under_25, 4),
            "btts_yes": round(prob_btts_yes, 4),
            "btts_no": round(prob_btts_no, 4),
            "score_matrix": score_matrix,
        }

    def is_trained(self) -> bool:
        return self.params is not None

    def get_team_ratings(self) -> pd.DataFrame:
        """DataFrame con ratings de ataque y defensa de cada equipo."""
        if not self._attack:
            return pd.DataFrame()
        data = [
            {
                "team": team,
                "attack": round(self._attack.get(team, 0), 4),
                "defence": round(self._defence.get(team, 0), 4),
            }
            for team in self.teams
        ]
        return pd.DataFrame(data).sort_values("attack", ascending=False)
