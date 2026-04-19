import numpy as np
import pandas as pd
from scipy.stats import poisson
from scipy.optimize import minimize
from scipy.special import gammaln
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
        # Factor multiplicativo por liga (corrige sesgo de base rate)
        # Se calcula post-fit: league_factor = goles_reales_liga / goles_predichos_liga
        self._league_factors: dict[str, float] = {}
        self._team_to_league: dict[str, str] = {}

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
        """Versión legacy (no se usa — ver _make_loss_fn)."""
        return 0.0  # reemplazada por closure vectorizado en fit()

    def fit(self, matches_df: pd.DataFrame, current_date: pd.Timestamp = None):
        """
        Entrenar el modelo con datos históricos.
        matches_df debe tener: HomeTeam, AwayTeam, FTHG, FTAG, Date (o match_date).
        Opcional: columna 'League' — si está presente, se calculan factores
        multiplicativos por liga para corregir el sesgo de base rate de goles.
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

        # Mapeo team → liga (del último partido observado de cada equipo)
        if "League" in df.columns:
            df_sorted = df.sort_values("Date")
            for _, row in df_sorted.iterrows():
                self._team_to_league[row["HomeTeam"]] = row["League"]
                self._team_to_league[row["AwayTeam"]] = row["League"]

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

        # --- Precomputar arrays para la función de pérdida vectorizada ---
        team_idx = {team: i for i, team in enumerate(self.teams)}
        home_idx = np.array([team_idx[t] for t in df["HomeTeam"]], dtype=np.intp)
        away_idx = np.array([team_idx[t] for t in df["AwayTeam"]], dtype=np.intp)
        hg_arr   = df["FTHG"].values.astype(np.int32)
        ag_arr   = df["FTAG"].values.astype(np.int32)
        weights  = df["weight"].values
        # log-factorials fijos durante toda la optimización
        lgamma_hg = gammaln(hg_arr + 1)
        lgamma_ag = gammaln(ag_arr + 1)

        # Máscaras para la corrección tau de Dixon-Coles (fijas)
        mask_00 = (hg_arr == 0) & (ag_arr == 0)
        mask_01 = (hg_arr == 0) & (ag_arr == 1)
        mask_10 = (hg_arr == 1) & (ag_arr == 0)
        mask_11 = (hg_arr == 1) & (ag_arr == 1)

        _LOG_EPS = np.log(1e-10)

        # Fijar el último equipo como referencia (attack=0, defence=0) para identificabilidad.
        # Equivalente a la restricción sum=0 pero sin overhead de Jacobiano de restricciones.
        # Esto permite usar L-BFGS-B que es mucho más rápido que SLSQP para muchos parámetros.
        n_free = n_teams - 1  # parámetros libres (último equipo fijo en 0)

        # Redefinir la función de pérdida para trabajar con n_free parámetros
        def _neg_log_likelihood_free(params: np.ndarray) -> float:
            attack_free  = params[:n_free]
            defence_free = params[n_free:2 * n_free]
            home_adv = params[-2]
            rho      = params[-1]

            # Reconstruir arrays completos (equipo de referencia = 0)
            attack  = np.append(attack_free,  0.0)
            defence = np.append(defence_free, 0.0)

            arg_home = np.clip(attack[home_idx] + defence[away_idx] + home_adv, -10.0, 10.0)
            arg_away = np.clip(attack[away_idx] + defence[home_idx],             -10.0, 10.0)
            home_exp = np.maximum(np.exp(arg_home), 0.001)
            away_exp = np.maximum(np.exp(arg_away), 0.001)

            tau = np.ones(len(hg_arr))
            tau[mask_00] = np.maximum(1 - home_exp[mask_00] * away_exp[mask_00] * rho, 0.001)
            tau[mask_01] = np.maximum(1 + home_exp[mask_01] * rho, 0.001)
            tau[mask_10] = np.maximum(1 + away_exp[mask_10] * rho, 0.001)
            tau[mask_11] = np.maximum(1 - rho, 0.001)

            log_home = np.where(home_exp > 0,
                                hg_arr * np.log(home_exp) - home_exp - lgamma_hg,
                                _LOG_EPS)
            log_away = np.where(away_exp > 0,
                                ag_arr * np.log(away_exp) - away_exp - lgamma_ag,
                                _LOG_EPS)
            log_home = np.where(np.isfinite(log_home), log_home, _LOG_EPS)
            log_away = np.where(np.isfinite(log_away), log_away, _LOG_EPS)

            result = np.dot(weights, np.log(tau) + log_home + log_away)
            return -float(result) if np.isfinite(result) else 1e15

        x0 = np.concatenate([
            np.zeros(n_free),   # attack libre
            np.zeros(n_free),   # defence libre
            [0.25],             # home advantage
            [-0.1],             # rho
        ])

        # L-BFGS-B: soporta bounds nativamente, no requiere cómputo de Jacobiano de restricciones.
        # Es 10-50x más rápido que SLSQP para espacios de parámetros grandes (>100 params).
        # rho acotado a [-0.15, 0.05] para limitar inflación artificial de scorelines bajos
        # (0-0, 1-0, 0-1, 1-1) que sesgaba U2.5 hacia arriba.
        param_bounds = (
            [(-3.0,  3.0)] * n_free +   # attack
            [(-3.0,  3.0)] * n_free +   # defence
            [(-0.5,  2.0)]          +   # home advantage
            [(-0.15, 0.05)]             # rho (bounded para evitar over-correction)
        )

        result = minimize(
            _neg_log_likelihood_free,
            x0,
            method="L-BFGS-B",
            bounds=param_bounds,
            options={"maxiter": 300, "ftol": 1e-7},
        )

        if not result.success:
            log.warning(f"Optimización terminó con advertencia: {result.message}")

        self.params = result.x
        attack_full  = np.append(result.x[:n_free],        0.0)
        defence_full = np.append(result.x[n_free:2*n_free], 0.0)
        self._attack  = dict(zip(self.teams, attack_full))
        self._defence = dict(zip(self.teams, defence_full))
        self._home_adv = result.x[-2]
        self._rho      = result.x[-1]

        log.info(f"Modelo entrenado. Home advantage: {self._home_adv:.4f}, rho: {self._rho:.4f}")

        # ── Calibración por liga: factor = goles_reales / goles_predichos ──
        # Corrige el sesgo de base rate (el modelo global infravalora Bundesliga,
        # sobrevalora La Liga en tasa de goles totales).
        if "League" in df.columns:
            # Reconstruir home_exp/away_exp para todo el dataset con parámetros finales
            attack_full  = np.append(result.x[:n_free],        0.0)
            defence_full = np.append(result.x[n_free:2*n_free], 0.0)
            home_exp_all = np.exp(
                np.clip(attack_full[home_idx] + defence_full[away_idx] + self._home_adv, -10, 10)
            )
            away_exp_all = np.exp(
                np.clip(attack_full[away_idx] + defence_full[home_idx],                  -10, 10)
            )

            league_arr = df["League"].values
            self._league_factors = {}
            for league in np.unique(league_arr):
                mask = (league_arr == league)
                if mask.sum() < 30:
                    continue   # muy pocas muestras, no calibrar
                actual_total   = (hg_arr[mask].astype(float) + ag_arr[mask].astype(float)).sum()
                predicted_total = (home_exp_all[mask] + away_exp_all[mask]).sum()
                if predicted_total > 0:
                    factor = actual_total / predicted_total
                    # Clamp para evitar extremos por ruido: [0.80, 1.25]
                    factor = float(np.clip(factor, 0.80, 1.25))
                    self._league_factors[league] = factor
                    log.info(
                        f"[MODEL] Liga '{league}': factor={factor:.3f} "
                        f"(real {actual_total/mask.sum():.2f} vs pred {predicted_total/mask.sum():.2f} gls/partido, "
                        f"n={int(mask.sum())})"
                    )

        return self

    def predict_match(self, home_team: str, away_team: str, max_goals: int = 7,
                      league: str = None) -> dict:
        """
        Predecir probabilidades para un partido.
        Retorna dict con probabilidades para todos los mercados.

        league: liga del partido. Si se provee y hay un factor calibrado,
                se aplica como multiplicador a home_exp/away_exp para corregir
                el sesgo de base rate de la liga.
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

        # ── Corrección por liga (base rate adjustment) ──
        # Si no se pasa 'league' explícito, intentar inferirlo del mapeo team→league
        effective_league = league
        if effective_league is None:
            effective_league = self._team_to_league.get(home_team) or self._team_to_league.get(away_team)

        league_factor = self._league_factors.get(effective_league, 1.0) if effective_league else 1.0
        if league_factor != 1.0:
            home_exp = home_exp * league_factor
            away_exp = away_exp * league_factor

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
