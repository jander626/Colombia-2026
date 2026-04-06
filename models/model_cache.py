"""
Cache global del modelo Dixon-Coles.

El modelo se entrena UNA SOLA VEZ por proceso y se reutiliza
en todas las llamadas siguientes (scheduler, /analizar, etc.).
Solo se re-entrena si los datos cambiaron significativamente
o si el caché tiene más de MAX_CACHE_AGE_HOURS horas.
"""
import threading
import time
from utils.logger import log

MAX_CACHE_AGE_HOURS = 6   # re-entrenar si el caché tiene > 6 horas
MIN_MATCH_DELTA     = 50  # re-entrenar si el n° de partidos cambió > 50

_lock          = threading.Lock()   # evita dos entrenamientos simultáneos
_cached_model  = None
_cache_time    = 0.0                # epoch seconds
_cache_n_matches = 0


def get_or_train_model(df):
    """
    Retorna el modelo entrenado (desde caché si es válido, o entrenando uno nuevo).

    Args:
        df: DataFrame con columnas HomeTeam, AwayTeam, FTHG, FTAG, Date / match_date.

    Returns:
        DixonColesModel entrenado.
    """
    global _cached_model, _cache_time, _cache_n_matches

    n_matches = len(df)
    now = time.time()

    with _lock:
        age_hours = (now - _cache_time) / 3600
        match_delta = abs(n_matches - _cache_n_matches)

        cache_valid = (
            _cached_model is not None
            and age_hours < MAX_CACHE_AGE_HOURS
            and match_delta < MIN_MATCH_DELTA
        )

        if cache_valid:
            log.info(
                f"[MODEL CACHE] Reutilizando modelo existente "
                f"(entrenado hace {age_hours*60:.0f} min, {_cache_n_matches} partidos)"
            )
            return _cached_model

        # Entrenar nuevo modelo
        reason = "primer arranque"
        if _cached_model is not None:
            if age_hours >= MAX_CACHE_AGE_HOURS:
                reason = f"caché expirado ({age_hours:.1f}h > {MAX_CACHE_AGE_HOURS}h)"
            else:
                reason = f"datos cambiaron (+{match_delta} partidos)"

        log.info(f"[MODEL CACHE] Entrenando nuevo modelo — {reason}")
        from models.poisson_model import DixonColesModel
        model = DixonColesModel()
        model.fit(df)

        _cached_model  = model
        _cache_time    = time.time()
        _cache_n_matches = n_matches

        return model


def invalidate():
    """Forzar re-entrenamiento en la próxima llamada (ej: después de actualizar datos históricos)."""
    global _cached_model, _cache_time, _cache_n_matches
    with _lock:
        _cached_model    = None
        _cache_time      = 0.0
        _cache_n_matches = 0
    log.info("[MODEL CACHE] Caché invalidado — se reentrenará en la próxima llamada.")
