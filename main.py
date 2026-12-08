"""
main.py
Servidor FastAPI do Radar Late Goals (60' & 70').
Expõe endpoints para os radares 60' e 70', status da varredura e arquivos estáticos.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import uvicorn
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from coletor_live import ColetorSofascore
from motor_padroes import processar_partidas

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("radar_late_goals.api")

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(
    title="Radar Late Goals (60' & 70')",
    description="Detecção ao vivo de entradas Late Goals (+1 gol) via Sofascore com cálculo de EV.",
    version="1.0.0",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

coletor = ColetorSofascore(max_workers=8)
_scan_lock = threading.Lock()
_state: Dict[str, Any] = {
    "ultimo_ts": 0.0,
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
            "total_ao_vivo": 0,
            "total_janela_2t": 0,
            "duracao_ms": 0,
            "cache": {"total_entries": 0, "valid_entries": 0},
            "atualizado_em": None,
            "erro": None,
            "total_varreduras": 0,
        },
    },
}

MIN_INTERVAL_BETWEEN_SCANS_SEC = 18.0


def _executar_varredura_sincrona(forcar: bool = False) -> Dict[str, Any]:
    """Executa a varredura ao vivo protegida por lock para evitar duplicidade simultânea."""
    now = time.time()
    if not forcar and _state["ultimo_ts"] > 0 and (now - _state["ultimo_ts"]) < MIN_INTERVAL_BETWEEN_SCANS_SEC:
        return _state["dados"]

    with _scan_lock:
        # Double-check após adquirir o lock
        now = time.time()
        if not forcar and _state["ultimo_ts"] > 0 and (now - _state["ultimo_ts"]) < MIN_INTERVAL_BETWEEN_SCANS_SEC:
            return _state["dados"]

        _state["varredura_ativa"] = True
        try:
            bruto = coletor.coletar_partidas_janela()
            processado = processar_partidas(bruto["partidas"])

            _state["total_varreduras"] += 1
            _state["ultimo_ts"] = time.time()

            payload = {
                "radar_60": processado["radar_60"],
                "radar_70": processado["radar_70"],
                "contadores": processado["contadores"],
                "observacao": processado["observacao"],
                "status": {
                    "online": bruto["erro"] is None,
                    "varredura_ativa": False,
                    "total_ao_vivo": bruto["total_ao_vivo"],
                    "total_janela_2t": bruto["total_janela_2t"],
                    "duracao_ms": bruto["duracao_ms"],
                    "cache": bruto["cache"],
                    "atualizado_em": bruto["atualizado_em"],
                    "erro": bruto["erro"],
                    "total_varreduras": _state["total_varreduras"],
                },
            }
            _state["dados"] = payload
            logger.info(
                "Varredura #%d concluída em %dms | Ao vivo: %d | Janela 53'-80': %d | Radar 60': %d | Radar 70': %d",
                _state["total_varreduras"],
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


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    index_path = STATIC_DIR / "index.html"
    return FileResponse(str(index_path))


@app.get("/api/radares")
async def get_radares(
    forcar: bool = Query(default=False, description="Força nova varredura ignorando intervalo mínimo"),
    cenario: Optional[str] = Query(default=None, description="Filtra por cenário: favorito_perdendo, superfavorito, pressao_over_reprimido"),
) -> JSONResponse:
    dados = await asyncio.to_thread(_executar_varredura_sincrona, forcar)
    if not cenario or cenario == "todos":
        return JSONResponse(content=dados)

    r60 = [j for j in dados["radar_60"] if j["cenario"]["filtro"] == cenario]
    r70 = [j for j in dados["radar_70"] if j["cenario"]["filtro"] == cenario]
    filtrado = {
        **dados,
        "radar_60": r60,
        "radar_70": r70,
        "contadores": {
            **dados["contadores"],
            "radar_60": len(r60),
            "radar_70": len(r70),
            "total_sinais": len(r60) + len(r70),
        },
    }
    return JSONResponse(content=filtrado)


@app.get("/api/radar/60")
async def get_radar_60(forcar: bool = Query(default=False)) -> JSONResponse:
    dados = await asyncio.to_thread(_executar_varredura_sincrona, forcar)
    return JSONResponse(
        content={
            "radar": "60",
            "janela": "55'-65'",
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
