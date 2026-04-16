"""
parser.py — Parsea el output del Proyecto Claude (análisis fundamental).

Estrategia:
1. Intenta extraer la TABLA RESUMEN (formato markdown con pipes o tabulaciones)
2. Si no hay tabla, extrae del RANKING FINAL (secciones ★★★★+)
3. Enriquece con datos de DB (odds, edge, match_id) cuando está disponible

Solo retorna apuestas con ★★★★ o ★★★★★.
"""

import re
from typing import Optional


# ──────────────────────────────────────────────
# Mapeo de etiquetas en español → clave interna
# ──────────────────────────────────────────────

def label_to_market(label: str, home: str = "", away: str = "") -> str:
    """Convierte el label del análisis al market key interno del bot."""
    l = label.lower().strip()

    if "under" in l or "un2.5" in l or "menos de 2" in l or "u2.5" in l:
        return "under_2.5"
    if "over" in l or "ov2.5" in l or "más de 2" in l or "o2.5" in l:
        return "over_2.5"
    if "btts" in l and ("sí" in l or "si" in l or "yes" in l):
        return "btts_yes"
    if "btts" in l and "no" in l:
        return "btts_no"
    if "empate" in l or "draw" in l or "x" == l:
        return "draw"
    if "local" in l or "home" in l:
        return "home_win"
    if "visitante" in l or "visit" in l or "away" in l:
        return "away_win"

    # Si contiene el nombre del equipo visitante → away_win
    if away:
        for word in away.lower().split():
            if len(word) > 3 and word in l:
                return "away_win"
    # Si contiene el nombre del equipo local → home_win
    if home:
        for word in home.lower().split():
            if len(word) > 3 and word in l:
                return "home_win"

    return l  # fallback: devuelve el label limpio


# ──────────────────────────────────────────────
# Parser 0: formato compacto sin separadores
# Ej: "Inter vs Cagliari (17/04)Under 2.52.5043.7%★★★★★STAKE ALTO"
# ──────────────────────────────────────────────

_MARKETS_RE = (
    r"Under\s*2[.,]5"
    r"|Over\s*2[.,]5"
    r"|Visitante"
    r"|Local"
    r"|Empate"
    r"|BTTS\s*S[ií]"
    r"|BTTS\s*No"
)

_STAKE_RE = (
    r"STAKE\s+"
    r"(?:MUY\s+)?"
    r"(?:MEDIO\s*[-–]\s*ALTO"
    r"|PEQUEÑO\s*[-–]\s*MEDIO"
    r"|ALTO"
    r"|MEDIO"
    r"|PEQUEÑO"
    r"|MUY\s+PEQUEÑO)"
)

_COMPACT_ROW_RE = re.compile(
    r"(.+?)\s+vs\s+(.+?)\s*\((\d{1,2}/\d{2})\)"   # home vs away (DD/MM)
    r"(" + _MARKETS_RE + r")"                        # mercado
    r"(\d+\.\d{2})"                                  # cuota  (X.XX)
    r"(\d+\.?\d*)%"                                  # edge%
    r"(★+)"                                          # estrellas
    r"(" + _STAKE_RE + r")",                          # STAKE nivel
    re.IGNORECASE | re.UNICODE,
)

_STAKE_MAP = {
    "alto":          "alto",
    "medio-alto":    "medio",
    "medio alto":    "medio",
    "medio":         "medio",
    "pequeño-medio": "pequeño",
    "pequeño medio": "pequeño",
    "pequeño":       "pequeño",
    "muy pequeño":   "muy_pequeño",
}

def _normalize_stake(raw: str) -> str:
    """Normaliza 'STAKE MEDIO-ALTO' → 'medio'."""
    clean = raw.upper().replace("STAKE", "").strip().lower()
    for key, val in _STAKE_MAP.items():
        if key in clean:
            return val
    return clean


def _parse_compact(text: str) -> list[dict]:
    """
    Parser para el formato compacto del Proyecto Claude sin separadores:
    '{home} vs {away} ({DD/MM}){mercado}{cuota}{edge%}{★+}{STAKE nivel}'
    """
    bets = []
    for m in _COMPACT_ROW_RE.finditer(text):
        stars = len(m.group(7))
        if stars < 4:
            continue
        home         = m.group(1).strip()
        away         = m.group(2).strip()
        fecha_str    = m.group(3).strip()
        market_label = m.group(4).strip()
        cuota        = float(m.group(5))
        edge         = float(m.group(6)) / 100
        stake_rec    = _normalize_stake(m.group(8))

        bets.append({
            "fecha_str":    fecha_str,
            "home_team":    home,
            "away_team":    away,
            "market_label": market_label,
            "cuota":        cuota,
            "prob_modelo":  None,
            "edge":         edge,
            "contexto_clave": "",
            "stars":        stars,
            "stake_rec":    stake_rec,
        })
    return bets


# ──────────────────────────────────────────────
# Parser 1: tabla markdown (| separadores |)
# ──────────────────────────────────────────────

def _parse_table(text: str) -> list[dict]:
    """
    Busca filas de tabla con este formato:
    | 16/04 | Forest vs Porto | Visitante Porto | 3.50 | 59% | +108% | contexto | ★★★★ |
    """
    bets = []
    row_re = re.compile(
        r'\|\s*(\d{1,2}/\d{2})\s*\|'       # fecha
        r'\s*(.+?)\s*\|'                     # partido (home vs away)
        r'\s*(.+?)\s*\|'                     # apuesta/mercado
        r'\s*([\d.,]+)\s*\|'                 # cuota
        r'\s*(\d+)\s*%?\s*\|'               # prob modelo
        r'\s*([+\-]?\d+[\.,]?\d*)\s*%?\s*\|'  # edge
        r'\s*(.+?)\s*\|'                     # contexto clave
        r'\s*(★+)\s*\|',                     # estrellas
        re.IGNORECASE,
    )

    for m in row_re.finditer(text):
        stars = len(m.group(8))
        if stars < 4:
            continue

        partido = m.group(2).strip()
        vs_m = re.match(r'(.+?)\s+vs\s+(.+)', partido, re.IGNORECASE)
        if not vs_m:
            continue

        home = vs_m.group(1).strip()
        away = vs_m.group(2).strip()
        market_label = m.group(3).strip()

        try:
            cuota = float(m.group(4).replace(",", "."))
        except ValueError:
            cuota = None
        try:
            prob = float(m.group(5)) / 100
        except ValueError:
            prob = None
        try:
            edge = float(m.group(6).replace(",", ".")) / 100
        except ValueError:
            edge = None

        bets.append({
            "fecha_str":    m.group(1).strip(),
            "home_team":    home,
            "away_team":    away,
            "market_label": market_label,
            "cuota":        cuota,
            "prob_modelo":  prob,
            "edge":         edge,
            "contexto_clave": m.group(7).strip()[:300],
            "stars":        stars,
            "stake_rec":    "",   # se llena desde el ranking si está disponible
        })

    return bets


# ──────────────────────────────────────────────
# Parser 2: sección RANKING FINAL (★ headers)
# ──────────────────────────────────────────────

def _parse_ranking(text: str) -> list[dict]:
    """
    Extrae apuestas de la sección de ranking:

    ★★★★ Alta prioridad
    Celta Vigo vs Freiburg — Freiburg visitante (contexto) → stake medio
    """
    bets = []
    current_stars = 0
    in_pasar = False

    for line in text.split("\n"):
        line = line.strip()
        if not line:
            continue

        # Detectar sección PASAR
        if ("❌" in line and "pasar" in line.lower()) or line.lower().startswith("❌ pasar"):
            in_pasar = True
            continue

        # Detectar encabezado de estrellas: ★★★★ o ★★★★★ al inicio
        stars_m = re.match(r"^(★+)", line)
        if stars_m:
            current_stars = len(stars_m.group(1))
            in_pasar = False
            continue

        if in_pasar or current_stars < 4:
            continue

        # Detectar línea de apuesta:
        # "{N}. {home} vs {away} — {bet_info} → stake {level}"
        bet_m = re.search(
            r"(?:\d+\.\s*)?(.+?)\s+vs\s+(.+?)\s+[—–\-]+\s+(.+?)\s*→\s*stake\s+(\S+)",
            line,
            re.IGNORECASE,
        )
        if bet_m:
            home = bet_m.group(1).strip()
            away = bet_m.group(2).strip()
            bet_info = bet_m.group(3).strip()
            stake = bet_m.group(4).strip().rstrip(".")

            # Limpiar contexto entre paréntesis del label
            bet_label = re.sub(r"\s*\(.*?\)\s*", "", bet_info).strip()
            bet_label = re.sub(r"^[\d.\s]+", "", bet_label).strip()

            bets.append({
                "fecha_str":    "",
                "home_team":    home,
                "away_team":    away,
                "market_label": bet_label,
                "cuota":        None,
                "prob_modelo":  None,
                "edge":         None,
                "contexto_clave": "",
                "stars":        current_stars,
                "stake_rec":    stake,
            })

    return bets


# ──────────────────────────────────────────────
# Función principal
# ──────────────────────────────────────────────

def parse_analysis(text: str) -> list[dict]:
    """
    Parsea el output completo del Proyecto Claude.
    Prueba 3 formatos en orden y devuelve el primero que encuentre resultados.
    Solo retorna apuestas ★★★★+.
    """
    # 1. Formato compacto (el que usa el Proyecto Claude del usuario)
    compact_bets = _parse_compact(text)
    if compact_bets:
        return compact_bets

    # 2. Tabla markdown con pipes
    table_bets = _parse_table(text)

    # 3. Sección de ranking con ★ headers y "→ stake"
    ranking_bets = _parse_ranking(text)

    if not table_bets and not ranking_bets:
        return []

    # Enriquecer tabla con stake_rec del ranking si lo hay
    ranking_by_key: dict[str, str] = {}
    for rb in ranking_bets:
        key = f"{rb['home_team'].lower()}|{rb['away_team'].lower()}|{rb['market_label'].lower()}"
        ranking_by_key[key] = rb["stake_rec"]

    if table_bets:
        for b in table_bets:
            key = f"{b['home_team'].lower()}|{b['away_team'].lower()}|{b['market_label'].lower()}"
            if not b["stake_rec"] and key in ranking_by_key:
                b["stake_rec"] = ranking_by_key[key]
        return table_bets

    return ranking_bets


# ──────────────────────────────────────────────
# Enriquecimiento desde DB
# ──────────────────────────────────────────────

def enrich_from_db(bets: list[dict], db) -> list[dict]:
    """
    Para cada apuesta intenta encontrar el Match y Prediction en DB.
    Completa match_id, prediction_id, match_date, league, odds y edge.
    """
    from database.models import Match, Prediction

    enriched = []
    for bet in bets:
        home = bet["home_team"]
        away = bet["away_team"]
        market = label_to_market(bet["market_label"], home, away)

        # Buscar partido por nombre (ilike para tolerancia de nombres)
        match = (
            db.query(Match)
            .filter(
                Match.home_team.ilike(f"%{home}%"),
                Match.away_team.ilike(f"%{away}%"),
                Match.status == "scheduled",
            )
            .first()
        )

        # Fallback: buscar por away en home (a veces el orden difiere)
        if not match:
            match = (
                db.query(Match)
                .filter(
                    Match.home_team.ilike(f"%{away}%"),
                    Match.away_team.ilike(f"%{home}%"),
                    Match.status == "scheduled",
                )
                .first()
            )

        pred = None
        if match:
            pred = (
                db.query(Prediction)
                .filter(
                    Prediction.match_id == match.id,
                    Prediction.market == market,
                    Prediction.is_value_bet == True,
                )
                .first()
            )

        enriched.append({
            **bet,
            "market":        market,
            "match_id":      match.id if match else None,
            "prediction_id": pred.id if pred else None,
            "match_date":    match.match_date if match else None,
            "league":        match.league if match else "",
            # Preferir datos del texto; si faltan, usar los de DB
            "cuota":         bet["cuota"] or (pred.best_odds if pred else None),
            "prob_modelo":   bet["prob_modelo"] or (pred.model_probability if pred else None),
            "edge":          bet["edge"] or (pred.edge if pred else None),
        })

    return enriched
