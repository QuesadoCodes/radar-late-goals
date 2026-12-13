"""
coletor_live.py
Coletor multi-fonte para o Radar Late Goals (60' & 70'):
1) Sofascore (API JSON pública com curl_cffi + cooldown automático em caso de 403)
2) API-Football (v3.football.api-sports.io — ativada se API_FOOTBALL_KEY estiver configurada)
3) ESPN Pública (site.api.espn.com — 100% gratuita, sem chave e sem bloqueio em nuvem)

Todas as fontes normalizam as partidas no mesmo formato consumido pelo motor_padroes.py.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from curl_cffi import requests as cffi_requests

logger = logging.getLogger("radar_late_goals.coletor")

SOFASCORE_BASE_URL = "https://www.sofascore.com/api/v1"
ESPN_BASE_URL = "https://site.api.espn.com/apis/site/v2/sports/soccer"
APIFOOTBALL_BASE_URL = "https://v3.football.api-sports.io"

DEFAULT_HEADERS = {
    "Referer": "https://www.sofascore.com/",
    "Origin": "https://www.sofascore.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

ESPN_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9,pt-BR;q=0.8",
}

CACHE_TTL_STATIC_SECONDS = 30 * 60
CACHE_TTL_FINISHED_INCIDENTS_SECONDS = 6 * 60 * 60
SOFASCORE_403_COOLDOWN_SECONDS = 15 * 60  # Evita insistir no IP quando Sofascore ativa challenge 403
REQUEST_TIMEOUT_SECONDS = 10


class TTLCache:
    """Cache em memória thread-safe com expiração individual por chave."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._store: Dict[str, Tuple[float, Any]] = {}

    def get(self, key: str) -> Tuple[bool, Any]:
        now = time.time()
        with self._lock:
            entry = self._store.get(key)
            if entry is None:
                return False, None
            expires_at, value = entry
            if now >= expires_at:
                del self._store[key]
                return False, None
            return True, value

    def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        expires_at = time.time() + ttl_seconds
        with self._lock:
            self._store[key] = (expires_at, value)

    def stats(self) -> Dict[str, int]:
        now = time.time()
        with self._lock:
            valid = sum(1 for exp, _ in self._store.values() if exp > now)
            return {"total_entries": len(self._store), "valid_entries": valid}


def parse_fractional_odd(value: Any) -> Optional[float]:
    """Converte odd fracionária (ex: '8/11') ou decimal para float decimal."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        val = float(value)
        return round(val, 2) if val > 1.0 else None
    text = str(value).strip()
    if not text:
        return None
    if "/" in text:
        parts = text.split("/", 1)
        try:
            num = float(parts[0].strip())
            den = float(parts[1].strip())
            if den <= 0:
                return None
            return round(1.0 + (num / den), 2)
        except (ValueError, ZeroDivisionError):
            return None
    try:
        val = float(text.replace(",", "."))
        return round(val, 2) if val > 1.0 else None
    except ValueError:
        return None


def parse_american_odd(value: Any) -> Optional[float]:
    """Converte odd americana (ex: '-170', '+450', 'EVEN') para decimal."""
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    if text in ("EVEN", "EV"):
        return 2.00
    try:
        num = float(text.replace("+", ""))
        if num >= 100:
            return round(1.0 + (num / 100.0), 2)
        if num <= -100:
            return round(1.0 + (100.0 / abs(num)), 2)
        if num > 1.0:
            return round(num, 2)
        return None
    except ValueError:
        return None


def classificar_odds_1x2(odd_home: Optional[float], odd_draw: Optional[float], odd_away: Optional[float]) -> Dict[str, Any]:
    """Classifica força das equipes a partir das odds decimais 1X2."""
    resultado: Dict[str, Any] = {
        "disponivel": False,
        "home": odd_home,
        "draw": odd_draw,
        "away": odd_away,
        "favorito_lado": None,
        "favorito_odd": None,
        "classificacao": "parelho",
        "classificacao_label": "Jogo Parelho / Sem Favorito Claro",
    }
    if odd_home is None or odd_away is None:
        return resultado

    resultado["disponivel"] = True
    if odd_home <= odd_away:
        fav_lado, fav_odd = "home", odd_home
    else:
        fav_lado, fav_odd = "away", odd_away

    if fav_odd <= 1.45:
        resultado["favorito_lado"] = fav_lado
        resultado["favorito_odd"] = fav_odd
        resultado["classificacao"] = "superfavorito"
        resultado["classificacao_label"] = "Superfavorito"
    elif fav_odd <= 1.85:
        resultado["favorito_lado"] = fav_lado
        resultado["favorito_odd"] = fav_odd
        resultado["classificacao"] = "favorito"
        resultado["classificacao_label"] = "Favorito"
    else:
        resultado["favorito_lado"] = None
        resultado["favorito_odd"] = fav_odd
        resultado["classificacao"] = "parelho"
        resultado["classificacao_label"] = "Jogo Parelho / Sem Favorito Claro"
    return resultado


def parse_numeric_stat(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(round(value))
    text = str(value).strip().replace("%", "")
    if "/" in text:
        text = text.split("/", 1)[0].strip()
    try:
        return int(round(float(text)))
    except ValueError:
        return 0


def parse_clock_minute(clock_str: Any) -> int:
    """Converte strings como \"54'\", \"90'+3'\", \"62:10\" em minuto inteiro."""
    if clock_str is None:
        return 0
    if isinstance(clock_str, (int, float)):
        return int(clock_str)
    s = str(clock_str).strip()
    m = re.match(r"^(\d+)", s)
    if m:
        base = int(m.group(1))
        m_extra = re.search(r"\+(\d+)", s)
        if m_extra:
            return base + int(m_extra.group(1))
        return base
    return 0


def calcular_minuto_evento(event: Dict[str, Any], now_ts: Optional[float] = None) -> int:
    """Calcula o minuto atual da partida a partir dos timestamps do Sofascore."""
    now = now_ts if now_ts is not None else time.time()
    status = event.get("status") or {}
    status_desc = str(status.get("description") or "").lower()
    status_code = status.get("code")
    time_info = event.get("time") or {}

    is_2nd_half = (status_desc == "2nd half") or (status_code == 7)
    initial_sec = time_info.get("initial")
    if initial_sec is None:
        initial_sec = 2700 if is_2nd_half else 0

    period_start = time_info.get("currentPeriodStartTimestamp")
    if period_start is None:
        status_time = event.get("statusTime") or {}
        period_start = status_time.get("timestamp")

    if isinstance(period_start, (int, float)) and period_start > 0:
        elapsed_sec = max(0.0, now - float(period_start))
        minute = int((int(initial_sec) + elapsed_sec) // 60) + 1
        if is_2nd_half:
            minute = max(46, min(minute, 105))
        else:
            minute = max(1, min(minute, 120))
        return minute

    if is_2nd_half:
        return 46
    return 0


# ==============================================================================
# 1. COLETOR SOFASCORE
# ==============================================================================
class ColetorSofascore:
    """Cliente de coleta ao vivo do Sofascore com sessões thread-local e cache inteligente."""

    def __init__(self, cache: Optional[TTLCache] = None, max_workers: int = 8) -> None:
        self.max_workers = max_workers
        self.cache = cache or TTLCache()
        self._thread_local = threading.local()
        self.last_status_code: Optional[int] = None
        self.blocked_until_ts: float = 0.0

    def _get_session(self) -> cffi_requests.Session:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = cffi_requests.Session(impersonate="chrome")
            session.headers.update(DEFAULT_HEADERS)
            proxy = os.environ.get("SOFASCORE_PROXY", "").strip() or None
            if proxy:
                session.proxies = {"http": proxy, "https": proxy}
            self._thread_local.session = session
        return session

    def em_cooldown(self) -> bool:
        return time.time() < self.blocked_until_ts

    def _get_json(self, path: str, retries: int = 1) -> Optional[Dict[str, Any]]:
        url = f"{SOFASCORE_BASE_URL}{path}"
        last_error: Optional[Exception] = None
        for attempt in range(retries + 1):
            try:
                session = self._get_session()
                resp = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
                self.last_status_code = resp.status_code
                if resp.status_code == 200:
                    return resp.json()
                if resp.status_code == 404:
                    return None
                if resp.status_code == 403:
                    # Não insistir em loop quando houver challenge anti-bot
                    self.blocked_until_ts = time.time() + SOFASCORE_403_COOLDOWN_SECONDS
                    return None
                if resp.status_code == 429 and attempt < retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                return None
            except Exception as exc:
                last_error = exc
                if attempt < retries:
                    time.sleep(0.25)
        if last_error:
            logger.debug("Erro Sofascore %s: %s", path, last_error)
        return None

    def obter_jogos_ao_vivo(self) -> Tuple[List[Dict[str, Any]], int, Optional[str]]:
        data = self._get_json("/sport/football/events/live", retries=0)
        if data is None:
            if self.last_status_code == 403:
                return (
                    [],
                    0,
                    "Sofascore retornou HTTP 403 (challenge anti-bot). Usando fonte alternativa automaticamente.",
                )
            return [], 0, f"Sofascore indisponível (status={self.last_status_code})."

        events = data.get("events") or []
        total_live = len(events)
        now_ts = time.time()
        filtrados: List[Dict[str, Any]] = []

        for event in events:
            status = event.get("status") or {}
            status_type = str(status.get("type") or "").lower()
            status_desc = str(status.get("description") or "")
            status_code = status.get("code")
            if status_type not in ("inprogress", ""):
                continue

            minuto = calcular_minuto_evento(event, now_ts=now_ts)
            is_second_half = (status_desc.lower() == "2nd half") or (status_code == 7)
            if 53 <= minuto <= 80 and (is_second_half or status_desc.lower() not in ("halftime", "1st half")):
                event["_minuto_calculado"] = minuto
                filtrados.append(event)

        return filtrados, total_live, None

    def obter_odds_pre_jogo(self, event_id: int) -> Dict[str, Any]:
        cache_key = f"sofa:odds:{event_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached

        odd_home = odd_draw = odd_away = None
        data = self._get_json(f"/event/{event_id}/odds/1/all", retries=0)
        if data and isinstance(data.get("markets"), list):
            mercados = data["markets"]
            mercado_1x2 = None
            for m in mercados:
                is_ft = m.get("marketId") == 1 or str(m.get("marketName", "")).lower() == "full time"
                if is_ft and not m.get("isLive", False):
                    mercado_1x2 = m
                    break
            if mercado_1x2 is None:
                for m in mercados:
                    if m.get("marketId") == 1 or str(m.get("marketName", "")).lower() == "full time":
                        mercado_1x2 = m
                        break

            if mercado_1x2:
                for ch in mercado_1x2.get("choices") or []:
                    name = str(ch.get("name") or "").strip().upper()
                    odd_val = parse_fractional_odd(
                        ch.get("initialFractionalValue") or ch.get("fractionalValue")
                    ) or parse_fractional_odd(ch.get("fractionalValue"))
                    if name == "1":
                        odd_home = odd_val
                    elif name == "X":
                        odd_draw = odd_val
                    elif name == "2":
                        odd_away = odd_val

        resultado = classificar_odds_1x2(odd_home, odd_draw, odd_away)
        self.cache.set(cache_key, resultado, CACHE_TTL_STATIC_SECONDS)
        return resultado

    def obter_estatisticas_2t(self, event_id: int) -> Dict[str, Any]:
        stats = {
            "disponivel": False,
            "shots_on_target": {"home": 0, "away": 0, "total": 0},
            "big_chances": {"home": 0, "away": 0, "total": 0},
            "shots_inside_box": {"home": 0, "away": 0, "total": 0},
            "dangerous_attacks": {"home": 0, "away": 0, "total": 0},
            "total_shots": {"home": 0, "away": 0, "total": 0},
            "corners": {"home": 0, "away": 0, "total": 0},
        }
        data = self._get_json(f"/event/{event_id}/statistics", retries=0)
        if not data or not isinstance(data.get("statistics"), list):
            return stats

        bloco_2t = None
        for period_block in data["statistics"]:
            if str(period_block.get("period") or "").upper() == "2ND":
                bloco_2t = period_block
                break
        if not bloco_2t:
            return stats

        stats["disponivel"] = True
        key_map = {
            "shotsongoal": "shots_on_target",
            "shotsontarget": "shots_on_target",
            "shots on target": "shots_on_target",
            "bigchancecreated": "big_chances",
            "bigchances": "big_chances",
            "big chances": "big_chances",
            "totalshotsinsidebox": "shots_inside_box",
            "shotsinsidebox": "shots_inside_box",
            "shots inside box": "shots_inside_box",
            "dangerousattacks": "dangerous_attacks",
            "dangerous attacks": "dangerous_attacks",
            "totalshotsongoal": "total_shots",
            "total shots": "total_shots",
            "cornerkicks": "corners",
            "corner kicks": "corners",
        }
        for group in bloco_2t.get("groups") or []:
            for item in group.get("statisticsItems") or []:
                item_key = str(item.get("key") or "").strip().lower()
                item_name = str(item.get("name") or "").strip().lower()
                target = key_map.get(item_key) or key_map.get(item_name)
                if not target:
                    continue
                h_val = parse_numeric_stat(item.get("homeValue") if item.get("homeValue") is not None else item.get("home"))
                a_val = parse_numeric_stat(item.get("awayValue") if item.get("awayValue") is not None else item.get("away"))
                stats[target] = {"home": h_val, "away": a_val, "total": h_val + a_val}
        return stats

    def obter_cartoes_vermelhos(self, event_id: int) -> Dict[str, Any]:
        resultado: Dict[str, Any] = {"total": 0, "home": 0, "away": 0, "eventos": []}
        data = self._get_json(f"/event/{event_id}/incidents", retries=0)
        if not data or not isinstance(data.get("incidents"), list):
            return resultado

        for inc in data["incidents"]:
            if str(inc.get("incidentType") or "").lower() != "card":
                continue
            inc_class = str(inc.get("incidentClass") or "").lower()
            if inc_class not in ("red", "yellowred"):
                continue
            lado = "home" if bool(inc.get("isHome")) else "away"
            minuto = inc.get("time")
            jogador = (inc.get("player") or {}).get("name") or "Jogador"
            resultado[lado] += 1
            resultado["total"] += 1
            resultado["eventos"].append(
                {
                    "lado": lado,
                    "minuto": int(minuto) if isinstance(minuto, (int, float)) else None,
                    "jogador": jogador,
                    "tipo": "vermelho_direto" if inc_class == "red" else "segundo_amarelo",
                }
            )
        resultado["eventos"].sort(key=lambda x: x["minuto"] if x["minuto"] is not None else 999)
        return resultado

    def _teve_gol_apos_60_por_incidentes(self, hist_event_id: int) -> Optional[bool]:
        cache_key = f"sofa:hist61:{hist_event_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached
        data = self._get_json(f"/event/{hist_event_id}/incidents", retries=0)
        if not data or not isinstance(data.get("incidents"), list):
            return None
        teve_61 = any(
            str(inc.get("incidentType") or "").lower() == "goal"
            and isinstance(inc.get("time"), (int, float))
            and int(inc["time"]) >= 61
            for inc in data["incidents"]
        )
        self.cache.set(cache_key, teve_61, CACHE_TTL_FINISHED_INCIDENTS_SECONDS)
        return teve_61

    def obter_historico_time(self, team_id: int, verificar_minutos_reais: bool = True) -> Dict[str, Any]:
        cache_key = f"sofa:hist:{team_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached

        vazio = {
            "jogos_analisados": 0,
            "media_gols_10j": 0.0,
            "pct_gol_2t": 0.0,
            "pct_gol_61_plus": 0.0,
            "ultimos_5_placares": [],
            "ultimos_5_travados": 0,
            "media_gols_sofridos_5j": 0.0,
            "origem_gol_61": "indisponivel",
        }
        data = self._get_json(f"/team/{team_id}/events/last/0", retries=0)
        if not data or not isinstance(data.get("events"), list):
            self.cache.set(cache_key, vazio, 5 * 60)
            return vazio

        finalizados = [
            ev
            for ev in data["events"]
            if str((ev.get("status") or {}).get("type") or "").lower() == "finished"
            and (ev.get("homeScore") or {}).get("current") is not None
            and (ev.get("awayScore") or {}).get("current") is not None
        ]
        finalizados.sort(key=lambda ev: ev.get("startTimestamp") or 0, reverse=True)
        ultimos_10 = finalizados[:10]
        if not ultimos_10:
            self.cache.set(cache_key, vazio, 5 * 60)
            return vazio

        total_gols_10 = 0
        jogos_com_gol_2t = 0.0
        jogos_com_dados_2t = 0
        prob_acumulada_61 = 0.0
        jogos_verificados_reais = 0
        ultimos_5_placares: List[str] = []
        ultimos_5_travados = 0
        gols_sofridos_5 = 0

        for idx, ev in enumerate(ultimos_10):
            is_home = (ev.get("homeTeam") or {}).get("id") == team_id
            h_score = ev.get("homeScore") or {}
            a_score = ev.get("awayScore") or {}
            h_ft = int(h_score.get("normaltime") if h_score.get("normaltime") is not None else h_score.get("current", 0))
            a_ft = int(a_score.get("normaltime") if a_score.get("normaltime") is not None else a_score.get("current", 0))
            gols_jogo = h_ft + a_ft
            total_gols_10 += gols_jogo

            if idx < 5:
                ultimos_5_placares.append(f"{h_ft}-{a_ft}")
                if gols_jogo <= 1:
                    ultimos_5_travados += 1
                gols_sofridos_5 += a_ft if is_home else h_ft

            h_p2, a_p2 = h_score.get("period2"), a_score.get("period2")
            h_p1, a_p1 = h_score.get("period1"), a_score.get("period1")
            gols_2t: Optional[int] = None
            if h_p2 is not None and a_p2 is not None:
                gols_2t = max(0, int(h_p2) + int(a_p2))
            elif h_p1 is not None and a_p1 is not None:
                gols_2t = max(0, (h_ft - int(h_p1)) + (a_ft - int(a_p1)))

            if gols_2t is not None:
                jogos_com_dados_2t += 1
                if gols_2t > 0:
                    jogos_com_gol_2t += 1.0
                    teve_61 = self._teve_gol_apos_60_por_incidentes(int(ev["id"])) if (verificar_minutos_reais and idx < 5 and ev.get("id")) else None
                    if teve_61 is not None:
                        jogos_verificados_reais += 1
                        prob_acumulada_61 += 1.0 if teve_61 else 0.0
                    else:
                        prob_acumulada_61 += 1.0 - (0.28 ** gols_2t)
            elif gols_jogo > 0:
                jogos_com_dados_2t += 1
                p2t = 0.55 if gols_jogo == 1 else (0.82 if gols_jogo == 2 else 0.92)
                jogos_com_gol_2t += p2t
                prob_acumulada_61 += p2t * 0.72

        n = len(ultimos_10)
        n5 = min(5, n)
        denom = jogos_com_dados_2t if jogos_com_dados_2t > 0 else n
        resultado = {
            "jogos_analisados": n,
            "media_gols_10j": round(total_gols_10 / n, 2),
            "pct_gol_2t": round((jogos_com_gol_2t / denom) * 100.0, 1),
            "pct_gol_61_plus": round((prob_acumulada_61 / denom) * 100.0, 1),
            "ultimos_5_placares": ultimos_5_placares,
            "ultimos_5_travados": ultimos_5_travados,
            "media_gols_sofridos_5j": round(gols_sofridos_5 / n5, 2) if n5 > 0 else 0.0,
            "origem_gol_61": "hibrido_real_estimado" if jogos_verificados_reais > 0 else "distribuicao_2t",
        }
        self.cache.set(cache_key, resultado, CACHE_TTL_STATIC_SECONDS)
        return resultado

    def enriquecer_partida(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            event_id = int(event["id"])
            home_team = event.get("homeTeam") or {}
            away_team = event.get("awayTeam") or {}
            home_id, away_id = home_team.get("id"), away_team.get("id")
            if not home_id or not away_id:
                return None

            tournament = event.get("tournament") or {}
            unique_t = tournament.get("uniqueTournament") or {}
            category = tournament.get("category") or {}
            liga_nome = unique_t.get("name") or tournament.get("name") or "Liga Desconhecida"
            pais = category.get("name") or ""
            liga_completa = f"{pais} · {liga_nome}" if pais and pais.lower() not in liga_nome.lower() else liga_nome

            home_score = int((event.get("homeScore") or {}).get("current") or 0)
            away_score = int((event.get("awayScore") or {}).get("current") or 0)
            minuto = int(event.get("_minuto_calculado") or calcular_minuto_evento(event))

            return {
                "fonte": "sofascore",
                "event_id": event_id,
                "minuto": minuto,
                "status_descricao": (event.get("status") or {}).get("description") or "2nd half",
                "status_tipo": str((event.get("status") or {}).get("type") or "inprogress").lower(),
                "liga": liga_completa,
                "pais": pais,
                "mandante": {
                    "id": int(home_id),
                    "nome": home_team.get("name") or "Mandante",
                    "nome_curto": home_team.get("shortName") or home_team.get("name") or "Mandante",
                    "gols": home_score,
                },
                "visitante": {
                    "id": int(away_id),
                    "nome": away_team.get("name") or "Visitante",
                    "nome_curto": away_team.get("shortName") or away_team.get("name") or "Visitante",
                    "gols": away_score,
                },
                "placar": f"{home_score}-{away_score}",
                "total_gols_atual": home_score + away_score,
                "odds_pre": self.obter_odds_pre_jogo(event_id),
                "estatisticas_2t": self.obter_estatisticas_2t(event_id),
                "cartoes_vermelhos": self.obter_cartoes_vermelhos(event_id),
                "historico": {
                    "home": self.obter_historico_time(int(home_id)),
                    "away": self.obter_historico_time(int(away_id)),
                },
                "coletado_em": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:
            logger.debug("Erro enriquecer Sofascore %s: %s", event.get("id"), exc)
            return None

    def obter_partida_por_id(self, event_id: int) -> Optional[Dict[str, Any]]:
        if self.em_cooldown():
            return None
        data = self._get_json(f"/event/{event_id}", retries=0)
        if not data or not isinstance(data.get("event"), dict):
            return None
        ev = data["event"]
        ev["_minuto_calculado"] = calcular_minuto_evento(ev)
        return self.enriquecer_partida(ev)

    def coletar_partidas_janela(self) -> Dict[str, Any]:
        inicio = time.perf_counter()
        eventos_filtrados, total_live, erro = self.obter_jogos_ao_vivo()
        partidas: List[Dict[str, Any]] = []
        if eventos_filtrados:
            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(eventos_filtrados))) as pool:
                for fut in as_completed([pool.submit(self.enriquecer_partida, ev) for ev in eventos_filtrados]):
                    item = fut.result()
                    if item is not None:
                        partidas.append(item)
        partidas.sort(key=lambda p: (p["minuto"], p["liga"]))
        return {
            "fonte": "sofascore",
            "fonte_label": "Sofascore",
            "partidas": partidas,
            "total_ao_vivo": total_live,
            "total_janela_2t": len(partidas),
            "duracao_ms": int((time.perf_counter() - inicio) * 1000),
            "cache": self.cache.stats(),
            "erro": erro,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        }


# ==============================================================================
# 2. COLETOR API-FOOTBALL (v3.football.api-sports.io — chave opcional no .env)
# ==============================================================================
class ColetorApiFootball:
    """
    Coletor oficial via API-Football (api-sports.io).
    Ativado automaticamente se API_FOOTBALL_KEY estiver configurada no ambiente/.env.
    Usa cache agressivo de 30 min para odds e histórico para economizar requisições.
    """

    def __init__(self, cache: Optional[TTLCache] = None, max_workers: int = 6) -> None:
        self.cache = cache or TTLCache()
        self.max_workers = max_workers
        self._thread_local = threading.local()

    def configurado(self) -> bool:
        return bool(os.environ.get("API_FOOTBALL_KEY", "").strip())

    def _get_session(self) -> cffi_requests.Session:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = cffi_requests.Session(impersonate="chrome")
            self._thread_local.session = session
        return session

    def _get_json(self, path: str, params: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        api_key = os.environ.get("API_FOOTBALL_KEY", "").strip()
        if not api_key:
            return None
        headers = {"x-apisports-key": api_key, "Accept": "application/json"}
        # Suporte opcional caso o usuário use chave via RapidAPI
        if os.environ.get("API_FOOTBALL_RAPIDAPI_HOST", "").strip():
            host = os.environ["API_FOOTBALL_RAPIDAPI_HOST"].strip()
            headers = {"x-rapidapi-key": api_key, "x-rapidapi-host": host}
            base = f"https://{host}/v3"
        else:
            base = APIFOOTBALL_BASE_URL

        try:
            resp = self._get_session().get(f"{base}{path}", headers=headers, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 200:
                data = resp.json()
                errors = data.get("errors")
                if isinstance(errors, dict) and errors:
                    logger.warning("API-Football retornou erro: %s", errors)
                    return None
                return data
            logger.warning("API-Football HTTP %s em %s", resp.status_code, path)
        except Exception as exc:
            logger.debug("Erro API-Football %s: %s", path, exc)
        return None

    def _obter_odds(self, fixture_id: int) -> Dict[str, Any]:
        cache_key = f"apifb:odds:{fixture_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached

        odd_home = odd_draw = odd_away = None
        data = self._get_json("/odds", params={"fixture": fixture_id, "bet": 1})
        resp_list = (data or {}).get("response") or []
        if resp_list:
            bms = resp_list[0].get("bookmakers") or []
            for bm in bms:
                for bet in bm.get("bets") or []:
                    for val in bet.get("values") or []:
                        lbl = str(val.get("value") or "").strip().lower()
                        ov = parse_fractional_odd(val.get("odd"))
                        if lbl in ("home", "1"):
                            odd_home = odd_home or ov
                        elif lbl in ("draw", "x"):
                            odd_draw = odd_draw or ov
                        elif lbl in ("away", "2"):
                            odd_away = odd_away or ov
                if odd_home and odd_away:
                    break

        res = classificar_odds_1x2(odd_home, odd_draw, odd_away)
        self.cache.set(cache_key, res, CACHE_TTL_STATIC_SECONDS)
        return res

    def _obter_stats(self, fixture_id: int, home_id: int, away_id: int) -> Dict[str, Any]:
        stats = {
            "disponivel": False,
            "shots_on_target": {"home": 0, "away": 0, "total": 0},
            "big_chances": {"home": 0, "away": 0, "total": 0},
            "shots_inside_box": {"home": 0, "away": 0, "total": 0},
            "dangerous_attacks": {"home": 0, "away": 0, "total": 0},
            "total_shots": {"home": 0, "away": 0, "total": 0},
            "corners": {"home": 0, "away": 0, "total": 0},
        }
        data = self._get_json("/fixtures/statistics", params={"fixture": fixture_id})
        resp_list = (data or {}).get("response") or []
        if not resp_list:
            return stats

        stats["disponivel"] = True
        name_map = {
            "shots on goal": "shots_on_target",
            "shots insidebox": "shots_inside_box",
            "total shots": "total_shots",
            "corner kicks": "corners",
        }
        for block in resp_list:
            tid = (block.get("team") or {}).get("id")
            side = "home" if tid == home_id else ("away" if tid == away_id else None)
            if not side:
                continue
            for item in block.get("statistics") or []:
                t = str(item.get("type") or "").strip().lower()
                target = name_map.get(t)
                if not target:
                    continue
                # API-Football retorna acumulado da partida; aplicamos fator ~0.55 para aproximar 2ºT de forma conservadora
                raw_val = parse_numeric_stat(item.get("value"))
                est_2t = max(1, int(round(raw_val * 0.55))) if raw_val > 0 else 0
                stats[target][side] = est_2t

        for key in ("shots_on_target", "big_chances", "shots_inside_box", "dangerous_attacks", "total_shots", "corners"):
            stats[key]["total"] = stats[key]["home"] + stats[key]["away"]

        # Estima grandes chances a partir de chutes no alvo + dentro da área se não fornecidas
        for side in ("home", "away"):
            if stats["shots_on_target"][side] >= 3 and stats["shots_inside_box"][side] >= 4:
                stats["big_chances"][side] = 1
        stats["big_chances"]["total"] = stats["big_chances"]["home"] + stats["big_chances"]["away"]
        return stats

    def _obter_historico(self, team_id: int) -> Dict[str, Any]:
        cache_key = f"apifb:hist:{team_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached

        vazio = {
            "jogos_analisados": 0,
            "media_gols_10j": 0.0,
            "pct_gol_2t": 0.0,
            "pct_gol_61_plus": 0.0,
            "ultimos_5_placares": [],
            "ultimos_5_travados": 0,
            "media_gols_sofridos_5j": 0.0,
            "origem_gol_61": "indisponivel",
        }
        data = self._get_json("/fixtures", params={"team": team_id, "last": 10, "status": "FT"})
        resp_list = (data or {}).get("response") or []
        if not resp_list:
            self.cache.set(cache_key, vazio, 10 * 60)
            return vazio

        total_gols = 0
        jogos_2t = 0
        prob_61 = 0.0
        ult5: List[str] = []
        trav5 = 0
        sofr5 = 0

        for idx, fx in enumerate(resp_list[:10]):
            teams = fx.get("teams") or {}
            goals = fx.get("goals") or {}
            score = fx.get("score") or {}
            ht = score.get("halftime") or {}
            is_home = (teams.get("home") or {}).get("id") == team_id
            h_ft = int(goals.get("home") or 0)
            a_ft = int(goals.get("away") or 0)
            g_tot = h_ft + a_ft
            total_gols += g_tot

            if idx < 5:
                ult5.append(f"{h_ft}-{a_ft}")
                if g_tot <= 1:
                    trav5 += 1
                sofr5 += a_ft if is_home else h_ft

            h_ht = ht.get("home")
            a_ht = ht.get("away")
            if h_ht is not None and a_ht is not None:
                g2 = max(0, (h_ft - int(h_ht)) + (a_ft - int(a_ht)))
                if g2 > 0:
                    jogos_2t += 1
                    prob_61 += 1.0 - (0.28 ** g2)
            elif g_tot > 0:
                p2 = 0.55 if g_tot == 1 else 0.85
                jogos_2t += p2
                prob_61 += p2 * 0.72

        n = len(resp_list[:10])
        n5 = min(5, n)
        res = {
            "jogos_analisados": n,
            "media_gols_10j": round(total_gols / n, 2),
            "pct_gol_2t": round((jogos_2t / n) * 100.0, 1),
            "pct_gol_61_plus": round((prob_61 / n) * 100.0, 1),
            "ultimos_5_placares": ult5,
            "ultimos_5_travados": trav5,
            "media_gols_sofridos_5j": round(sofr5 / n5, 2) if n5 > 0 else 0.0,
            "origem_gol_61": "distribuicao_2t",
        }
        self.cache.set(cache_key, res, CACHE_TTL_STATIC_SECONDS)
        return res

    def _extrair_vermelhos(self, fx: Dict[str, Any], home_id: int) -> Dict[str, Any]:
        res: Dict[str, Any] = {"total": 0, "home": 0, "away": 0, "eventos": []}
        for ev in fx.get("events") or []:
            if str(ev.get("type") or "").lower() != "card":
                continue
            detail = str(ev.get("detail") or "").lower()
            if "red" not in detail:
                continue
            tid = (ev.get("team") or {}).get("id")
            lado = "home" if tid == home_id else "away"
            res[lado] += 1
            res["total"] += 1
            res["eventos"].append(
                {
                    "lado": lado,
                    "minuto": (ev.get("time") or {}).get("elapsed"),
                    "jogador": (ev.get("player") or {}).get("name") or "Jogador",
                    "tipo": "vermelho_direto" if "second" not in detail else "segundo_amarelo",
                }
            )
        return res

    def _enriquecer_fixture(self, fx: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            fix = fx.get("fixture") or {}
            league = fx.get("league") or {}
            teams = fx.get("teams") or {}
            goals = fx.get("goals") or {}
            fid = int(fix["id"])
            h_team = teams.get("home") or {}
            a_team = teams.get("away") or {}
            hid, aid = int(h_team["id"]), int(a_team["id"])
            hg, ag = int(goals.get("home") or 0), int(goals.get("away") or 0)
            status = fix.get("status") or {}
            minuto = int(status.get("elapsed") or 0)
            short = str(status.get("short") or "").upper()
            st_tipo = "finished" if short in ("FT", "AET", "PEN") else "inprogress"

            pais = league.get("country") or ""
            lnome = league.get("name") or "Liga"
            liga = f"{pais} · {lnome}" if pais and pais.lower() not in lnome.lower() else lnome

            return {
                "fonte": "api_football",
                "event_id": fid,
                "minuto": minuto,
                "status_descricao": status.get("long") or "2nd Half",
                "status_tipo": st_tipo,
                "liga": liga,
                "pais": pais,
                "mandante": {"id": hid, "nome": h_team.get("name") or "Mandante", "nome_curto": h_team.get("name") or "Mandante", "gols": hg},
                "visitante": {"id": aid, "nome": a_team.get("name") or "Visitante", "nome_curto": a_team.get("name") or "Visitante", "gols": ag},
                "placar": f"{hg}-{ag}",
                "total_gols_atual": hg + ag,
                "odds_pre": self._obter_odds(fid),
                "estatisticas_2t": self._obter_stats(fid, hid, aid),
                "cartoes_vermelhos": self._extrair_vermelhos(fx, hid),
                "historico": {
                    "home": self._obter_historico(hid),
                    "away": self._obter_historico(aid),
                },
                "coletado_em": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:
            logger.debug("Erro API-Football fixture: %s", exc)
            return None

    def obter_partida_por_id(self, event_id: int) -> Optional[Dict[str, Any]]:
        if not self.configurado():
            return None
        data = self._get_json("/fixtures", params={"id": event_id})
        resp_list = (data or {}).get("response") or []
        if not resp_list:
            return None
        return self._enriquecer_fixture(resp_list[0])

    def coletar_partidas_janela(self) -> Dict[str, Any]:
        inicio = time.perf_counter()
        if not self.configurado():
            return {
                "fonte": "api_football",
                "fonte_label": "API-Football",
                "partidas": [],
                "total_ao_vivo": 0,
                "total_janela_2t": 0,
                "duracao_ms": 0,
                "cache": self.cache.stats(),
                "erro": "API_FOOTBALL_KEY não configurada no ambiente/.env.",
                "atualizado_em": datetime.now(timezone.utc).isoformat(),
            }

        data = self._get_json("/fixtures", params={"live": "all"})
        if data is None:
            return {
                "fonte": "api_football",
                "fonte_label": "API-Football",
                "partidas": [],
                "total_ao_vivo": 0,
                "total_janela_2t": 0,
                "duracao_ms": int((time.perf_counter() - inicio) * 1000),
                "cache": self.cache.stats(),
                "erro": "Falha ao consultar API-Football (/fixtures?live=all). Verifique sua API_FOOTBALL_KEY ou limite diário.",
                "atualizado_em": datetime.now(timezone.utc).isoformat(),
            }

        todos = data.get("response") or []
        filtrados = []
        for fx in todos:
            st = (fx.get("fixture") or {}).get("status") or {}
            short = str(st.get("short") or "").upper()
            elapsed = int(st.get("elapsed") or 0)
            if short == "2H" and 53 <= elapsed <= 80:
                filtrados.append(fx)

        partidas: List[Dict[str, Any]] = []
        if filtrados:
            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(filtrados))) as pool:
                for fut in as_completed([pool.submit(self._enriquecer_fixture, fx) for fx in filtrados]):
                    item = fut.result()
                    if item is not None:
                        partidas.append(item)

        partidas.sort(key=lambda p: (p["minuto"], p["liga"]))
        return {
            "fonte": "api_football",
            "fonte_label": "API-Football",
            "partidas": partidas,
            "total_ao_vivo": len(todos),
            "total_janela_2t": len(partidas),
            "duracao_ms": int((time.perf_counter() - inicio) * 1000),
            "cache": self.cache.stats(),
            "erro": None,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        }


# ==============================================================================
# 3. COLETOR ESPN PÚBLICA (100% GRATUITO, SEM CHAVE E SEM BLOQUEIO EM NUVEM)
# ==============================================================================
class ColetorESPN:
    """
    Coletor gratuito via API pública da ESPN (site.api.espn.com).
    Funciona sem chave de API e sem bloqueio em servidores de nuvem (Render/Vercel/PC).
    Extrai estatísticas do 2º tempo a partir do commentary minuto a minuto (ou proporção do boxscore),
    odds pré-jogo (moneyline open/close), cartões vermelhos e histórico recente dos times.
    """

    def __init__(self, cache: Optional[TTLCache] = None, max_workers: int = 8) -> None:
        self.cache = cache or TTLCache()
        self.max_workers = max_workers
        self._thread_local = threading.local()
        self._event_league_map: Dict[int, str] = {}
        self._map_lock = threading.Lock()

    def _get_session(self) -> cffi_requests.Session:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = cffi_requests.Session(impersonate="chrome")
            session.headers.update(ESPN_HEADERS)
            self._thread_local.session = session
        return session

    def _get_json(self, url: str) -> Optional[Dict[str, Any]]:
        try:
            resp = self._get_session().get(url, timeout=REQUEST_TIMEOUT_SECONDS)
            if resp.status_code == 200:
                return resp.json()
        except Exception as exc:
            logger.debug("Erro ESPN %s: %s", url, exc)
        return None

    def _extrair_slug_liga(self, ev: Dict[str, Any]) -> str:
        # Tenta localizar o slug exato da liga nos links ou no campo season/league
        for lk in ev.get("links") or []:
            href = str(lk.get("href") or "")
            m = re.search(r"/league/([a-z0-9._-]+)", href)
            if m:
                return m.group(1)
        comp = (ev.get("competitions") or [{}])[0]
        for od in comp.get("odds") or []:
            try:
                lg = od["moneyline"]["home"]["current"]["link"]["tracking"]["tags"]["league"]
                if lg:
                    return str(lg)
            except Exception:
                pass
        return "all"

    def _extrair_odds_espn(self, comp: Dict[str, Any]) -> Dict[str, Any]:
        odd_home = odd_draw = odd_away = None
        odds_list = comp.get("odds") or []
        if odds_list:
            od = odds_list[0]
            ml = od.get("moneyline") or {}
            # Prioriza odd de abertura/fechamento pré-live (open -> close -> current)
            for lado, key in (("home", "home"), ("away", "away"), ("draw", "draw")):
                node = ml.get(key) or {}
                raw = (
                    (node.get("open") or {}).get("odds")
                    or (node.get("close") or {}).get("odds")
                    or (node.get("current") or {}).get("odds")
                )
                val = parse_american_odd(raw)
                if lado == "home":
                    odd_home = val
                elif lado == "away":
                    odd_away = val
                else:
                    odd_draw = val
            if odd_draw is None and isinstance(od.get("drawOdds"), dict):
                odd_draw = parse_american_odd(od["drawOdds"].get("moneyLine"))
        return classificar_odds_1x2(odd_home, odd_draw, odd_away)

    def _extrair_stats_2t_espn(
        self,
        summary: Optional[Dict[str, Any]],
        comp_scoreboard: Dict[str, Any],
        home_name: str,
        away_name: str,
        home_id: int,
        away_id: int,
    ) -> Dict[str, Any]:
        stats = {
            "disponivel": False,
            "shots_on_target": {"home": 0, "away": 0, "total": 0},
            "big_chances": {"home": 0, "away": 0, "total": 0},
            "shots_inside_box": {"home": 0, "away": 0, "total": 0},
            "dangerous_attacks": {"home": 0, "away": 0, "total": 0},
            "total_shots": {"home": 0, "away": 0, "total": 0},
            "corners": {"home": 0, "away": 0, "total": 0},
        }

        # 1) Tenta extrair exatamente o 2º tempo via commentary minuto a minuto (quando disponível!)
        commentary = (summary or {}).get("commentary") or []
        comm_2t_eventos = 0
        h_low = home_name.lower()
        a_low = away_name.lower()
        h_short = h_low.split()[0] if h_low else ""
        a_short = a_low.split()[0] if a_low else ""

        for item in commentary:
            min_ev = parse_clock_minute((item.get("time") or {}).get("displayValue"))
            if min_ev < 46:
                continue
            comm_2t_eventos += 1
            text = str(item.get("text") or "")
            tl = text.lower()

            # Identifica qual time protagonizou o lance
            side: Optional[str] = None
            if f"({h_low})" in tl or h_low in tl:
                side = "home"
            elif f"({a_low})" in tl or a_low in tl:
                side = "away"
            elif h_short and len(h_short) >= 4 and f"({h_short}" in tl:
                side = "home"
            elif a_short and len(a_short) >= 4 and f"({a_short}" in tl:
                side = "away"
            if side is None:
                continue

            if "corner," in tl:
                stats["corners"][side] += 1
            elif tl.startswith("goal!") or "attempt saved" in tl:
                stats["shots_on_target"][side] += 1
                stats["total_shots"][side] += 1
                if any(k in tl for k in ("box", "six yard", "penalty", "close range", "very close")):
                    stats["shots_inside_box"][side] += 1
                if tl.startswith("goal!") or any(k in tl for k in ("six yard", "very close", "close range", "penalty")):
                    stats["big_chances"][side] += 1
            elif "attempt missed" in tl or "attempt blocked" in tl or "hits the" in tl:
                stats["total_shots"][side] += 1
                if any(k in tl for k in ("box", "six yard", "close range", "very close")):
                    stats["shots_inside_box"][side] += 1
                if any(k in tl for k in ("hits the bar", "hits the left post", "hits the right post", "six yard", "very close")):
                    stats["big_chances"][side] += 1

        if comm_2t_eventos >= 3 and (stats["total_shots"]["home"] + stats["total_shots"]["away"] > 0 or stats["corners"]["home"] + stats["corners"]["away"] > 0):
            stats["disponivel"] = True
            for k in ("shots_on_target", "big_chances", "shots_inside_box", "total_shots", "corners"):
                stats[k]["total"] = stats[k]["home"] + stats[k]["away"]
            stats["dangerous_attacks"]["home"] = stats["total_shots"]["home"] * 3 + stats["corners"]["home"] * 2
            stats["dangerous_attacks"]["away"] = stats["total_shots"]["away"] * 3 + stats["corners"]["away"] * 2
            stats["dangerous_attacks"]["total"] = stats["dangerous_attacks"]["home"] + stats["dangerous_attacks"]["away"]
            return stats

        # 2) Fallback: usa boxscore / scoreboard acumulado e estima proporção do 2ºT
        box_teams = ((summary or {}).get("boxscore") or {}).get("teams") or []
        if box_teams:
            stats["disponivel"] = True
            for t in box_teams:
                tid = parse_numeric_stat((t.get("team") or {}).get("id"))
                side = "home" if tid == home_id else ("away" if tid == away_id else None)
                if not side:
                    continue
                smap = {str(x.get("name") or ""): parse_numeric_stat(x.get("displayValue")) for x in (t.get("statistics") or [])}
                sot = smap.get("shotsOnTarget", 0)
                ts = smap.get("totalShots", 0)
                cor = smap.get("wonCorners", 0)
                stats["shots_on_target"][side] = max(1, int(round(sot * 0.55))) if sot > 0 else 0
                stats["total_shots"][side] = max(1, int(round(ts * 0.55))) if ts > 0 else 0
                stats["shots_inside_box"][side] = max(1, int(round(ts * 0.35))) if ts > 0 else 0
                stats["corners"][side] = max(1, int(round(cor * 0.55))) if cor > 0 else 0
                if sot >= 4:
                    stats["big_chances"][side] = 1
        else:
            for c in comp_scoreboard.get("competitors") or []:
                side = "home" if c.get("homeAway") == "home" else "away"
                smap = {str(x.get("name") or ""): parse_numeric_stat(x.get("displayValue")) for x in (c.get("statistics") or [])}
                if smap:
                    stats["disponivel"] = True
                    sot = smap.get("shotsOnTarget", 0)
                    ts = smap.get("totalShots", 0)
                    cor = smap.get("wonCorners", 0)
                    stats["shots_on_target"][side] = max(1, int(round(sot * 0.55))) if sot > 0 else 0
                    stats["total_shots"][side] = max(1, int(round(ts * 0.55))) if ts > 0 else 0
                    stats["shots_inside_box"][side] = max(1, int(round(ts * 0.35))) if ts > 0 else 0
                    stats["corners"][side] = max(1, int(round(cor * 0.55))) if cor > 0 else 0

        for k in ("shots_on_target", "big_chances", "shots_inside_box", "total_shots", "corners"):
            stats[k]["total"] = stats[k]["home"] + stats[k]["away"]
        stats["dangerous_attacks"]["home"] = stats["total_shots"]["home"] * 3 + stats["corners"]["home"] * 2
        stats["dangerous_attacks"]["away"] = stats["total_shots"]["away"] * 3 + stats["corners"]["away"] * 2
        stats["dangerous_attacks"]["total"] = stats["dangerous_attacks"]["home"] + stats["dangerous_attacks"]["away"]
        return stats

    def _extrair_vermelhos_espn(self, summary: Optional[Dict[str, Any]], home_id: int) -> Dict[str, Any]:
        res: Dict[str, Any] = {"total": 0, "home": 0, "away": 0, "eventos": []}
        for ke in (summary or {}).get("keyEvents") or []:
            txt = str((ke.get("type") or {}).get("text") or "").lower()
            if "red card" not in txt:
                continue
            tid = parse_numeric_stat((ke.get("team") or {}).get("id"))
            lado = "home" if tid == home_id else "away"
            minuto = parse_clock_minute((ke.get("clock") or {}).get("displayValue"))
            parts = ke.get("participants") or []
            jogador = ((parts[0].get("athlete") or {}).get("displayName") if parts else None) or "Jogador"
            res[lado] += 1
            res["total"] += 1
            res["eventos"].append(
                {
                    "lado": lado,
                    "minuto": minuto if minuto > 0 else None,
                    "jogador": jogador,
                    "tipo": "vermelho_direto",
                }
            )
        return res

    def _montar_historico_espn(
        self,
        team_id: int,
        league_slug: str,
        last_five_block: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        cache_key = f"espn:hist:{team_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached

        jogos: List[Tuple[int, int, bool]] = []  # (gols_home, gols_away, is_team_home)

        # 1) Tenta buscar até 10 jogos finalizados no schedule da temporada
        if league_slug and league_slug != "all":
            sched = self._get_json(f"{ESPN_BASE_URL}/{league_slug}/teams/{team_id}/schedule?fixture=false")
            if sched and isinstance(sched.get("events"), list):
                concluidos = []
                for ev in sched["events"]:
                    c = (ev.get("competitions") or [{}])[0]
                    if ((c.get("status") or {}).get("type") or {}).get("completed"):
                        concluidos.append(ev)
                for ev in reversed(concluidos[-10:]):
                    c = (ev.get("competitions") or [{}])[0]
                    comps = c.get("competitors") or []
                    if len(comps) == 2:
                        h = next((x for x in comps if x.get("homeAway") == "home"), comps[0])
                        a = next((x for x in comps if x.get("homeAway") == "away"), comps[1])
                        hg = parse_numeric_stat((h.get("score") or {}).get("value") if isinstance(h.get("score"), dict) else h.get("score"))
                        ag = parse_numeric_stat((a.get("score") or {}).get("value") if isinstance(a.get("score"), dict) else a.get("score"))
                        is_h = parse_numeric_stat((h.get("team") or {}).get("id")) == team_id
                        jogos.append((hg, ag, is_h))

        # 2) Fallback/complemento imediato com lastFiveGames já retornado no summary (zero requests extras!)
        if len(jogos) < 5 and last_five_block:
            jogos = []
            for ev in reversed((last_five_block.get("events") or [])[-10:]):
                hg = parse_numeric_stat(ev.get("homeTeamScore"))
                ag = parse_numeric_stat(ev.get("awayTeamScore"))
                is_h = parse_numeric_stat(ev.get("homeTeamId")) == team_id
                jogos.append((hg, ag, is_h))

        if not jogos:
            vazio = {
                "jogos_analisados": 0,
                "media_gols_10j": 0.0,
                "pct_gol_2t": 0.0,
                "pct_gol_61_plus": 0.0,
                "ultimos_5_placares": [],
                "ultimos_5_travados": 0,
                "media_gols_sofridos_5j": 0.0,
                "origem_gol_61": "indisponivel",
            }
            self.cache.set(cache_key, vazio, 10 * 60)
            return vazio

        total_gols = 0
        est_2t = 0.0
        est_61 = 0.0
        ult5: List[str] = []
        trav5 = 0
        sofr5 = 0

        for idx, (hg, ag, is_h) in enumerate(jogos[:10]):
            g = hg + ag
            total_gols += g
            if idx < 5:
                ult5.append(f"{hg}-{ag}")
                if g <= 1:
                    trav5 += 1
                sofr5 += ag if is_h else hg
            # Distribuição empírica de gols no 2ºT (quando só há placar final)
            if g == 0:
                p2t = 0.0
            elif g == 1:
                p2t = 0.57
            elif g == 2:
                p2t = 0.82
            else:
                p2t = 0.94
            est_2t += p2t
            est_61 += p2t * 0.75

        n = len(jogos[:10])
        n5 = min(5, n)
        res = {
            "jogos_analisados": n,
            "media_gols_10j": round(total_gols / n, 2),
            "pct_gol_2t": round((est_2t / n) * 100.0, 1),
            "pct_gol_61_plus": round((est_61 / n) * 100.0, 1),
            "ultimos_5_placares": ult5,
            "ultimos_5_travados": trav5,
            "media_gols_sofridos_5j": round(sofr5 / n5, 2) if n5 > 0 else 0.0,
            "origem_gol_61": "distribuicao_espn",
        }
        self.cache.set(cache_key, res, CACHE_TTL_STATIC_SECONDS)
        return res

    def _enriquecer_evento_espn(self, ev: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        try:
            event_id = int(ev["id"])
            comp = (ev.get("competitions") or [{}])[0]
            comps = comp.get("competitors") or []
            if len(comps) < 2:
                return None

            home_c = next((x for x in comps if x.get("homeAway") == "home"), comps[0])
            away_c = next((x for x in comps if x.get("homeAway") == "away"), comps[1])
            h_team = home_c.get("team") or {}
            a_team = away_c.get("team") or {}
            hid = int(h_team.get("id") or 0)
            aid = int(a_team.get("id") or 0)
            h_nome = h_team.get("displayName") or h_team.get("name") or "Mandante"
            a_nome = a_team.get("displayName") or a_team.get("name") or "Visitante"
            hg = parse_numeric_stat(home_c.get("score"))
            ag = parse_numeric_stat(away_c.get("score"))

            status = ev.get("status") or {}
            st_type = status.get("type") or {}
            minuto = parse_clock_minute(status.get("displayClock") or st_type.get("shortDetail"))
            state = str(st_type.get("state") or "in").lower()
            status_tipo = "finished" if state == "post" else "inprogress"

            league_slug = self._extrair_slug_liga(ev)
            with self._map_lock:
                self._event_league_map[event_id] = league_slug

            summary = self._get_json(f"{ESPN_BASE_URL}/{league_slug}/summary?event={event_id}") if league_slug != "all" else None
            if summary is None:
                summary = self._get_json(f"{ESPN_BASE_URL}/all/summary?event={event_id}")

            liga_nome = (
                (((summary or {}).get("header") or {}).get("league") or {}).get("name")
                or (ev.get("season") or {}).get("slug")
                or league_slug.upper()
            )

            # Localiza blocos lastFiveGames no summary
            lf_list = (summary or {}).get("lastFiveGames") or []
            lf_home = next((x for x in lf_list if parse_numeric_stat((x.get("team") or {}).get("id")) == hid), None)
            lf_away = next((x for x in lf_list if parse_numeric_stat((x.get("team") or {}).get("id")) == aid), None)

            odds = self._extrair_odds_espn(comp)
            if not odds["disponivel"] and summary and isinstance(summary.get("pickcenter"), list) and summary["pickcenter"]:
                # Fallback de odds se disponível no summary
                odds = self._extrair_odds_espn({"odds": summary["pickcenter"]})

            stats_2t = self._extrair_stats_2t_espn(summary, comp, h_nome, a_nome, hid, aid)
            vermelhos = self._extrair_vermelhos_espn(summary, hid)
            hist_h = self._montar_historico_espn(hid, league_slug, lf_home)
            hist_a = self._montar_historico_espn(aid, league_slug, lf_away)

            return {
                "fonte": "espn",
                "event_id": event_id,
                "minuto": minuto,
                "status_descricao": st_type.get("shortDetail") or "2nd half",
                "status_tipo": status_tipo,
                "liga": str(liga_nome),
                "pais": "",
                "mandante": {"id": hid, "nome": h_nome, "nome_curto": h_team.get("shortDisplayName") or h_nome, "gols": hg},
                "visitante": {"id": aid, "nome": a_nome, "nome_curto": a_team.get("shortDisplayName") or a_nome, "gols": ag},
                "placar": f"{hg}-{ag}",
                "total_gols_atual": hg + ag,
                "odds_pre": odds,
                "estatisticas_2t": stats_2t,
                "cartoes_vermelhos": vermelhos,
                "historico": {"home": hist_h, "away": hist_a},
                "coletado_em": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:
            logger.debug("Erro enriquecer ESPN %s: %s", ev.get("id"), exc)
            return None

    def obter_partida_por_id(self, event_id: int) -> Optional[Dict[str, Any]]:
        with self._map_lock:
            league_slug = self._event_league_map.get(event_id, "all")
        summary = self._get_json(f"{ESPN_BASE_URL}/{league_slug}/summary?event={event_id}")
        if not summary:
            summary = self._get_json(f"{ESPN_BASE_URL}/all/summary?event={event_id}")
        if not summary or not isinstance(summary.get("header"), dict):
            return None

        header = summary["header"]
        comp = (header.get("competitions") or [{}])[0]
        ev_mock = {
            "id": str(event_id),
            "competitions": [comp],
            "status": comp.get("status") or {},
            "links": header.get("links") or [],
        }
        return self._enriquecer_evento_espn(ev_mock)

    def coletar_partidas_janela(self) -> Dict[str, Any]:
        inicio = time.perf_counter()
        data = self._get_json(f"{ESPN_BASE_URL}/all/scoreboard")
        if data is None:
            return {
                "fonte": "espn",
                "fonte_label": "ESPN Pública",
                "partidas": [],
                "total_ao_vivo": 0,
                "total_janela_2t": 0,
                "duracao_ms": int((time.perf_counter() - inicio) * 1000),
                "cache": self.cache.stats(),
                "erro": "Falha ao consultar API pública da ESPN (/soccer/all/scoreboard).",
                "atualizado_em": datetime.now(timezone.utc).isoformat(),
            }

        events = data.get("events") or []
        ao_vivo = []
        filtrados = []
        for ev in events:
            status = ev.get("status") or {}
            st_type = status.get("type") or {}
            if str(st_type.get("state") or "").lower() != "in":
                continue
            ao_vivo.append(ev)
            period = int(status.get("period") or 0)
            minuto = parse_clock_minute(status.get("displayClock") or st_type.get("shortDetail"))
            desc = str(st_type.get("shortDetail") or "").lower()
            if desc != "ht" and (period == 2 or 53 <= minuto <= 80) and 53 <= minuto <= 80:
                filtrados.append(ev)

        partidas: List[Dict[str, Any]] = []
        if filtrados:
            with ThreadPoolExecutor(max_workers=min(self.max_workers, len(filtrados))) as pool:
                for fut in as_completed([pool.submit(self._enriquecer_evento_espn, ev) for ev in filtrados]):
                    item = fut.result()
                    if item is not None:
                        partidas.append(item)

        partidas.sort(key=lambda p: (p["minuto"], p["liga"]))
        return {
            "fonte": "espn",
            "fonte_label": "ESPN Pública",
            "partidas": partidas,
            "total_ao_vivo": len(ao_vivo),
            "total_janela_2t": len(partidas),
            "duracao_ms": int((time.perf_counter() - inicio) * 1000),
            "cache": self.cache.stats(),
            "erro": None,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        }


# ==============================================================================
# 4. ORQUESTRADOR MULTI-FONTE (FALLBACK AUTOMÁTICO)
# ==============================================================================
class ColetorMultiFonte:
    """
    Orquestra as 3 fontes com fallback automático transparente:
    - Modo 'auto': Sofascore (se não estiver em cooldown 403) -> API-Football (se chave configurada) -> ESPN Pública (grátis)
    - Modos manuais: 'sofascore', 'api_football', 'espn'
    """

    def __init__(self, max_workers: int = 8) -> None:
        self.cache = TTLCache()
        self.sofascore = ColetorSofascore(cache=self.cache, max_workers=max_workers)
        self.api_football = ColetorApiFootball(cache=self.cache, max_workers=max_workers)
        self.espn = ColetorESPN(cache=self.cache, max_workers=max_workers)
        self._event_source_map: Dict[int, str] = {}
        self._map_lock = threading.Lock()

    def _registrar_fontes_eventos(self, partidas: List[Dict[str, Any]], fonte: str) -> None:
        with self._map_lock:
            for p in partidas:
                self._event_source_map[int(p["event_id"])] = fonte

    def coletar_partidas_janela(self, fonte_preferida: str = "auto") -> Dict[str, Any]:
        pref = (fonte_preferida or "auto").strip().lower()
        avisos: List[str] = []

        if pref == "sofascore":
            res = self.sofascore.coletar_partidas_janela()
            self._registrar_fontes_eventos(res["partidas"], "sofascore")
            res["aviso_fallback"] = None
            return res

        if pref == "api_football":
            res = self.api_football.coletar_partidas_janela()
            self._registrar_fontes_eventos(res["partidas"], "api_football")
            res["aviso_fallback"] = None
            return res

        if pref == "espn":
            res = self.espn.coletar_partidas_janela()
            self._registrar_fontes_eventos(res["partidas"], "espn")
            res["aviso_fallback"] = None
            return res

        # MODO AUTO (Cascata Inteligente):
        # 1) Sofascore (pula silenciosamente se estiver no cooldown de 15 min após 403)
        if not self.sofascore.em_cooldown():
            res_sofa = self.sofascore.coletar_partidas_janela()
            if res_sofa["erro"] is None:
                self._registrar_fontes_eventos(res_sofa["partidas"], "sofascore")
                res_sofa["aviso_fallback"] = None
                return res_sofa
            avisos.append(res_sofa["erro"])
        else:
            mins_rest = max(1, int((self.sofascore.blocked_until_ts - time.time()) // 60) + 1)
            avisos.append(f"Sofascore em pausa anti-403 ({mins_rest} min restantes).")

        # 2) API-Football (se chave configurada)
        if self.api_football.configurado():
            res_af = self.api_football.coletar_partidas_janela()
            if res_af["erro"] is None:
                self._registrar_fontes_eventos(res_af["partidas"], "api_football")
                res_af["aviso_fallback"] = " | ".join(avisos) if avisos else None
                return res_af
            avisos.append(res_af["erro"])

        # 3) ESPN Pública (sempre gratuita e sem bloqueio em nuvem!)
        res_espn = self.espn.coletar_partidas_janela()
        if res_espn["erro"] is None:
            self._registrar_fontes_eventos(res_espn["partidas"], "espn")
            res_espn["aviso_fallback"] = " | ".join(avisos) if avisos else None
            return res_espn

        avisos.append(res_espn["erro"])
        res_espn["erro"] = "Todas as fontes falharam: " + " | ".join(avisos)
        res_espn["aviso_fallback"] = None
        return res_espn

    def obter_partida_por_id(self, event_id: int) -> Optional[Dict[str, Any]]:
        with self._map_lock:
            src = self._event_source_map.get(event_id)

        if src == "espn":
            return self.espn.obter_partida_por_id(event_id)
        if src == "api_football":
            return self.api_football.obter_partida_por_id(event_id)
        if src == "sofascore":
            return self.sofascore.obter_partida_por_id(event_id)

        # Heurística quando não está no mapa (ex: aposta antiga após reiniciar servidor)
        if event_id >= 400_000_000:
            p = self.espn.obter_partida_por_id(event_id)
            if p:
                return p
        if not self.sofascore.em_cooldown():
            p = self.sofascore.obter_partida_por_id(event_id)
            if p:
                return p
        if self.api_football.configurado():
            p = self.api_football.obter_partida_por_id(event_id)
            if p:
                return p
        return self.espn.obter_partida_por_id(event_id)

    def obter_status_evento_simples(self, event_id: int) -> Optional[Dict[str, Any]]:
        """Retorna {status_tipo, total_gols, placar} para liquidação automática multi-fonte."""
        p = self.obter_partida_por_id(event_id)
        if not p:
            return None
        return {
            "status_tipo": p.get("status_tipo", "inprogress"),
            "total_gols": int(p.get("total_gols_atual") or 0),
            "placar": p.get("placar") or "0-0",
        }
