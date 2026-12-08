"""
gestor_apostas.py
Gerenciador persistente de apostas (histórico, cálculo de lucro/prejuízo em R$ e unidades,
filtros por período e liquidação automática/manual) para o Radar Late Goals (60' & 70').
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

TZ_BR = timezone(timedelta(hours=-3))


def _agora_br() -> datetime:
    return datetime.now(TZ_BR)


def _parse_iso_br(iso_str: Optional[str]) -> Optional[datetime]:
    if not iso_str:
        return None
    try:
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=TZ_BR)
        return dt.astimezone(TZ_BR)
    except Exception:
        return None


def _calcular_lucro(status: str, valor_apostado: float, odd: float, banca_ref: float) -> Dict[str, float]:
    unidade_valor = (banca_ref / 100.0) if banca_ref > 0 else 20.0
    if status == "green":
        lucro_brl = round(valor_apostado * (odd - 1.0), 2)
    elif status == "red":
        lucro_brl = round(-valor_apostado, 2)
    else:
        lucro_brl = 0.0
    lucro_u = round(lucro_brl / unidade_valor, 2) if unidade_valor > 0 else 0.0
    return {"lucro_prejuizo": lucro_brl, "lucro_unidades": lucro_u}


class GestorApostas:
    """Armazena e gerencia apostas em JSON local com escrita atômica e thread-safety."""

    def __init__(self, arquivo_path: Path) -> None:
        self.arquivo_path = arquivo_path
        self._lock = threading.Lock()
        self._apostas: List[Dict[str, Any]] = []
        self._carregar()

    def _carregar(self) -> None:
        if not self.arquivo_path.exists():
            self._apostas = []
            return
        try:
            raw = json.loads(self.arquivo_path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                self._apostas = raw
            else:
                self._apostas = []
        except Exception:
            self._apostas = []

    def _salvar_locked(self) -> None:
        tmp = self.arquivo_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._apostas, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.arquivo_path)

    def registrar_aposta(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        odd = float(payload.get("odd") or 0)
        if odd <= 1.0:
            raise ValueError("Odd inválida. Informe uma odd maior que 1.00.")

        banca_ref = float(payload.get("banca_referencia") or 2000.0)
        if banca_ref <= 0:
            banca_ref = 2000.0
        valor_1u = banca_ref / 100.0

        valor_in = payload.get("valor_apostado")
        unidades_in = payload.get("unidades")

        if valor_in is not None and float(valor_in) > 0:
            valor_apostado = round(float(valor_in), 2)
            unidades = round(valor_apostado / valor_1u, 2)
        elif unidades_in is not None and float(unidades_in) > 0:
            unidades = round(float(unidades_in), 2)
            valor_apostado = round(unidades * valor_1u, 2)
        else:
            raise ValueError("Informe o valor apostado (R$) ou a quantidade de unidades (u).")

        status = str(payload.get("status") or "pendente").lower()
        if status not in ("pendente", "green", "red", "void"):
            status = "pendente"

        lucros = _calcular_lucro(status, valor_apostado, odd, banca_ref)
        agora = _agora_br()

        aposta: Dict[str, Any] = {
            "id": uuid.uuid4().hex[:10],
            "event_id": int(payload["event_id"]) if payload.get("event_id") is not None else None,
            "criado_em": agora.isoformat(),
            "data_br": agora.strftime("%Y-%m-%d"),
            "hora_br": agora.strftime("%H:%M"),
            "liga": str(payload.get("liga") or ""),
            "mandante": str(payload.get("mandante") or ""),
            "visitante": str(payload.get("visitante") or ""),
            "jogo": str(payload.get("jogo") or f"{payload.get('mandante', '')} vs {payload.get('visitante', '')}").strip(),
            "minuto_entrada": int(payload.get("minuto_entrada") or 0),
            "placar_entrada": str(payload.get("placar_entrada") or "0-0"),
            "total_gols_entrada": int(payload.get("total_gols_entrada") or 0),
            "mercado": str(payload.get("mercado") or "Mais de 0.5 Gols (Over Limite)"),
            "cenario": str(payload.get("cenario") or ""),
            "radar": str(payload.get("radar") or ""),
            "score_entrada": payload.get("score_entrada"),
            "prob_real_entrada": payload.get("prob_real_entrada"),
            "casa": str(payload.get("casa") or "1win"),
            "odd": round(odd, 2),
            "banca_referencia": round(banca_ref, 2),
            "valor_apostado": valor_apostado,
            "unidades": unidades,
            "status": status,
            "lucro_prejuizo": lucros["lucro_prejuizo"],
            "lucro_unidades": lucros["lucro_unidades"],
            "placar_final": payload.get("placar_final"),
            "liquidada_em": agora.isoformat() if status != "pendente" else None,
            "observacao": str(payload.get("observacao") or "").strip(),
        }

        with self._lock:
            self._apostas.insert(0, aposta)
            self._salvar_locked()
        return dict(aposta)

    def atualizar_aposta(self, bet_id: str, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        with self._lock:
            alvo = next((a for a in self._apostas if a["id"] == bet_id), None)
            if alvo is None:
                return None

            if "status" in updates and updates["status"] in ("pendente", "green", "red", "void"):
                alvo["status"] = updates["status"]
                alvo["liquidada_em"] = _agora_br().isoformat() if alvo["status"] != "pendente" else None

            if "odd" in updates and updates["odd"] is not None:
                odd_val = float(updates["odd"])
                if odd_val > 1.0:
                    alvo["odd"] = round(odd_val, 2)

            banca_ref = float(alvo.get("banca_referencia") or 2000.0)
            valor_1u = (banca_ref / 100.0) if banca_ref > 0 else 20.0

            if "valor_apostado" in updates and updates["valor_apostado"] is not None:
                val = float(updates["valor_apostado"])
                if val > 0:
                    alvo["valor_apostado"] = round(val, 2)
                    alvo["unidades"] = round(val / valor_1u, 2)
            elif "unidades" in updates and updates["unidades"] is not None:
                u = float(updates["unidades"])
                if u > 0:
                    alvo["unidades"] = round(u, 2)
                    alvo["valor_apostado"] = round(u * valor_1u, 2)

            if "placar_final" in updates and updates["placar_final"] is not None:
                alvo["placar_final"] = str(updates["placar_final"])

            if "casa" in updates and updates["casa"] is not None:
                alvo["casa"] = str(updates["casa"])

            lucros = _calcular_lucro(alvo["status"], float(alvo["valor_apostado"]), float(alvo["odd"]), banca_ref)
            alvo["lucro_prejuizo"] = lucros["lucro_prejuizo"]
            alvo["lucro_unidades"] = lucros["lucro_unidades"]

            self._salvar_locked()
            return dict(alvo)

    def remover_aposta(self, bet_id: str) -> bool:
        with self._lock:
            antes = len(self._apostas)
            self._apostas = [a for a in self._apostas if a["id"] != bet_id]
            if len(self._apostas) < antes:
                self._salvar_locked()
                return True
            return False

    def listar_pendentes_com_event_id(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(a) for a in self._apostas if a.get("status") == "pendente" and a.get("event_id")]

    def event_ids_apostados_hoje(self) -> List[int]:
        hoje = _agora_br().date()
        with self._lock:
            ids = set()
            for a in self._apostas:
                eid = a.get("event_id")
                if not eid:
                    continue
                dt = _parse_iso_br(a.get("criado_em"))
                if a.get("status") == "pendente" or (dt and dt.date() == hoje):
                    ids.add(int(eid))
            return sorted(ids)

    def consultar_historico(
        self,
        periodo: str = "tudo",
        data_inicio: Optional[str] = None,
        data_fim: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Filtra apostas por período e status e calcula todas as métricas de lucro/ROI."""
        hoje = _agora_br().date()
        inicio_filtro: Optional[date] = None
        fim_filtro: Optional[date] = None

        p = (periodo or "tudo").lower().strip()
        if p == "hoje":
            inicio_filtro = hoje
            fim_filtro = hoje
        elif p == "7d":
            inicio_filtro = hoje - timedelta(days=6)
            fim_filtro = hoje
        elif p == "30d":
            inicio_filtro = hoje - timedelta(days=29)
            fim_filtro = hoje
        elif p == "mes":
            inicio_filtro = hoje.replace(day=1)
            fim_filtro = hoje
        elif p == "custom":
            try:
                if data_inicio:
                    inicio_filtro = date.fromisoformat(data_inicio)
                if data_fim:
                    fim_filtro = date.fromisoformat(data_fim)
            except ValueError:
                pass

        with self._lock:
            copia = [dict(a) for a in self._apostas]

        filtradas: List[Dict[str, Any]] = []
        for a in copia:
            dt = _parse_iso_br(a.get("criado_em"))
            data_aposta = dt.date() if dt else None

            if inicio_filtro and (data_aposta is None or data_aposta < inicio_filtro):
                continue
            if fim_filtro and (data_aposta is None or data_aposta > fim_filtro):
                continue
            if status and status != "todos" and a.get("status") != status:
                continue
            filtradas.append(a)

        # Ordena da mais recente para a mais antiga
        filtradas.sort(key=lambda x: x.get("criado_em") or "", reverse=True)

        greens = [a for a in filtradas if a["status"] == "green"]
        reds = [a for a in filtradas if a["status"] == "red"]
        voids = [a for a in filtradas if a["status"] == "void"]
        pendentes = [a for a in filtradas if a["status"] == "pendente"]
        resolvidas = greens + reds

        total_apostado = round(sum(float(a["valor_apostado"]) for a in filtradas), 2)
        total_apostado_resolvidas = round(sum(float(a["valor_apostado"]) for a in resolvidas), 2)
        lucro_liquido = round(sum(float(a["lucro_prejuizo"]) for a in resolvidas), 2)
        lucro_unidades = round(sum(float(a["lucro_unidades"]) for a in resolvidas), 2)

        taxa_acerto = round((len(greens) / len(resolvidas)) * 100.0, 1) if resolvidas else 0.0
        roi_pct = round((lucro_liquido / total_apostado_resolvidas) * 100.0, 1) if total_apostado_resolvidas > 0 else 0.0
        odd_media = round(sum(float(a["odd"]) for a in filtradas) / len(filtradas), 2) if filtradas else 0.0

        # Quebra por cenário para o usuário ver o que mais lucra
        por_cenario: Dict[str, Dict[str, Any]] = {}
        for a in resolvidas:
            cen = a.get("cenario") or "Manual / Outro"
            bucket = por_cenario.setdefault(cen, {"greens": 0, "reds": 0, "lucro_brl": 0.0, "lucro_u": 0.0})
            if a["status"] == "green":
                bucket["greens"] += 1
            else:
                bucket["reds"] += 1
            bucket["lucro_brl"] = round(bucket["lucro_brl"] + float(a["lucro_prejuizo"]), 2)
            bucket["lucro_u"] = round(bucket["lucro_u"] + float(a["lucro_unidades"]), 2)

        return {
            "periodo": p,
            "data_inicio": inicio_filtro.isoformat() if inicio_filtro else None,
            "data_fim": fim_filtro.isoformat() if fim_filtro else None,
            "resumo": {
                "total_apostas": len(filtradas),
                "greens": len(greens),
                "reds": len(reds),
                "voids": len(voids),
                "pendentes": len(pendentes),
                "taxa_acerto_pct": taxa_acerto,
                "total_apostado": total_apostado,
                "total_apostado_resolvidas": total_apostado_resolvidas,
                "lucro_liquido": lucro_liquido,
                "lucro_unidades": lucro_unidades,
                "roi_pct": roi_pct,
                "odd_media": odd_media,
                "por_cenario": por_cenario,
            },
            "apostas": filtradas,
        }
