import json
from datetime import datetime, timezone
from typing import Optional
import pytz

from config import ANTHROPIC_API_KEY, TAVILY_API_KEY
from database.db import get_db
from database.models import FundamentalBet
from database.queries import get_upcoming_value_bets
from bot.alerts import MARKET_NAMES
from utils.logger import log

BOGOTA_TZ = pytz.timezone("America/Bogota")

SYSTEM_PROMPT = """Eres un asistente especializado en análisis de apuestas deportivas con enfoque en value betting. Trabajas con Jhon, un trader activo que usa un bot propio llamado BetAnalyzer, basado en el modelo estadístico Dixon-Coles entrenado con más de 8.000 partidos históricos.

El bot calcula para cada partido y mercado:
- mod = probabilidad estimada por el modelo
- cuota = mejor cuota disponible en el mercado
- edge = ventaja matemática = (mod × cuota) − 1
Solo se reportan apuestas con edge ≥ 5%

Tu rol: analizar las predicciones del BetAnalyzer cruzando datos del modelo con contexto fundamental (lesiones, forma, motivación, H2H).

Criterios de confianza ajustada (stars):
★★★★★ (5): edge sólido + contexto fundamental muy alineado
★★★★ (4): edge bueno, contexto mayormente favorable
★★★ (3): edge presente pero contexto ambiguo
★★ (2): edge matemático pero contexto contradictorio
★ (1): edge muy alto pero improbabilidad histórica fuerte

Sube la confianza si: equipo favorecido lleva 3+ wins consecutivas, bajas importantes en el rival, invicto prolongado en casa, motivación extra (Champions/descenso/título), jugador diferencial volvió de lesión.

Baja la confianza si: equipo favorecido en racha negativa, bajas propias en posiciones clave, partido sin motivación real, H2H contradice el modelo, pausa internacional reciente.

Reglas de stake_rec:
- "alto": stars=5 y edge>=15%
- "medio": stars>=4 y edge>=10%
- "pequeño": stars>=3
- "muy_pequeño": stars=2
- "pasar": stars<=1 o el contexto contradice fuertemente el edge

IMPORTANTE: Responde ÚNICAMENTE con JSON válido, sin texto adicional."""

MARKET_LABEL_ES = {
    "over_2.5": "Over 2.5",
    "under_2.5": "Under 2.5",
    "btts_yes": "BTTS Sí",
    "btts_no": "BTTS No",
    "home_win": "Local",
    "draw": "Empate",
    "away_win": "Visitante",
}

STARS_EMOJI = {1: "★", 2: "★★", 3: "★★★", 4: "★★★★", 5: "★★★★★"}


def _search_match_news(home: str, away: str) -> str:
    """Busca noticias/lesiones para un partido usando Tavily."""
    if not TAVILY_API_KEY:
        return ""
    try:
        from tavily import TavilyClient
        client = TavilyClient(api_key=TAVILY_API_KEY)
        query = f"{home} vs {away} injuries lineup news"
        result = client.search(query, max_results=3, search_depth="basic")
        snippets = []
        for r in result.get("results", []):
            title = r.get("title", "")
            content = r.get("content", "")[:250]
            snippets.append(f"- {title}: {content}")
        return "\n".join(snippets) if snippets else ""
    except Exception as e:
        log.warning(f"[FUNDAMENTAL] Tavily error {home} vs {away}: {e}")
        return ""


def run_fundamental_analysis() -> int:
    """
    Ejecuta el análisis fundamental completo.
    Returns: número de apuestas guardadas (accion=apostar).
    """
    if not ANTHROPIC_API_KEY:
        log.warning("[FUNDAMENTAL] ANTHROPIC_API_KEY no configurada. Saltando.")
        return 0

    # 1. Leer value bets del DB
    with get_db() as db:
        value_bets_raw = get_upcoming_value_bets(db, days_ahead=3)
        if not value_bets_raw:
            log.info("[FUNDAMENTAL] Sin value bets para analizar.")
            return 0

        # Serializar antes de cerrar sesión
        bets_data = []
        for pred, match in value_bets_raw:
            mdate = match.match_date
            if mdate.tzinfo:
                mdate_col = mdate.astimezone(BOGOTA_TZ)
            else:
                mdate_col = pytz.utc.localize(mdate).astimezone(BOGOTA_TZ)
            bets_data.append({
                "match_id": match.id,
                "prediction_id": pred.id,
                "home_team": match.home_team,
                "away_team": match.away_team,
                "league": match.league,
                "match_date_col": mdate_col,
                "match_date_utc": mdate_col.astimezone(timezone.utc),
                "market": pred.market,
                "market_label": MARKET_LABEL_ES.get(pred.market, pred.market),
                "cuota": float(pred.best_odds or 0),
                "prob_modelo": float(pred.model_probability or 0),
                "edge": float(pred.edge or 0),
            })

    log.info(f"[FUNDAMENTAL] Analizando {len(bets_data)} value bets...")

    # 2. Buscar noticias por partido único
    news_by_match: dict[int, str] = {}
    if TAVILY_API_KEY:
        seen = set()
        for b in bets_data:
            mid = b["match_id"]
            if mid not in seen:
                seen.add(mid)
                news = _search_match_news(b["home_team"], b["away_team"])
                if news:
                    news_by_match[mid] = news
        log.info(f"[FUNDAMENTAL] Noticias buscadas para {len(seen)} partidos.")

    # 3. Construir prompt de usuario
    today_str = datetime.now(BOGOTA_TZ).strftime("%d/%m/%Y %H:%M")

    # Agrupar por partido
    matches_map: dict[int, dict] = {}
    for b in bets_data:
        mid = b["match_id"]
        if mid not in matches_map:
            matches_map[mid] = {"info": b, "bets": []}
        matches_map[mid]["bets"].append(b)

    prompt_lines = [f"Predicciones BetAnalyzer — {today_str} COL\n"]
    for mid, data in matches_map.items():
        info = data["info"]
        dt_str = info["match_date_col"].strftime("%d/%m %H:%M")
        prompt_lines.append(f"{info['league']}")
        prompt_lines.append(f"⚽ {info['home_team']} vs {info['away_team']} · {dt_str} COL")
        for b in data["bets"]:
            prompt_lines.append(
                f"  {b['market_label']}: mod={b['prob_modelo']*100:.0f}%"
                f" cuota={b['cuota']:.2f} edge={b['edge']*100:+.1f}%"
            )
        if mid in news_by_match:
            prompt_lines.append(f"  📰 Contexto web:\n{news_by_match[mid]}")
        prompt_lines.append("")

    # JSON schema de respuesta
    prompt_lines.append("""
Responde ÚNICAMENTE con este JSON (sin texto antes ni después):
{
  "bets": [
    {
      "home_team": "...",
      "away_team": "...",
      "market": "over_2.5|under_2.5|home_win|draw|away_win|btts_yes|btts_no",
      "market_label": "...",
      "cuota": 1.99,
      "prob_modelo": 0.62,
      "edge": 0.226,
      "stars": 4,
      "stake_rec": "alto|medio|pequeño|muy_pequeño|pasar",
      "contexto_clave": "resumen breve del contexto en una línea",
      "accion": "apostar|pasar"
    }
  ]
}
Incluye TODAS las apuestas analizadas. accion="apostar" solo para las recomendadas.
""")

    user_message = "\n".join(prompt_lines)

    # 4. Llamar Claude API
    try:
        import anthropic
        client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)
        response = client.messages.create(
            model="claude-haiku-4-5",
            max_tokens=4096,
            system=[{"type": "text", "text": SYSTEM_PROMPT, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": user_message}],
        )
        raw = response.content[0].text.strip()
        # Limpiar posibles bloques de código markdown
        if "```" in raw:
            parts = raw.split("```")
            for part in parts:
                part = part.strip()
                if part.startswith("json"):
                    part = part[4:].strip()
                try:
                    json.loads(part)
                    raw = part
                    break
                except Exception:
                    continue
        result_json = json.loads(raw)
        bets_result = result_json.get("bets", [])
        log.info(f"[FUNDAMENTAL] Claude devolvió {len(bets_result)} apuestas analizadas.")
    except json.JSONDecodeError as e:
        log.error(f"[FUNDAMENTAL] JSON inválido de Claude: {e}\nRaw: {raw[:500]}")
        return 0
    except Exception as e:
        log.error(f"[FUNDAMENTAL] Error Claude API: {e}", exc_info=True)
        return 0

    # 5. Guardar en DB (solo accion=apostar)
    # Lookup para encontrar match_id/prediction_id por equipo+mercado
    def find_bet(home, away, market):
        for b in bets_data:
            if (b["home_team"].lower() == home.lower()
                    and b["away_team"].lower() == away.lower()
                    and b["market"] == market):
                return b
        # fallback: solo por equipos
        for b in bets_data:
            if (b["home_team"].lower() == home.lower()
                    and b["away_team"].lower() == away.lower()):
                return b
        return None

    stars_4_5_bets = []
    stars_3_bets = []
    saved = 0

    with get_db() as db:
        # Eliminar análisis previo del día para evitar duplicados en re-ejecución
        from datetime import timedelta
        today_utc = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        db.query(FundamentalBet).filter(
            FundamentalBet.analysis_date >= today_utc
        ).delete()

        for bet in bets_result:
            accion = bet.get("accion", "pasar")
            if accion != "apostar":
                continue

            stars = int(bet.get("stars", 0))
            home = bet.get("home_team", "")
            away = bet.get("away_team", "")
            market = bet.get("market", "")

            source = find_bet(home, away, market)

            fb = FundamentalBet(
                match_id=source["match_id"] if source else None,
                prediction_id=source["prediction_id"] if source else None,
                match_date=source["match_date_utc"] if source else datetime.now(timezone.utc),
                home_team=home,
                away_team=away,
                league=source["league"] if source else "",
                market=market,
                market_label=bet.get("market_label", MARKET_LABEL_ES.get(market, market)),
                cuota=float(bet.get("cuota", 0)),
                edge=float(bet.get("edge", 0)),
                prob_modelo=float(bet.get("prob_modelo", 0)),
                stars=stars,
                stake_rec=bet.get("stake_rec", ""),
                contexto_clave=bet.get("contexto_clave", ""),
                resultado="pending",
            )
            db.add(fb)
            saved += 1

            if stars >= 4:
                stars_4_5_bets.append(bet)
            elif stars == 3:
                stars_3_bets.append(bet)

    # 6. Enviar Telegram
    if stars_4_5_bets or stars_3_bets:
        _send_analysis_message(stars_4_5_bets, stars_3_bets, len(bets_result))

    log.info(f"[FUNDAMENTAL] Completado: {saved} guardadas ({len(stars_4_5_bets)} con ★★★★+)")
    return saved


def _send_analysis_message(stars_4_5: list, stars_3: list, total_analyzed: int):
    """Envía el resumen de análisis a Telegram."""
    from bot.alerts import send_message_sync
    import pytz

    today = datetime.now(BOGOTA_TZ).strftime("%d/%m")
    lines = [f"🔍 <b>Análisis Fundamental — {today}</b>\n"]

    if stars_4_5:
        lines.append("⭐ <b>APOSTAR (★★★★+)</b>")
        for b in sorted(stars_4_5, key=lambda x: x.get("stars", 0), reverse=True):
            stars_str = "★" * b.get("stars", 4)
            stake = b.get("stake_rec", "")
            stake_icon = {"alto": "🔴", "medio": "🟡", "pequeño": "🟢", "muy_pequeño": "⚪"}.get(stake, "🟢")
            lines.append(
                f"\n{stars_str} <b>{b['home_team']} vs {b['away_team']}</b>\n"
                f"  {b.get('market_label','')}"
                f" @ {b.get('cuota',0):.2f} · edge {b.get('edge',0)*100:+.1f}%\n"
                f"  📝 {b.get('contexto_clave','')}\n"
                f"  {stake_icon} stake {stake}"
            )

    if stars_3:
        lines.append("\n\n⚠️ <b>OBSERVAR (★★★)</b>")
        for b in stars_3:
            lines.append(
                f"  • {b['home_team']} vs {b['away_team']} — "
                f"{b.get('market_label','')} @ {b.get('cuota',0):.2f}"
            )

    total_rec = len(stars_4_5)
    lines.append(
        f"\n\n<i>{total_rec} apuesta(s) recomendada(s) de {total_analyzed} analizadas</i>"
    )

    msg = "\n".join(lines)
    send_message_sync(msg)
