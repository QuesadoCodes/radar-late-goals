"""
coletor_live.py
Coletor gratuito e ilimitado para o Radar Late Goals (60' & 70')
utilizando os endpoints JSON públicos do Sofascore via curl_cffi com cache inteligente.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from curl_cffi import requests as cffi_requests

logger = logging.getLogger("radar_late_goals.coletor")

SOFASCORE_BASE_URL = "https://www.sofascore.com/api/v1"
SOFASCORE_FALLBACK_URL = "https://api.sofascore.com/api/v1"
SOFASCORE_PROXY = os.environ.get("SOFASCORE_PROXY", "").strip() or None
DEFAULT_HEADERS = {
    "Referer": "https://www.sofascore.com/",
    "Origin": "https://www.sofascore.com",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
    "Cache-Control": "no-cache",
    "Pragma": "no-cache",
}

CACHE_TTL_STATIC_SECONDS = 30 * 60  # 30 minutos para odds pré-jogo e histórico de times
CACHE_TTL_FINISHED_INCIDENTS_SECONDS = 6 * 60 * 60  # Jogos finalizados não mudam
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


def parse_numeric_stat(value: Any) -> int:
    """Extrai inteiro de um campo estatístico do Sofascore."""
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


class ColetorSofascore:
    """Cliente de coleta ao vivo do Sofascore com sessões thread-local e cache inteligente."""

    def __init__(self, max_workers: int = 8) -> None:
        self.max_workers = max_workers
        self.cache = TTLCache()
        self._thread_local = threading.local()
        self.last_status_code: Optional[int] = None

    def _get_session(self) -> cffi_requests.Session:
        session = getattr(self._thread_local, "session", None)
        if session is None:
            session = cffi_requests.Session(impersonate="chrome")
            session.headers.update(DEFAULT_HEADERS)
            if SOFASCORE_PROXY:
                session.proxies = {"http": SOFASCORE_PROXY, "https": SOFASCORE_PROXY}
            self._thread_local.session = session
        return session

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
                if resp.status_code in (403, 429) and attempt < retries:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                logger.debug("Sofascore HTTP %s em %s", resp.status_code, path)
                return None
            except Exception as exc:
                last_error = exc
                if attempt < retries:
                    time.sleep(0.25)
        if last_error:
            logger.debug("Erro ao consultar %s: %s", path, last_error)
        return None

    def obter_jogos_ao_vivo(self) -> Tuple[List[Dict[str, Any]], int, Optional[str]]:
        """
        Busca todos os jogos de futebol ao vivo e filtra os do 2º tempo / janela 53'–80'.
        Retorna: (eventos_filtrados, total_ao_vivo, erro_opcional)
        """
        data = self._get_json("/sport/football/events/live", retries=2)
        if data is None:
            if self.last_status_code == 403:
                return (
                    [],
                    0,
                    "Sofascore retornou HTTP 403 (bloqueio de IP do servidor na nuvem). "
                    "Configure a variável de ambiente SOFASCORE_PROXY ou rode localmente.",
                )
            return [], 0, f"Falha ao consultar API pública do Sofascore (/events/live, status={self.last_status_code})."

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
            in_target_window = 53 <= minuto <= 80

            # Filtra partidas no 2º tempo na janela operacional (53' a 80')
            # Mantém também partidas marcadas como "2nd half" cujo minuto calculado esteja entre 53' e 80'
            if is_second_half and in_target_window:
                event["_minuto_calculado"] = minuto
                filtrados.append(event)
            elif not is_second_half and in_target_window and status_desc.lower() not in ("halftime", "1st half"):
                event["_minuto_calculado"] = minuto
                filtrados.append(event)

        return filtrados, total_live, None

    def obter_odds_pre_jogo(self, event_id: int) -> Dict[str, Any]:
        """Obtém e classifica odds pré-jogo 1X2 (cache de 30 minutos)."""
        cache_key = f"odds:{event_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached

        resultado: Dict[str, Any] = {
            "disponivel": False,
            "home": None,
            "draw": None,
            "away": None,
            "favorito_lado": None,
            "favorito_odd": None,
            "classificacao": "parelho",
            "classificacao_label": "Jogo Parelho / Sem Favorito Claro",
        }

        data = self._get_json(f"/event/{event_id}/odds/1/all")
        if data and isinstance(data.get("markets"), list):
            mercados = data["markets"]
            mercado_1x2 = None

            # Prioriza mercado Full time pré-live (isLive == False)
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
                choices = mercado_1x2.get("choices") or []
                odd_home = odd_draw = odd_away = None
                for ch in choices:
                    name = str(ch.get("name") or "").strip().upper()
                    odd_val = parse_fractional_odd(
                        ch.get("initialFractionalValue") or ch.get("fractionalValue")
                    )
                    if odd_val is None:
                        odd_val = parse_fractional_odd(ch.get("fractionalValue"))
                    if name == "1":
                        odd_home = odd_val
                    elif name == "X":
                        odd_draw = odd_val
                    elif name == "2":
                        odd_away = odd_val

                if odd_home is not None and odd_away is not None:
                    resultado["disponivel"] = True
                    resultado["home"] = odd_home
                    resultado["draw"] = odd_draw
                    resultado["away"] = odd_away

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

        self.cache.set(cache_key, resultado, CACHE_TTL_STATIC_SECONDS)
        return resultado

    def obter_estatisticas_2t(self, event_id: int) -> Dict[str, Any]:
        """Consulta em tempo real as estatísticas do período '2ND' da partida."""
        stats = {
            "disponivel": False,
            "shots_on_target": {"home": 0, "away": 0, "total": 0},
            "big_chances": {"home": 0, "away": 0, "total": 0},
            "shots_inside_box": {"home": 0, "away": 0, "total": 0},
            "dangerous_attacks": {"home": 0, "away": 0, "total": 0},
            "total_shots": {"home": 0, "away": 0, "total": 0},
            "corners": {"home": 0, "away": 0, "total": 0},
        }

        data = self._get_json(f"/event/{event_id}/statistics")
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
                h_val = parse_numeric_stat(
                    item.get("homeValue") if item.get("homeValue") is not None else item.get("home")
                )
                a_val = parse_numeric_stat(
                    item.get("awayValue") if item.get("awayValue") is not None else item.get("away")
                )
                stats[target] = {"home": h_val, "away": a_val, "total": h_val + a_val}

        return stats

    def obter_cartoes_vermelhos(self, event_id: int) -> Dict[str, Any]:
        """Consulta em tempo real os incidentes da partida para detectar expulsões."""
        resultado: Dict[str, Any] = {
            "total": 0,
            "home": 0,
            "away": 0,
            "eventos": [],
        }

        data = self._get_json(f"/event/{event_id}/incidents")
        if not data or not isinstance(data.get("incidents"), list):
            return resultado

        for inc in data["incidents"]:
            if str(inc.get("incidentType") or "").lower() != "card":
                continue
            inc_class = str(inc.get("incidentClass") or "").lower()
            if inc_class not in ("red", "yellowred"):
                continue

            is_home = bool(inc.get("isHome"))
            lado = "home" if is_home else "away"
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

        # Ordena cronologicamente
        resultado["eventos"].sort(key=lambda x: x["minuto"] if x["minuto"] is not None else 999)
        return resultado

    def _teve_gol_apos_60_por_incidentes(self, hist_event_id: int) -> Optional[bool]:
        """Verifica em incidentes de uma partida finalizada se houve gol no minuto >= 61'."""
        cache_key = f"hist_gol61:{hist_event_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached

        data = self._get_json(f"/event/{hist_event_id}/incidents", retries=0)
        if not data or not isinstance(data.get("incidents"), list):
            return None

        teve_61 = False
        for inc in data["incidents"]:
            if str(inc.get("incidentType") or "").lower() == "goal":
                t = inc.get("time")
                if isinstance(t, (int, float)) and int(t) >= 61:
                    teve_61 = True
                    break

        self.cache.set(cache_key, teve_61, CACHE_TTL_FINISHED_INCIDENTS_SECONDS)
        return teve_61

    def obter_historico_time(self, team_id: int, verificar_minutos_reais: bool = True) -> Dict[str, Any]:
        """
        Obtém o histórico das últimas 10 partidas finalizadas de um time (cache de 30 minutos):
        - Média de gols totais por partida (marcados + sofridos)
        - % de jogos com gol no 2º tempo
        - % de jogos com gol após os 60 minutos (61'+)
        - Lista dos últimos 5 placares (ex: ['2-1', '3-0', ...])
        - Média de gols sofridos nos últimos 5 jogos
        """
        cache_key = f"team_hist:{team_id}"
        hit, cached = self.cache.get(cache_key)
        if hit:
            return cached

        vazio: Dict[str, Any] = {
            "jogos_analisados": 0,
            "media_gols_10j": 0.0,
            "pct_gol_2t": 0.0,
            "pct_gol_61_plus": 0.0,
            "ultimos_5_placares": [],
            "ultimos_5_travados": 0,
            "media_gols_sofridos_5j": 0.0,
            "origem_gol_61": "indisponivel",
        }

        data = self._get_json(f"/team/{team_id}/events/last/0")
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
        # Mais recentes primeiro
        finalizados.sort(key=lambda ev: ev.get("startTimestamp") or 0, reverse=True)
        ultimos_10 = finalizados[:10]

        if not ultimos_10:
            self.cache.set(cache_key, vazio, 5 * 60)
            return vazio

        total_gols_10 = 0
        jogos_com_gol_2t = 0
        jogos_com_dados_2t = 0
        prob_acumulada_61 = 0.0
        jogos_verificados_reais = 0
        ultimos_5_placares: List[str] = []
        ultimos_5_travados = 0
        gols_sofridos_5 = 0

        for idx, ev in enumerate(ultimos_10):
            home_team = ev.get("homeTeam") or {}
            is_home = home_team.get("id") == team_id
            h_score = ev.get("homeScore") or {}
            a_score = ev.get("awayScore") or {}

            h_ft = int(h_score.get("normaltime") if h_score.get("normaltime") is not None else h_score.get("current", 0))
            a_ft = int(a_score.get("normaltime") if a_score.get("normaltime") is not None else a_score.get("current", 0))
            gols_jogo = h_ft + a_ft
            total_gols_10 += gols_jogo

            # Últimos 5 jogos: placares e gols sofridos
            if idx < 5:
                ultimos_5_placares.append(f"{h_ft}-{a_ft}")
                if gols_jogo <= 1:  # 0-0, 1-0 ou 0-1
                    ultimos_5_travados += 1
                gols_sofridos_5 += a_ft if is_home else h_ft

            # Gols no 2º tempo
            h_p2 = h_score.get("period2")
            a_p2 = a_score.get("period2")
            h_p1 = h_score.get("period1")
            a_p1 = a_score.get("period1")

            gols_2t: Optional[int] = None
            if h_p2 is not None and a_p2 is not None:
                gols_2t = max(0, int(h_p2) + int(a_p2))
            elif h_p1 is not None and a_p1 is not None:
                gols_2t = max(0, (h_ft - int(h_p1)) + (a_ft - int(a_p1)))

            if gols_2t is not None:
                jogos_com_dados_2t += 1
                if gols_2t > 0:
                    jogos_com_gol_2t += 1
                    # Tenta obter minuto exato nos 5 jogos mais recentes com gol no 2T para equilibrar precisão x velocidade
                    teve_61_real: Optional[bool] = None
                    if verificar_minutos_reais and idx < 5 and ev.get("id"):
                        teve_61_real = self._teve_gol_apos_60_por_incidentes(int(ev["id"]))
                    if teve_61_real is not None:
                        jogos_verificados_reais += 1
                        prob_acumulada_61 += 1.0 if teve_61_real else 0.0
                    else:
                        # Distribuição estatística empírica do futebol: ~72% dos gols do 2ºT ocorrem a partir dos 61'
                        prob_acumulada_61 += 1.0 - (0.28 ** gols_2t)
            else:
                # Fallback quando o campeonato não informa parciais de período
                if gols_jogo > 0:
                    jogos_com_dados_2t += 1
                    # Aproximação conservadora: ~55% dos jogos com 1 gol têm gol no 2T; >=2 gols quase sempre têm
                    p2t = 0.55 if gols_jogo == 1 else (0.82 if gols_jogo == 2 else 0.92)
                    jogos_com_gol_2t += p2t
                    prob_acumulada_61 += p2t * 0.72

        n = len(ultimos_10)
        n5 = min(5, n)
        denom_2t = jogos_com_dados_2t if jogos_com_dados_2t > 0 else n

        resultado = {
            "jogos_analisados": n,
            "media_gols_10j": round(total_gols_10 / n, 2),
            "pct_gol_2t": round((jogos_com_gol_2t / denom_2t) * 100.0, 1),
            "pct_gol_61_plus": round((prob_acumulada_61 / denom_2t) * 100.0, 1),
            "ultimos_5_placares": ultimos_5_placares,
            "ultimos_5_travados": ultimos_5_travados,
            "media_gols_sofridos_5j": round(gols_sofridos_5 / n5, 2) if n5 > 0 else 0.0,
            "origem_gol_61": "hibrido_real_estimado" if jogos_verificados_reais > 0 else "distribuicao_2t",
        }

        self.cache.set(cache_key, resultado, CACHE_TTL_STATIC_SECONDS)
        return resultado

    def enriquecer_partida(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Coleta dados estáticos (com cache) e dados ao vivo (tempo real) de uma partida."""
        try:
            event_id = int(event["id"])
            home_team = event.get("homeTeam") or {}
            away_team = event.get("awayTeam") or {}
            home_id = home_team.get("id")
            away_id = away_team.get("id")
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

            # Consultas em paralelo para esta partida: odds (cache), stats 2T (live), vermelhos (live), históricos (cache)
            odds = self.obter_odds_pre_jogo(event_id)
            stats_2t = self.obter_estatisticas_2t(event_id)
            vermelhos = self.obter_cartoes_vermelhos(event_id)
            hist_home = self.obter_historico_time(int(home_id))
            hist_away = self.obter_historico_time(int(away_id))

            return {
                "event_id": event_id,
                "minuto": minuto,
                "status_descricao": (event.get("status") or {}).get("description") or "2nd half",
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
                "odds_pre": odds,
                "estatisticas_2t": stats_2t,
                "cartoes_vermelhos": vermelhos,
                "historico": {
                    "home": hist_home,
                    "away": hist_away,
                },
                "sofascore_slug": event.get("slug") or "",
                "coletado_em": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:
            logger.debug("Erro ao enriquecer partida %s: %s", event.get("id"), exc)
            return None

    def obter_partida_por_id(self, event_id: int) -> Optional[Dict[str, Any]]:
        """Busca e enriquece uma partida específica pelo event_id em tempo real (mesmo após os 80')."""
        data = self._get_json(f"/event/{event_id}")
        if not data or not isinstance(data.get("event"), dict):
            return None
        ev = data["event"]
        ev["_minuto_calculado"] = calcular_minuto_evento(ev)
        enriquecida = self.enriquecer_partida(ev)
        if enriquecida is not None:
            status = ev.get("status") or {}
            enriquecida["status_tipo"] = str(status.get("type") or "").lower()
        return enriquecida

    def coletar_partidas_janela(self) -> Dict[str, Any]:
        """Executa uma varredura completa das partidas na janela 53'–80'."""
        inicio = time.perf_counter()
        eventos_filtrados, total_live, erro = self.obter_jogos_ao_vivo()

        partidas: List[Dict[str, Any]] = []
        if eventos_filtrados:
            workers = min(self.max_workers, max(1, len(eventos_filtrados)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(self.enriquecer_partida, ev) for ev in eventos_filtrados]
                for fut in as_completed(futures):
                    item = fut.result()
                    if item is not None:
                        partidas.append(item)

        partidas.sort(key=lambda p: (p["minuto"], p["liga"]))
        duracao_ms = int((time.perf_counter() - inicio) * 1000)

        return {
            "partidas": partidas,
            "total_ao_vivo": total_live,
            "total_janela_2t": len(partidas),
            "duracao_ms": duracao_ms,
            "cache": self.cache.stats(),
            "erro": erro,
            "atualizado_em": datetime.now(timezone.utc).isoformat(),
        }
