"""
motor_padroes.py
Motor estatístico de detecção de padrões Late Goals (60' & 70'),
cálculo de Probabilidade Real, Odd Justa, Odd Recomendada (+4% EV)
e geração automática de diagnóstico de valor.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def _identificar_cenario(partida: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], List[str]]:
    """
    Avalia os 3 cenários de entrada (A, B, C).
    Retorna (cenario_dict_ou_None, motivos_rejeicao).
    """
    odds = partida["odds_pre"]
    stats = partida["estatisticas_2t"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]

    home_g = partida["mandante"]["gols"]
    away_g = partida["visitante"]["gols"]
    total_gols = home_g + away_g

    sot_h = stats["shots_on_target"]["home"]
    sot_a = stats["shots_on_target"]["away"]
    sot_total = stats["shots_on_target"]["total"]
    bc_total = stats["big_chances"]["total"]

    media_h = float(hist_h.get("media_gols_10j") or 0.0)
    media_a = float(hist_a.get("media_gols_10j") or 0.0)
    media_comb = round((media_h + media_a) / 2.0, 2) if (media_h > 0 and media_a > 0) else round(max(media_h, media_a), 2)
    deficit_gols = round(media_comb - total_gols, 2)

    pct_2t_h = float(hist_h.get("pct_gol_2t") or 0.0)
    pct_2t_a = float(hist_a.get("pct_gol_2t") or 0.0)
    pct_2t_comb = round((pct_2t_h + pct_2t_a) / 2.0, 1) if (hist_h["jogos_analisados"] and hist_a["jogos_analisados"]) else max(pct_2t_h, pct_2t_a)

    fav_lado = odds.get("favorito_lado")
    fav_odd = odds.get("favorito_odd")
    classif = odds.get("classificacao")

    motivos_rejeicao: List[str] = []

    # ------------------------------------------------------------------
    # CENÁRIO A — Favorito (<= 1.85) ou Superfavorito (<= 1.45) Perdendo
    # ------------------------------------------------------------------
    if fav_lado in ("home", "away") and fav_odd is not None and fav_odd <= 1.85:
        gols_fav = home_g if fav_lado == "home" else away_g
        gols_adv = away_g if fav_lado == "home" else home_g
        sot_fav = sot_h if fav_lado == "home" else sot_a
        bc_fav = stats["big_chances"]["home"] if fav_lado == "home" else stats["big_chances"]["away"]
        sib_fav = stats["shots_inside_box"]["home"] if fav_lado == "home" else stats["shots_inside_box"]["away"]
        pct_2t_fav = pct_2t_h if fav_lado == "home" else pct_2t_a
        pressao_a_ok = (sot_fav >= 2) or (bc_fav >= 1 and sib_fav >= 2)

        if gols_fav < gols_adv:
            if pressao_a_ok and (pct_2t_comb >= 75.0 or pct_2t_fav >= 75.0):
                is_super = fav_odd <= 1.45
                return (
                    {
                        "codigo": "A",
                        "filtro": "favorito_perdendo",
                        "nome": "Superfavorito Perdendo" if is_super else "Favorito Perdendo",
                        "badge": "SUPERFAV PERDENDO" if is_super else "FAVORITO PERDENDO",
                        "cor_tema": "amarelo",
                        "lado_chave": fav_lado,
                        "sot_chave": sot_fav,
                        "bc_chave": bc_fav,
                        "sib_chave": sib_fav,
                        "is_superfavorito": is_super,
                        "deficit_gols": deficit_gols,
                        "media_combinada": media_comb,
                        "pct_2t_combinado": pct_2t_comb,
                    },
                    [],
                )
            else:
                motivos_rejeicao.append(
                    f"Cenário A incompleto (Chutes no alvo 2ºT fav={sot_fav}, G.Chances={bc_fav}, %Gol 2ºT comb={pct_2t_comb}%)"
                )

    # ------------------------------------------------------------------
    # CENÁRIO B — Superfavorito (<= 1.45) ou Favorito Forte (<= 1.65) Empatando ou Vencendo
    # ------------------------------------------------------------------
    if fav_lado in ("home", "away") and fav_odd is not None and fav_odd <= 1.65:
        gols_fav = home_g if fav_lado == "home" else away_g
        gols_adv = away_g if fav_lado == "home" else home_g
        sot_fav = sot_h if fav_lado == "home" else sot_a
        bc_fav = stats["big_chances"]["home"] if fav_lado == "home" else stats["big_chances"]["away"]
        sib_fav = stats["shots_inside_box"]["home"] if fav_lado == "home" else stats["shots_inside_box"]["away"]

        placar_valido_b = (
            (gols_fav == 0 and gols_adv == 0)
            or (gols_fav == 1 and gols_adv == 1)
            or (gols_fav, gols_adv) in ((1, 0), (2, 0), (2, 1), (3, 0))
        )
        pressao_b_ok = (sot_fav >= 2) or (bc_fav >= 1 and sib_fav >= 2)

        if placar_valido_b:
            if pressao_b_ok and media_comb > total_gols:
                situacao = "Empatando" if gols_fav == gols_adv else "Vencendo"
                is_super = fav_odd <= 1.45
                rotulo_forca = "Superfavorito" if is_super else "Favorito Forte"
                badge_forca = "SUPERFAV" if is_super else "FAV FORTE"
                return (
                    {
                        "codigo": "B",
                        "filtro": "superfavorito",
                        "nome": f"{rotulo_forca} {situacao}",
                        "badge": f"{badge_forca} {situacao.upper()}",
                        "cor_tema": "amarelo",
                        "lado_chave": fav_lado,
                        "sot_chave": sot_fav,
                        "bc_chave": bc_fav,
                        "sib_chave": sib_fav,
                        "pressao_por_chance_area": sot_fav < 2,
                        "is_superfavorito": is_super,
                        "situacao_b": situacao.lower(),
                        "deficit_gols": deficit_gols,
                        "media_combinada": media_comb,
                        "pct_2t_combinado": pct_2t_comb,
                    },
                    [],
                )
            else:
                motivos_rejeicao.append(
                    f"Cenário B incompleto (2ºT fav: Chutes alvo={sot_fav}, G.Chances={bc_fav}, Área={sib_fav}; média={media_comb} vs gols={total_gols})"
                )

    # ------------------------------------------------------------------
    # CENÁRIO C — Jogo Aberto, Empatado, Zebra Atacando ou Over Reprimido
    # (Independe de existir favorito ou superfavorito)
    # ------------------------------------------------------------------
    sib_total = stats["shots_inside_box"]["total"]
    total_shots_2t = stats.get("total_shots", {}).get("total", 0)
    diferenca_gols = abs(home_g - away_g)
    placar_travado = total_gols <= 1  # 0-0, 1-0 ou 0-1

    # Detecta se a zebra (time com odd > 2.20 ou lado não-favorito) está pressionando no 2ºT
    zebra_atacando = False
    zebra_lado: Optional[str] = None
    if fav_lado in ("home", "away"):
        z_lado = "away" if fav_lado == "home" else "home"
        sot_z = sot_a if z_lado == "away" else sot_h
        bc_z = stats["big_chances"]["away"] if z_lado == "away" else stats["big_chances"]["home"]
        sib_z = stats["shots_inside_box"]["away"] if z_lado == "away" else stats["shots_inside_box"]["home"]
        if sot_z >= 2 or (bc_z >= 1 and sib_z >= 2):
            zebra_atacando = True
            zebra_lado = z_lado

    pressao_over_reprimido = (sot_total >= 3) or (bc_total >= 2) or (bc_total >= 1 and sib_total >= 4)
    pressao_jogo_aberto = (
        (sot_total >= 3)
        or (bc_total >= 1 and (sot_total >= 2 or sib_total >= 4))
        or (sib_total >= 6 and total_shots_2t >= 7)
        or zebra_atacando
    )

    len5_h = len(hist_h.get("ultimos_5_placares") or [])
    len5_a = len(hist_a.get("ultimos_5_placares") or [])
    total_5 = len5_h + len5_a
    travados_5 = int(hist_h.get("ultimos_5_travados") or 0) + int(hist_a.get("ultimos_5_travados") or 0)
    prop_travados_5 = (travados_5 / total_5) if total_5 > 0 else 0.0

    # C1: Over Reprimido (placar 0-0 / 1-0 / 0-1 com déficit relevante e pressão)
    eh_over_reprimido = (
        placar_travado
        and media_comb >= 2.6
        and deficit_gols >= 1.6
        and pressao_over_reprimido
        and pct_2t_comb >= 75.0
    )

    # C2: Jogo Aberto / Empatado / Zebra Atacando (qualquer odd, placar competitivo)
    placar_competitivo = (diferenca_gols <= 1) or (diferenca_gols == 2 and (sot_total >= 4 or bc_total >= 2))
    eh_jogo_aberto = (
        placar_competitivo
        and pressao_jogo_aberto
        and pct_2t_comb >= 70.0
        and media_comb >= 2.2
    )

    if eh_over_reprimido or eh_jogo_aberto:
        # Rejeita partidas com histórico excessivamente travado (>50% em 0-0/1-0) quando o placar ainda está baixo
        if total_gols <= 1 and prop_travados_5 > 0.50:
            motivos_rejeicao.append(
                f"Rejeitado Cenário C: {int(round(prop_travados_5 * 100))}% dos últimos 5 placares foram 0-0/1-0 (>50%)."
            )
            return None, motivos_rejeicao

        if eh_over_reprimido and not zebra_atacando:
            rotulo_c = "Jogo Parelho · Over Reprimido" if classif == "parelho" else "Over Reprimido · Pressão Intensa"
            badge_c = "OVER REPRIMIDO"
            subtipo_c = "over_reprimido"
        elif zebra_atacando:
            rotulo_c = "Zebra Atacando · Jogo Aberto"
            badge_c = "ZEBRA ATACANDO"
            subtipo_c = "zebra_atacando"
        elif home_g == away_g:
            rotulo_c = "Jogo Aberto · Empate Movimentado"
            badge_c = "EMPATE ABERTO"
            subtipo_c = "empate_aberto"
        else:
            rotulo_c = "Jogo Aberto · Pressão Intensa 2ºT"
            badge_c = "JOGO ABERTO"
            subtipo_c = "jogo_aberto"

        return (
            {
                "codigo": "C",
                "filtro": "pressao_over_reprimido",
                "nome": rotulo_c,
                "badge": badge_c,
                "subtipo_c": subtipo_c,
                "cor_tema": "ciano",
                "lado_chave": zebra_lado,
                "sot_chave": sot_total,
                "is_superfavorito": False,
                "deficit_gols": deficit_gols,
                "media_combinada": media_comb,
                "pct_2t_combinado": pct_2t_comb,
            },
            [],
        )

    if not motivos_rejeicao:
        motivos_rejeicao.append("Não atingiu gatilhos mínimos dos Cenários A, B ou C.")
    return None, motivos_rejeicao


def _calcular_score(partida: Dict[str, Any], cenario: Dict[str, Any]) -> Tuple[int, Dict[str, int]]:
    """Calcula pontuação de 0 a 100 detalhada por pilar + bônus de cartão vermelho (+20)."""
    stats = partida["estatisticas_2t"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]
    vermelhos = partida["cartoes_vermelhos"]

    sot_total = stats["shots_on_target"]["total"]
    sot_chave = cenario["sot_chave"]
    bc_total = stats["big_chances"]["total"]
    sib_total = stats["shots_inside_box"]["total"]
    da_total = stats["dangerous_attacks"]["total"]

    pct_2t_comb = cenario["pct_2t_combinado"]
    pct_61_h = float(hist_h.get("pct_gol_61_plus") or 0.0)
    pct_61_a = float(hist_a.get("pct_gol_61_plus") or 0.0)
    pct_61_comb = (pct_61_h + pct_61_a) / 2.0 if (hist_h["jogos_analisados"] and hist_a["jogos_analisados"]) else max(pct_61_h, pct_61_a)

    deficit = max(0.0, float(cenario["deficit_gols"]))

    # 1. Base do Cenário (até 30 pts)
    cod = cenario["codigo"]
    if cod == "A":
        pts_cenario = 28 if cenario["is_superfavorito"] else 24
        diff = abs(partida["mandante"]["gols"] - partida["visitante"]["gols"])
        if diff == 1:
            pts_cenario += 2
    elif cod == "B":
        if cenario["is_superfavorito"]:
            pts_cenario = 28 if cenario.get("situacao_b") == "empatando" else 24
        else:
            pts_cenario = 25 if cenario.get("situacao_b") == "empatando" else 22
        fav_odd = partida["odds_pre"].get("favorito_odd") or 1.65
        if fav_odd <= 1.30:
            pts_cenario += 2
    else:  # C
        subtipo_c = cenario.get("subtipo_c") or "over_reprimido"
        if subtipo_c == "over_reprimido":
            pts_cenario = 24
        elif subtipo_c in ("zebra_atacando", "empate_aberto"):
            pts_cenario = 24
        else:
            pts_cenario = 22
        if deficit >= 2.0:
            pts_cenario += 4
        elif deficit >= 1.0:
            pts_cenario += 2
        if sot_total >= 4 or bc_total >= 2:
            pts_cenario += 2
    pts_cenario = int(_clamp(pts_cenario, 0, 30))

    # 2. Pressão ao Vivo no 2ºT (até 34 pts)
    total_shots_2t = stats.get("total_shots", {}).get("total", 0)
    pts_sot = min(14.0, sot_total * 2.2 + sot_chave * 1.1)
    pts_bc = min(11.0, bc_total * 5.5)
    pts_sib = min(9.0, sib_total * 1.6)
    pts_ts = min(4.0, total_shots_2t * 0.5)
    pts_da = min(4.0, da_total * 0.12)
    pts_pressao = int(round(_clamp(pts_sot + pts_bc + pts_sib + pts_ts + pts_da, 0, 34)))

    # 3. Histórico & Déficit (até 28 pts)
    pts_2t = _clamp((pct_2t_comb - 50.0) * 0.22, 0.0, 10.0)
    pts_61 = _clamp((pct_61_comb - 35.0) * 0.18, 0.0, 8.0)
    pts_deficit = _clamp(deficit * 2.5, 0.0, 6.0)

    sofridos_h = float(hist_h.get("media_gols_sofridos_5j") or 0.0)
    sofridos_a = float(hist_a.get("media_gols_sofridos_5j") or 0.0)
    if cenario.get("lado_chave") == "home":
        sofridos_ref = max(sofridos_a, (sofridos_h + sofridos_a) / 2.0)
    elif cenario.get("lado_chave") == "away":
        sofridos_ref = max(sofridos_h, (sofridos_h + sofridos_a) / 2.0)
    else:
        sofridos_ref = (sofridos_h + sofridos_a) / 2.0
    pts_defesa = _clamp(sofridos_ref * 2.0, 0.0, 4.0)
    pts_historico = int(round(_clamp(pts_2t + pts_61 + pts_deficit + pts_defesa, 0, 28)))

    # 4. Bônus Cartão Vermelho (+20 pts)
    pts_vermelho = 20 if vermelhos["total"] >= 1 else 0

    # Score final limitado a 100
    score_total = int(_clamp(pts_cenario + pts_pressao + pts_historico + pts_vermelho, 0, 100))

    breakdown = {
        "cenario": pts_cenario,
        "pressao_2t": pts_pressao,
        "historico": pts_historico,
        "bonus_vermelho": pts_vermelho,
    }
    return score_total, breakdown


def _calcular_precificacao(
    partida: Dict[str, Any],
    cenario: Dict[str, Any],
    radar_tipo: str,
) -> Dict[str, float]:
    """
    Calcula Probabilidade Real (P_real) de sair >= +1 gol até o fim da partida,
    Odd Justa (1 / P_real) e Odd Mínima Recomendada (+4% EV = Odd Justa * 1.04).
    """
    minuto = int(partida["minuto"])
    stats = partida["estatisticas_2t"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]
    vermelhos = partida["cartoes_vermelhos"]

    pct_2t_comb = float(cenario["pct_2t_combinado"])
    pct_61_h = float(hist_h.get("pct_gol_61_plus") or 0.0)
    pct_61_a = float(hist_a.get("pct_gol_61_plus") or 0.0)
    pct_61_comb = (pct_61_h + pct_61_a) / 2.0 if (hist_h["jogos_analisados"] and hist_a["jogos_analisados"]) else max(pct_61_h, pct_61_a)

    # 1. Base histórica ponderada (% Gol 61'+ e % Gol 2ºT)
    base_hist = (0.62 * pct_61_comb) + (0.38 * pct_2t_comb)
    # Normaliza para a taxa esperada de sair gol no último terço (~55% a 70% de partida)
    prob = 44.0 + (base_hist * 0.24)

    # 2. Ajuste dinâmico pela pressão ao vivo no 2ºT
    sot_total = stats["shots_on_target"]["total"]
    bc_total = stats["big_chances"]["total"]
    sib_total = stats["shots_inside_box"]["total"]
    deficit = max(0.0, float(cenario["deficit_gols"]))

    prob += min(8.5, max(0, sot_total - 2) * 1.7)
    prob += min(7.5, bc_total * 2.5)
    prob += min(3.5, sib_total * 0.45)
    prob += min(5.5, max(0.0, deficit - 0.5) * 2.0)

    if cenario["codigo"] == "A":
        prob += 3.0 if cenario["is_superfavorito"] else 2.0
    elif cenario["codigo"] == "B" and cenario.get("situacao_b") == "empatando":
        prob += 2.5

    # Cartão vermelho acelera espaço e fadiga defensiva
    if vermelhos["total"] >= 1:
        prob += 5.5

    # 3. Decaimento natural pelo minuto atual
    if radar_tipo == "radar_60":
        # Referência na janela 55'-65'
        decaimento = max(0, minuto - 55) * 0.65
        prob = _clamp(prob - decaimento, 58.0, 76.0)
    else:
        # Referência na janela 68'-78' (menos tempo restante)
        decaimento = 7.5 + max(0, minuto - 68) * 1.15
        prob = _clamp(prob - decaimento, 48.0, 68.0)

    prob_real_pct = round(prob, 1)
    p = prob_real_pct / 100.0
    odd_justa = round(1.0 / p, 2)
    odd_recomendada = round((1.0 / p) * 1.04, 2)

    return {
        "prob_real_pct": prob_real_pct,
        "odd_justa": odd_justa,
        "odd_recomendada": odd_recomendada,
    }


def _gerar_diagnostico(partida: Dict[str, Any], cenario: Dict[str, Any]) -> List[str]:
    """
    Gera de 3 a 5 bullet points objetivos explicando o motivo matemático e comportamental
    do valor na partida.
    """
    motivos: List[str] = []
    odds = partida["odds_pre"]
    stats = partida["estatisticas_2t"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]
    vermelhos = partida["cartoes_vermelhos"]

    home_nome = partida["mandante"]["nome"]
    away_nome = partida["visitante"]["nome"]
    placar = partida["placar"]
    minuto = partida["minuto"]
    total_gols = partida["total_gols_atual"]

    sot_total = stats["shots_on_target"]["total"]
    bc_total = stats["big_chances"]["total"]
    sib_total = stats["shots_inside_box"]["total"]
    da_total = stats["dangerous_attacks"]["total"]

    fav_lado = odds.get("favorito_lado")
    fav_odd = odds.get("favorito_odd")
    fav_nome = home_nome if fav_lado == "home" else (away_nome if fav_lado == "away" else None)

    # Bullet 1: Contexto principal do cenário + pressão imediata
    if cenario["codigo"] == "A":
        rotulo_forca = "Superfavorito" if cenario["is_superfavorito"] else "Favorito"
        motivos.append(
            f"{rotulo_forca} {fav_nome} (Odd pré {fav_odd:.2f}) perdendo por {placar} e pressionando com "
            f"{cenario['sot_chave']} chutes no alvo no 2º tempo ({sot_total} no total da partida)."
        )
    elif cenario["codigo"] == "B":
        acao = "empatando em" if cenario.get("situacao_b") == "empatando" else "vencendo por"
        rotulo_forca = "Superfavorito" if cenario["is_superfavorito"] else "Favorito forte"
        if cenario.get("pressao_por_chance_area"):
            pressao_txt = (
                f"{cenario.get('bc_chave', 0)} grande(s) chance(s) e "
                f"{cenario.get('sib_chave', 0)} finalizações na área no 2º tempo"
            )
        else:
            pressao_txt = f"{cenario['sot_chave']} chutes no alvo no 2º tempo"
        motivos.append(
            f"{rotulo_forca} {fav_nome} (Odd pré {fav_odd:.2f}) {acao} {placar}, mantendo ritmo ofensivo com "
            f"{pressao_txt} e média combinada ({cenario['media_combinada']:.2f}) acima do placar atual."
        )
    else:
        partes_pressao = [f"{sot_total} chutes no alvo"]
        if bc_total > 0:
            partes_pressao.append(f"{bc_total} grande(s) chance(s)")
        if sib_total > 0:
            partes_pressao.append(f"{sib_total} finalizações na área")
        subtipo_c = cenario.get("subtipo_c") or "over_reprimido"
        if subtipo_c == "zebra_atacando":
            z_lado = cenario.get("lado_chave")
            z_nome = home_nome if z_lado == "home" else away_nome
            motivos.append(
                f"Zebra atacando em jogo aberto: {z_nome} pressiona com perigo aos {minuto}' ({placar}), "
                f"e o 2º tempo já soma {', '.join(partes_pressao)}."
            )
        elif subtipo_c == "empate_aberto":
            motivos.append(
                f"Empate aberto com ritmo ofensivo: placar em {placar} aos {minuto}' com ambos buscando o gol "
                f"({', '.join(partes_pressao)} no 2º tempo)."
            )
        elif subtipo_c == "jogo_aberto":
            motivos.append(
                f"Jogo aberto com pressão intensa no 2ºT: placar em {placar} aos {minuto}' e "
                f"{', '.join(partes_pressao)}."
            )
        else:
            motivos.append(
                f"Over reprimido com pressão intensa: placar travado em {placar} aos {minuto}', mas o 2º tempo já soma "
                f"{', '.join(partes_pressao)}."
            )

    # Bullet 2: Déficit de gols em relação à média histórica
    deficit = float(cenario["deficit_gols"])
    media_comb = float(cenario["media_combinada"])
    if deficit > 0:
        motivos.append(
            f"Déficit de gols: média histórica combinada é de {media_comb:.2f} gols/jogo (últimos 10j), "
            f"mas a partida tem apenas {total_gols} gol(s) até o minuto {minuto}' (déficit de {deficit:.2f})."
        )
    else:
        motivos.append(
            f"Ritmo histórico consistente: confrontos recentes de {home_nome} ({hist_h['media_gols_10j']:.2f}) e "
            f"{away_nome} ({hist_a['media_gols_10j']:.2f}) sustentam média combinada de {media_comb:.2f} gols/jogo."
        )

    # Bullet 3: Incidência tardia (2º tempo e 61'+)
    pct_61_h = float(hist_h.get("pct_gol_61_plus") or 0.0)
    pct_61_a = float(hist_a.get("pct_gol_61_plus") or 0.0)
    pct_61_comb = round((pct_61_h + pct_61_a) / 2.0, 1)
    motivos.append(
        f"Alta incidência tardia: {hist_h['pct_gol_2t']:.0f}% dos últimos 10 jogos de {home_nome} e "
        f"{hist_a['pct_gol_2t']:.0f}% de {away_nome} tiveram gols no 2º tempo "
        f"(média de {pct_61_comb:.0f}% com gol após os 60')."
    )

    # Bullet 4: Volume na área / grandes chances ou fragilidade defensiva recente (últimos 5j)
    sofridos_h = float(hist_h.get("media_gols_sofridos_5j") or 0.0)
    sofridos_a = float(hist_a.get("media_gols_sofridos_5j") or 0.0)
    detalhes_volume: List[str] = []
    if bc_total >= 1:
        detalhes_volume.append(f"{bc_total} grande(s) chance(s)")
    if sib_total >= 2:
        detalhes_volume.append(f"{sib_total} finalizações dentro da área")
    if da_total >= 10:
        detalhes_volume.append(f"{da_total} ataques perigosos")

    if detalhes_volume:
        motivos.append(
            f"Pressão qualificada no 2ºT ({', '.join(detalhes_volume)}) diante de defesas que sofreram "
            f"{sofridos_h:.1f} (mandante) e {sofridos_a:.1f} (visitante) gols/jogo nos últimos 5 jogos."
        )
    elif max(sofridos_h, sofridos_a) >= 1.2:
        time_fragil = away_nome if sofridos_a >= sofridos_h else home_nome
        val_fragil = max(sofridos_h, sofridos_a)
        motivos.append(
            f"Fragilidade defensiva recente: {time_fragil} sofreu média de {val_fragil:.2f} gols/jogo nas últimas 5 partidas."
        )

    # Bullet 5: Gatilho extra de cartão vermelho
    if vermelhos["total"] >= 1:
        primeiro = vermelhos["eventos"][0]
        time_expulso = home_nome if primeiro["lado"] == "home" else away_nome
        min_txt = f" desde o minuto {primeiro['minuto']}'" if primeiro.get("minuto") else ""
        motivos.append(
            f"Gatilho extra: {time_expulso} com {vermelhos[primeiro['lado']]} jogador(es) expulso(s){min_txt} "
            f"(bônus de +20 pts no Score)."
        )

    return motivos[:5]


def avaliar_partida(partida: Dict[str, Any]) -> Dict[str, Any]:
    """
    Avalia uma partida enriquecida e determina se ela entra no Radar 60' ou no Radar 70'.
    """
    minuto = int(partida["minuto"])
    cenario, motivos_rejeicao = _identificar_cenario(partida)

    if cenario is None:
        return {
            "aprovado": False,
            "radar": None,
            "event_id": partida["event_id"],
            "motivos_rejeicao": motivos_rejeicao,
        }

    score, breakdown = _calcular_score(partida, cenario)
    stats = partida["estatisticas_2t"]
    sot_total = stats["shots_on_target"]["total"]
    bc_total = stats["big_chances"]["total"]
    deficit = float(cenario["deficit_gols"])

    radar_destino: Optional[str] = None
    # RADAR 60 MIN (Janela: 55' a 67'): Score >= 65/100
    if 55 <= minuto <= 67:
        if score >= 65:
            radar_destino = "radar_60"
        else:
            motivos_rejeicao.append(f"Radar 60': Score {score}/100 abaixo do mínimo (65).")
    # RADAR 70 MIN (Janela: 68' a 78'): critérios rígidos + Score >= 75/100
    elif 68 <= minuto <= 78:
        sib_total = stats["shots_inside_box"]["total"]
        pressao_rigida_70 = (sot_total >= 3) or (bc_total >= 1 and (sot_total >= 2 or sib_total >= 3))
        jogo_aberto_70 = (cenario["codigo"] == "C" and cenario.get("subtipo_c") in ("empate_aberto", "zebra_atacando", "jogo_aberto") and (sot_total >= 4 or bc_total >= 2))
        deficit_claro_70 = (deficit >= 1.0) or jogo_aberto_70
        if score >= 75 and pressao_rigida_70 and deficit_claro_70:
            radar_destino = "radar_70"
        else:
            if score < 75:
                motivos_rejeicao.append(f"Radar 70': Score {score}/100 abaixo do mínimo (75).")
            if not pressao_rigida_70:
                motivos_rejeicao.append(
                    f"Radar 70': Pressão insuficiente (Chutes no alvo 2ºT={sot_total}, Grandes chances={bc_total})."
                )
            if not deficit_claro_70:
                motivos_rejeicao.append(f"Radar 70': Déficit de gols ({deficit:.2f}) abaixo de 1.0.")
    else:
        motivos_rejeicao.append(f"Fora das janelas ativas (minuto {minuto}'; janelas: 55'-67' e 68'-78').")

    if radar_destino is None:
        return {
            "aprovado": False,
            "radar": None,
            "event_id": partida["event_id"],
            "score": score,
            "cenario": cenario["codigo"],
            "motivos_rejeicao": motivos_rejeicao,
        }

    precificacao = _calcular_precificacao(partida, cenario, radar_destino)
    diagnostico = _gerar_diagnostico(partida, cenario)

    badges: List[Dict[str, str]] = [
        {"texto": f"CENÁRIO {cenario['codigo']} · {cenario['badge']}", "tipo": cenario["cor_tema"]}
    ]
    if partida["odds_pre"]["classificacao"] == "superfavorito" and cenario["codigo"] == "C":
        badges.append({"texto": "SUPERFAVORITO", "tipo": "amarelo"})
    if partida["cartoes_vermelhos"]["total"] >= 1:
        badges.append({"texto": "CARTÃO VERMELHO (+20)", "tipo": "vermelho"})
    if bc_total >= 2:
        badges.append({"texto": f"{bc_total} GRANDES CHANCES 2ºT", "tipo": "ciano"})

    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]
    pct_61_comb = round((float(hist_h["pct_gol_61_plus"]) + float(hist_a["pct_gol_61_plus"])) / 2.0, 1)

    mercado_alvo = f"Mais de {partida['total_gols_atual'] + 0.5:.1f} Gols (Over Limite)"

    card = {
        "aprovado": True,
        "radar": radar_destino,
        "event_id": partida["event_id"],
        "minuto": minuto,
        "liga": partida["liga"],
        "mandante": partida["mandante"],
        "visitante": partida["visitante"],
        "placar": partida["placar"],
        "total_gols_atual": partida["total_gols_atual"],
        "mercado_alvo": mercado_alvo,
        "score": score,
        "score_detalhe": breakdown,
        "cenario": {
            "codigo": cenario["codigo"],
            "filtro": cenario["filtro"],
            "nome": cenario["nome"],
            "cor_tema": cenario["cor_tema"],
        },
        "badges": badges,
        "precificacao": precificacao,
        "diagnostico": diagnostico,
        "odds_pre": partida["odds_pre"],
        "estatisticas_2t": stats,
        "cartoes_vermelhos": partida["cartoes_vermelhos"],
        "resumo_estatistico": {
            "media_gols_combinada_10j": cenario["media_combinada"],
            "deficit_gols": cenario["deficit_gols"],
            "pct_gol_2t_combinado": cenario["pct_2t_combinado"],
            "pct_gol_61_combinado": pct_61_comb,
            "sot_2t_total": sot_total,
            "big_chances_2t_total": bc_total,
            "shots_inside_box_2t_total": stats["shots_inside_box"]["total"],
            "dangerous_attacks_2t_total": stats["dangerous_attacks"]["total"],
        },
        "historico": {
            "home": hist_h,
            "away": hist_a,
        },
    }
    return card


def processar_partidas(partidas: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Processa todas as partidas coletadas e separa nas filas Radar 60' e Radar 70'."""
    radar_60: List[Dict[str, Any]] = []
    radar_70: List[Dict[str, Any]] = []
    em_observacao: List[Dict[str, Any]] = []

    for partida in partidas:
        avaliacao = avaliar_partida(partida)
        if avaliacao["aprovado"]:
            if avaliacao["radar"] == "radar_60":
                radar_60.append(avaliacao)
            elif avaliacao["radar"] == "radar_70":
                radar_70.append(avaliacao)
        else:
            em_observacao.append(
                {
                    "event_id": partida["event_id"],
                    "minuto": partida["minuto"],
                    "liga": partida["liga"],
                    "jogo": f"{partida['mandante']['nome']} {partida['placar']} {partida['visitante']['nome']}",
                    "score_parcial": avaliacao.get("score"),
                    "motivo": (avaliacao.get("motivos_rejeicao") or [""])[0],
                }
            )

    radar_60.sort(key=lambda x: (x["score"], x["precificacao"]["prob_real_pct"]), reverse=True)
    radar_70.sort(key=lambda x: (x["score"], x["precificacao"]["prob_real_pct"]), reverse=True)

    return {
        "radar_60": radar_60,
        "radar_70": radar_70,
        "contadores": {
            "radar_60": len(radar_60),
            "radar_70": len(radar_70),
            "total_sinais": len(radar_60) + len(radar_70),
            "descartados_ou_fora_janela": len(em_observacao),
        },
        "observacao": em_observacao[:20],
    }
