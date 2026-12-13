"""
main.py
Servidor FastAPI do Radar Late Goals (60' & 70').
Expõe endpoints para os radares 60' e 70', rastreamento automático de momentum,
acompanhamento de entradas (watchlist) e análise tática em tempo real (local ou Gemini IA).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import uvicorn
from curl_cffi import requests as cffi_requests
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from coletor_live import ColetorMultiFonte
from gestor_apostas import GestorApostas
from motor_padroes import (
    _calcular_precificacao,
    _calcular_score,
    _identificar_cenario,
    avaliar_momentum_e_veredito,
    avaliar_partida,
    processar_partidas,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("radar_late_goals.api")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def _carregar_env_local() -> None:
    """Carrega variáveis de um arquivo .env local na raiz do projeto (se existir)."""
    env_path = BASE_DIR / ".env"
    if not env_path.exists():
        return
    try:
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = val
    except Exception as exc:
        logger.warning("Não foi possível ler .env local: %s", exc)


_carregar_env_local()


def _ia_provider_ativo() -> Optional[str]:
    if os.environ.get("GROQ_API_KEY", "").strip():
        return "groq"
    if os.environ.get("GEMINI_API_KEY", "").strip():
        return "gemini"
    return None

app = FastAPI(
    title="Radar Late Goals (60' & 70')",
    description="Detecção ao vivo de entradas Late Goals (+1 gol) via Sofascore com cálculo de EV e análise tática.",
    version="1.2.0",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

coletor = ColetorMultiFonte(max_workers=8)
gestor_apostas = GestorApostas(BASE_DIR / "apostas_historico.json")
_scan_lock = threading.Lock()
_snapshots_lock = threading.Lock()

# Histórico de snapshots ao vivo por event_id para calcular deltas de momentum
_snapshots_por_jogo: Dict[int, List[Dict[str, Any]]] = {}
_ultimas_partidas_brutas: Dict[int, Dict[str, Any]] = {}
MAX_SNAPSHOTS_PER_EVENT = 50
SNAPSHOT_RETENTION_SEC = 3 * 60 * 60

_state: Dict[str, Any] = {
    "ultimo_ts": 0.0,
    "ultima_fonte_req": "auto",
    "varredura_ativa": False,
    "total_varreduras": 0,
    "dados": {
        "radar_60": [],
        "radar_70": [],
        "contadores": {
            "radar_60": 0,
            "radar_70": 0,
            "total_sinais": 0,
            "descartados_ou_fora_janela": 0,
        },
        "observacao": [],
        "status": {
            "online": True,
            "varredura_ativa": False,
            "fonte_ativa": "auto",
            "fonte_label": "Auto (Fallback)",
            "aviso_fallback": None,
            "api_football_ativa": bool(os.environ.get("API_FOOTBALL_KEY", "").strip()),
            "total_ao_vivo": 0,
            "total_janela_2t": 0,
            "duracao_ms": 0,
            "cache": {"total_entries": 0, "valid_entries": 0},
            "atualizado_em": None,
            "erro": None,
            "total_varreduras": 0,
            "ia_provider": _ia_provider_ativo(),
        },
    },
}

MIN_INTERVAL_BETWEEN_SCANS_SEC = 18.0


def _registrar_snapshot(partida: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Registra snapshot de estatísticas da partida em memória e limpa jogos antigos."""
    eid = int(partida["event_id"])
    now = time.time()
    stats = partida["estatisticas_2t"]
    snap = {
        "ts": now,
        "minuto": int(partida["minuto"]),
        "total_gols": int(partida["total_gols_atual"]),
        "placar": partida["placar"],
        "sot": int(stats["shots_on_target"]["total"]),
        "bc": int(stats["big_chances"]["total"]),
        "sib": int(stats["shots_inside_box"]["total"]),
        "total_shots": int(stats.get("total_shots", {}).get("total", 0)),
        "corners": int(stats.get("corners", {}).get("total", 0)),
        "vermelhos": int(partida["cartoes_vermelhos"]["total"]),
    }

    with _snapshots_lock:
        _ultimas_partidas_brutas[eid] = partida
        hist = _snapshots_por_jogo.setdefault(eid, [])
        if not hist or (now - hist[-1]["ts"]) >= 20.0 or hist[-1]["minuto"] != snap["minuto"] or hist[-1]["total_gols"] != snap["total_gols"]:
            hist.append(snap)
            if len(hist) > MAX_SNAPSHOTS_PER_EVENT:
                del hist[:-MAX_SNAPSHOTS_PER_EVENT]

        # Limpeza periódica de partidas antigas (> 3h sem atualização)
        if len(_snapshots_por_jogo) > 250:
            expirados = [k for k, v in _snapshots_por_jogo.items() if not v or (now - v[-1]["ts"]) > SNAPSHOT_RETENTION_SEC]
            for k in expirados:
                _snapshots_por_jogo.pop(k, None)
                _ultimas_partidas_brutas.pop(k, None)

        return list(hist)


def _obter_snapshots_copia() -> Dict[int, List[Dict[str, Any]]]:
    with _snapshots_lock:
        return {k: list(v) for k, v in _snapshots_por_jogo.items()}


def _executar_varredura_sincrona(forcar: bool = False, fonte: str = "auto") -> Dict[str, Any]:
    """Executa a varredura ao vivo protegida por lock para evitar duplicidade simultânea."""
    fonte_norm = (fonte or "auto").strip().lower()
    now = time.time()
    mesma_fonte = _state.get("ultima_fonte_req") == fonte_norm
    if not forcar and mesma_fonte and _state["ultimo_ts"] > 0 and (now - _state["ultimo_ts"]) < MIN_INTERVAL_BETWEEN_SCANS_SEC:
        return _state["dados"]

    with _scan_lock:
        now = time.time()
        mesma_fonte = _state.get("ultima_fonte_req") == fonte_norm
        if not forcar and mesma_fonte and _state["ultimo_ts"] > 0 and (now - _state["ultimo_ts"]) < MIN_INTERVAL_BETWEEN_SCANS_SEC:
            return _state["dados"]

        _state["varredura_ativa"] = True
        try:
            bruto = coletor.coletar_partidas_janela(fonte_preferida=fonte_norm)
            for partida in bruto["partidas"]:
                _registrar_snapshot(partida)

            snapshots_map = _obter_snapshots_copia()
            processado = processar_partidas(bruto["partidas"], snapshots_map=snapshots_map)

            _state["total_varreduras"] += 1
            _state["ultimo_ts"] = time.time()
            _state["ultima_fonte_req"] = fonte_norm

            payload = {
                "radar_60": processado["radar_60"],
                "radar_70": processado["radar_70"],
                "contadores": processado["contadores"],
                "observacao": processado["observacao"],
                "status": {
                    "online": bruto["erro"] is None,
                    "varredura_ativa": False,
                    "fonte_ativa": bruto.get("fonte", fonte_norm),
                    "fonte_label": bruto.get("fonte_label", fonte_norm),
                    "aviso_fallback": bruto.get("aviso_fallback"),
                    "api_football_ativa": coletor.api_football.configurado(),
                    "total_ao_vivo": bruto["total_ao_vivo"],
                    "total_janela_2t": bruto["total_janela_2t"],
                    "duracao_ms": bruto["duracao_ms"],
                    "cache": bruto["cache"],
                    "atualizado_em": bruto["atualizado_em"],
                    "erro": bruto["erro"],
                    "total_varreduras": _state["total_varreduras"],
                    "ia_provider": _ia_provider_ativo(),
                },
            }
            _state["dados"] = payload
            logger.info(
                "Varredura #%d [%s] concluída em %dms | Ao vivo: %d | Janela 53'-80': %d | Radar 60': %d | Radar 70': %d",
                _state["total_varreduras"],
                bruto.get("fonte_label", fonte_norm),
                bruto["duracao_ms"],
                bruto["total_ao_vivo"],
                bruto["total_janela_2t"],
                processado["contadores"]["radar_60"],
                processado["contadores"]["radar_70"],
            )
            return payload
        except Exception as exc:
            logger.exception("Erro inesperado na varredura: %s", exc)
            _state["dados"]["status"]["erro"] = f"Erro interno na varredura: {exc}"
            _state["dados"]["status"]["atualizado_em"] = datetime.now(timezone.utc).isoformat()
            return _state["dados"]
        finally:
            _state["varredura_ativa"] = False


def _atualizar_watchlist_sincrona(event_ids: List[int]) -> List[Dict[str, Any]]:
    """Atualiza em tempo real as partidas fixadas pelo usuário (mesmo após o minuto 78'/80')."""
    acompanhados: List[Dict[str, Any]] = []
    for eid in event_ids[:8]:
        partida = coletor.obter_partida_por_id(eid)
        if partida is None:
            with _snapshots_lock:
                partida = _ultimas_partidas_brutas.get(eid)
        if partida is None:
            continue

        snaps = _registrar_snapshot(partida)
        cenario, _ = _identificar_cenario(partida)
        score = None
        precificacao = None
        if cenario is not None:
            score, _ = _calcular_score(partida, cenario)
            radar_ref = "radar_60" if partida["minuto"] <= 67 else "radar_70"
            precificacao = _calcular_precificacao(partida, cenario, radar_ref)

        momentum = avaliar_momentum_e_veredito(
            partida,
            snapshots=snaps,
            cenario=cenario,
            precificacao=precificacao,
            score=score,
        )

        acompanhados.append(
            {
                "event_id": eid,
                "minuto": partida["minuto"],
                "status_descricao": partida.get("status_descricao", "2nd half"),
                "status_tipo": partida.get("status_tipo", "inprogress"),
                "liga": partida["liga"],
                "mandante": partida["mandante"],
                "visitante": partida["visitante"],
                "placar": partida["placar"],
                "total_gols_atual": partida["total_gols_atual"],
                "mercado_alvo": f"Mais de {partida['total_gols_atual'] + 0.5:.1f} Gols (Over Limite)",
                "score": score,
                "precificacao": precificacao,
                "estatisticas_2t": partida["estatisticas_2t"],
                "cartoes_vermelhos": partida["cartoes_vermelhos"],
                "momentum": momentum,
            }
        )
    return acompanhados


def _montar_prompt_ia(partida: Dict[str, Any], analise_base: Dict[str, Any]) -> str:
    contexto = {
        "jogo": f"{partida['mandante']['nome']} {partida['placar']} {partida['visitante']['nome']}",
        "liga": partida["liga"],
        "minuto": partida["minuto"],
        "odds_pre": partida["odds_pre"],
        "estatisticas_2t": partida["estatisticas_2t"],
        "cartoes_vermelhos": partida["cartoes_vermelhos"],
        "historico_home": partida["historico"]["home"],
        "historico_away": partida["historico"]["away"],
        "momentum_recente": analise_base["texto_momentum"],
        "deltas_recentes": analise_base["deltas"],
        "impacto_vermelho": analise_base["impacto_vermelho"],
    }
    return (
        "Você é um analista quantitativo de futebol ao vivo especialista em mercado de Late Goals (+0.5 gols limite). "
        "Analise os dados reais abaixo e responda em português do Brasil de forma objetiva (máximo 6 linhas, sem emojis): "
        "1) Ainda vale entrar agora ou é armadilha? "
        "2) Qual o impacto real do placar, da pressão recente e de eventual cartão vermelho (quem foi expulso)? "
        "3) Qual odd mínima ou condição de campo você exigiria antes de entrar?\n\n"
        f"DADOS JSON:\n{json.dumps(contexto, ensure_ascii=False)}"
    )


def _chamar_groq_analise(partida: Dict[str, Any], analise_base: Dict[str, Any]) -> Optional[str]:
    """
    Se GROQ_API_KEY estiver configurada (no ambiente ou no arquivo .env),
    gera análise tática ultrarrápida via Groq API (plano gratuito).
    """
    api_key = os.environ.get("GROQ_API_KEY", "").strip()
    if not api_key:
        return None

    modelo = os.environ.get("GROQ_MODEL", "llama-3.3-70b-versatile").strip()
    url = "https://api.groq.com/openai/v1/chat/completions"
    prompt = _montar_prompt_ia(partida, analise_base)

    try:
        resp = cffi_requests.post(
            url,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": modelo,
                "temperature": 0.2,
                "max_tokens": 320,
                "messages": [
                    {
                        "role": "system",
                        "content": "Você é um especialista objetivo em análise quantitativa de futebol ao vivo (Late Goals). Nunca invente dados que não estejam no JSON.",
                    },
                    {"role": "user", "content": prompt},
                ],
            },
            timeout=12,
        )
        if resp.status_code == 200:
            body = resp.json()
            choices = body.get("choices") or []
            if choices:
                texto = str(((choices[0].get("message") or {}).get("content")) or "").strip()
                if texto:
                    return texto
        else:
            logger.warning("Groq API retornou HTTP %s: %s", resp.status_code, resp.text[:200])
    except Exception as exc:
        logger.warning("Falha ao consultar Groq API: %s", exc)
    return None


def _chamar_gemini_analise(partida: Dict[str, Any], analise_base: Dict[str, Any]) -> Optional[str]:
    """Fallback opcional: se GEMINI_API_KEY estiver configurada, consulta o Google Gemini."""
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        return None

    modelo = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={api_key}"
    prompt = _montar_prompt_ia(partida, analise_base)

    try:
        resp = cffi_requests.post(
            url,
            json={"contents": [{"parts": [{"text": prompt}]}]},
            timeout=12,
        )
        if resp.status_code == 200:
            body = resp.json()
            cands = body.get("candidates") or []
            if cands:
                parts = (cands[0].get("content") or {}).get("parts") or []
                texto = "".join(str(p.get("text") or "") for p in parts).strip()
                if texto:
                    return texto
        else:
            logger.warning("Gemini API retornou HTTP %s", resp.status_code)
    except Exception as exc:
        logger.warning("Falha ao consultar Gemini API: %s", exc)
    return None


def _analisar_partida_sincrona(event_id: int) -> Dict[str, Any]:
    """Busca dados mais recentes da partida e executa análise tática em tempo real."""
    partida = coletor.obter_partida_por_id(event_id)
    if partida is None:
        with _snapshots_lock:
            partida = _ultimas_partidas_brutas.get(event_id)
    if partida is None:
        raise HTTPException(status_code=404, detail=f"Partida {event_id} não encontrada no Sofascore ao vivo.")

    snaps = _registrar_snapshot(partida)
    avaliacao = avaliar_partida(partida, snapshots=snaps)
    cenario, _ = _identificar_cenario(partida)

    score = avaliacao.get("score")
    precificacao = avaliacao.get("precificacao")
    if precificacao is None and cenario is not None:
        radar_ref = "radar_60" if partida["minuto"] <= 67 else "radar_70"
        precificacao = _calcular_precificacao(partida, cenario, radar_ref)

    momentum = avaliar_momentum_e_veredito(
        partida,
        snapshots=snaps,
        cenario=cenario,
        precificacao=precificacao,
        score=score,
    )

    parecer = dict(momentum["parecer_tatico"])
    texto_groq = _chamar_groq_analise(partida, momentum)
    if texto_groq:
        parecer["origem"] = "groq_ia"
        parecer["texto_ia"] = texto_groq
    else:
        texto_gemini = _chamar_gemini_analise(partida, momentum)
        if texto_gemini:
            parecer["origem"] = "gemini_ia"
            parecer["texto_ia"] = texto_gemini

    return {
        "event_id": event_id,
        "minuto": partida["minuto"],
        "jogo": f"{partida['mandante']['nome']} {partida['placar']} {partida['visitante']['nome']}",
        "liga": partida["liga"],
        "placar": partida["placar"],
        "score": score,
        "precificacao": precificacao,
        "momentum": momentum,
        "parecer": parecer,
        "analisado_em": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    return FileResponse(str(index_path))


@app.get("/api/radares")
async def get_radares(
    forcar: bool = Query(default=False, description="Força nova varredura ignorando intervalo mínimo"),
    fonte: str = Query(default="auto", description="auto, sofascore, api_football ou espn"),
    cenario: Optional[str] = Query(default=None, description="Filtra por cenário"),
    watchlist: Optional[str] = Query(default=None, description="IDs de partidas acompanhadas separados por vírgula"),
) -> JSONResponse:
    dados = await asyncio.to_thread(_executar_varredura_sincrona, forcar, fonte)

    acompanhados: List[Dict[str, Any]] = []
    if watchlist:
        ids = []
        for token in watchlist.split(","):
            token = token.strip()
            if token.isdigit():
                ids.append(int(token))
        if ids:
            acompanhados = await asyncio.to_thread(_atualizar_watchlist_sincrona, ids)

    apostados_ids = gestor_apostas.event_ids_apostados_hoje()

    if not cenario or cenario == "todos":
        return JSONResponse(content={**dados, "acompanhados": acompanhados, "apostados_ids": apostados_ids})

    r60 = [j for j in dados["radar_60"] if j["cenario"]["filtro"] == cenario]
    r70 = [j for j in dados["radar_70"] if j["cenario"]["filtro"] == cenario]
    filtrado = {
        **dados,
        "radar_60": r60,
        "radar_70": r70,
        "acompanhados": acompanhados,
        "apostados_ids": apostados_ids,
        "contadores": {
            **dados["contadores"],
            "radar_60": len(r60),
            "radar_70": len(r70),
            "total_sinais": len(r60) + len(r70),
        },
    }
    return JSONResponse(content=filtrado)


def _liquidar_pendentes_sincrono() -> Dict[str, Any]:
    """Consulta na fonte do evento (Sofascore/API-Football/ESPN) as apostas pendentes e liquida GREEN/RED."""
    pendentes = gestor_apostas.listar_pendentes_com_event_id()
    atualizadas: List[Dict[str, Any]] = []

    for ap in pendentes:
        eid = int(ap["event_id"])
        info = coletor.obter_status_evento_simples(eid)
        if not info:
            continue
        status_type = str(info.get("status_tipo") or "").lower()
        total_atual = int(info.get("total_gols") or 0)
        placar_atual = str(info.get("placar") or "0-0")
        gols_entrada = int(ap.get("total_gols_entrada") or 0)

        novo_status = None
        if total_atual > gols_entrada:
            novo_status = "green"
        elif status_type == "finished" and total_atual <= gols_entrada:
            novo_status = "red"
        elif status_type in ("canceled", "postponed", "abandoned"):
            novo_status = "void"

        if novo_status:
            upd = gestor_apostas.atualizar_aposta(
                ap["id"],
                {"status": novo_status, "placar_final": placar_atual},
            )
            if upd:
                atualizadas.append(upd)

    return {
        "conferidas": len(pendentes),
        "liquidadas": len(atualizadas),
        "detalhes": atualizadas,
    }


@app.get("/api/apostas")
async def get_apostas(
    periodo: str = Query(default="tudo", description="hoje, 7d, 30d, mes, tudo, custom"),
    data_inicio: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    data_fim: Optional[str] = Query(default=None, description="YYYY-MM-DD"),
    status: Optional[str] = Query(default="todos", description="todos, pendente, green, red, void"),
) -> JSONResponse:
    resultado = gestor_apostas.consultar_historico(
        periodo=periodo,
        data_inicio=data_inicio,
        data_fim=data_fim,
        status=status,
    )
    return JSONResponse(content=resultado)


@app.post("/api/apostas")
async def post_aposta(payload: Dict[str, Any] = Body(...)) -> JSONResponse:
    try:
        criada = gestor_apostas.registrar_aposta(payload)
        return JSONResponse(content=criada, status_code=201)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.patch("/api/apostas/{bet_id}")
async def patch_aposta(bet_id: str, payload: Dict[str, Any] = Body(...)) -> JSONResponse:
    atualizada = gestor_apostas.atualizar_aposta(bet_id, payload)
    if atualizada is None:
        raise HTTPException(status_code=404, detail="Aposta não encontrada.")
    return JSONResponse(content=atualizada)


@app.delete("/api/apostas/{bet_id}")
async def delete_aposta(bet_id: str) -> JSONResponse:
    ok = gestor_apostas.remover_aposta(bet_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Aposta não encontrada.")
    return JSONResponse(content={"removida": True, "id": bet_id})


@app.post("/api/apostas/liquidar")
async def post_liquidar_apostas() -> JSONResponse:
    res = await asyncio.to_thread(_liquidar_pendentes_sincrono)
    return JSONResponse(content=res)


@app.post("/api/analisar/{event_id}")
async def post_analisar_partida(event_id: int) -> JSONResponse:
    resultado = await asyncio.to_thread(_analisar_partida_sincrona, event_id)
    return JSONResponse(content=resultado)


@app.get("/api/radar/60")
async def get_radar_60(forcar: bool = Query(default=False)) -> JSONResponse:
    dados = await asyncio.to_thread(_executar_varredura_sincrona, forcar)
    return JSONResponse(
        content={
            "radar": "60",
            "janela": "55'-67'",
            "score_minimo": 65,
            "jogos": dados["radar_60"],
            "total": len(dados["radar_60"]),
            "status": dados["status"],
        }
    )


@app.get("/api/radar/70")
async def get_radar_70(forcar: bool = Query(default=False)) -> JSONResponse:
    dados = await asyncio.to_thread(_executar_varredura_sincrona, forcar)
    return JSONResponse(
        content={
            "radar": "70",
            "janela": "68'-78'",
            "score_minimo": 75,
            "jogos": dados["radar_70"],
            "total": len(dados["radar_70"]),
            "status": dados["status"],
        }
    )


@app.post("/api/atualizar")
async def post_atualizar() -> JSONResponse:
    dados = await asyncio.to_thread(_executar_varredura_sincrona, True)
    return JSONResponse(content=dados)


@app.get("/health", include_in_schema=False)
async def health_check() -> JSONResponse:
    return JSONResponse(content={"status": "ok"})


@app.get("/api/status")
async def get_status() -> JSONResponse:
    status_atual = {
        **_state["dados"]["status"],
        "varredura_ativa": _state["varredura_ativa"],
        "contadores": _state["dados"]["contadores"],
    }
    return JSONResponse(content=status_atual)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8060"))
    host = "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1"
    uvicorn.run("main:app", host=host, port=port, reload=not bool(os.environ.get("PORT")))
