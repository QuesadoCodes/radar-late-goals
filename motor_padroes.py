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


def _avaliar_impacto_vermelho(
    partida: Dict[str, Any],
    cenario: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Classifica o impacto tático real de cartões vermelhos na partida:
    - 'favoravel' (+20 pts): adversário do favorito expulso, 10x10, ou time com 11 criando pressão real.
    - 'neutro' (+8 pts): expulsão sem pressão comprovada ainda, mas sem perfil claro de trava.
    - 'armadilha' (-8 pts): favorito/mandante mais forte expulso em 0-0 (ou retranca sem grandes chances do time com 11).
    """
    vermelhos = partida["cartoes_vermelhos"]
    total = int(vermelhos.get("total") or 0)
    if total <= 0:
        return {
            "tem_vermelho": False,
            "classificacao": "nenhum",
            "pontos_score": 0,
            "ajuste_prob": 0.0,
            "badge": None,
            "resumo": "",
            "minutos_desde_expulsao": None,
        }

    home_nome = partida["mandante"]["nome"]
    away_nome = partida["visitante"]["nome"]
    minuto = int(partida["minuto"])
    total_gols = int(partida["total_gols_atual"])
    odds = partida["odds_pre"]
    stats = partida["estatisticas_2t"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]

    eventos = vermelhos.get("eventos") or []
    primeiro = eventos[0] if eventos else {"lado": "home", "minuto": None}
    min_exp = primeiro.get("minuto")
    mins_desde = max(0, minuto - int(min_exp)) if isinstance(min_exp, (int, float)) else None

    # Expulsão dos dois lados (10x10) abre muito espaço
    if vermelhos.get("home", 0) >= 1 and vermelhos.get("away", 0) >= 1:
        return {
            "tem_vermelho": True,
            "classificacao": "favoravel",
            "pontos_score": 16,
            "ajuste_prob": 4.5,
            "badge": {"texto": "10x10 · ESPAÇO ABERTO (+16)", "tipo": "vermelho"},
            "resumo": "Expulsão dos dois lados (10x10) aumenta espaços e fadiga defensiva (+16 pts).",
            "minutos_desde_expulsao": mins_desde,
        }

    lado_expulso = "home" if vermelhos.get("home", 0) >= 1 else "away"
    lado_com_11 = "away" if lado_expulso == "home" else "home"
    nome_expulso = home_nome if lado_expulso == "home" else away_nome
    nome_com_11 = home_nome if lado_com_11 == "home" else away_nome

    odd_expulso = odds.get(lado_expulso)
    odd_com_11 = odds.get(lado_com_11)
    fav_lado = odds.get("favorito_lado")

    sot_11 = stats["shots_on_target"][lado_com_11]
    bc_11 = stats["big_chances"][lado_com_11]
    sib_11 = stats["shots_inside_box"][lado_com_11]
    corners_11 = stats.get("corners", {}).get(lado_com_11, 0)
    media_11 = float((hist_h if lado_com_11 == "home" else hist_a).get("media_gols_10j") or 0.0)

    expulso_era_mais_forte = False
    if odd_expulso is not None and odd_com_11 is not None and odd_expulso < odd_com_11:
        expulso_era_mais_forte = True
    elif fav_lado == lado_expulso:
        expulso_era_mais_forte = True

    min_txt = f" aos {int(min_exp)}'" if isinstance(min_exp, (int, float)) else ""
    tempo_decorrido_txt = f" (há {mins_desde} min)" if mins_desde is not None else ""

    # 1) ARMADILHA: time mais forte/mandante expulso em 0-0 (ou placar travado) e time com 11 sem pressão real
    com_11_sem_criacao = (bc_11 == 0) and (sib_11 <= 2) and (sot_11 <= 2)
    com_11_azarao_baixo = (odd_com_11 is not None and odd_com_11 >= 2.80) and (media_11 > 0 and media_11 <= 2.35)

    if expulso_era_mais_forte and total_gols == 0 and (com_11_sem_criacao or com_11_azarao_baixo):
        return {
            "tem_vermelho": True,
            "classificacao": "armadilha",
            "pontos_score": -8,
            "ajuste_prob": -6.0,
            "badge": {"texto": "ALERTA: VERMELHO TRAVA (-8)", "tipo": "vermelho"},
            "resumo": (
                f"Alerta de armadilha: {nome_expulso} (time mais forte) teve jogador expulso{min_txt}{tempo_decorrido_txt} "
                f"em 0-0 e tende a retrancar; {nome_com_11} soma apenas {sot_11} chute(s) no alvo, {bc_11} grande(s) chance(s) "
                f"e {corners_11} escanteio(s) no 2ºT."
            ),
            "minutos_desde_expulsao": mins_desde,
        }

    if expulso_era_mais_forte and total_gols <= 1 and bc_11 == 0 and sot_11 <= 1 and (mins_desde is not None and mins_desde >= 6):
        return {
            "tem_vermelho": True,
            "classificacao": "armadilha",
            "pontos_score": -8,
            "ajuste_prob": -5.0,
            "badge": {"texto": "ALERTA: VERMELHO TRAVA (-8)", "tipo": "vermelho"},
            "resumo": (
                f"Alerta: {nome_expulso} levou vermelho{min_txt}{tempo_decorrido_txt}, mas {nome_com_11} não converteu "
                f"a vantagem numérica em pressão real ({sot_11} chute no alvo, 0 grandes chances no 2ºT)."
            ),
            "minutos_desde_expulsao": mins_desde,
        }

    # 2) FAVORÁVEL: favorito com 11 em campo OU time com 11 pressionando forte OU jogo já aberto
    com_11_pressionando = (bc_11 >= 1) or (sot_11 >= 3) or (sot_11 >= 2 and sib_11 >= 3)
    if (fav_lado == lado_com_11) or com_11_pressionando or (total_gols >= 2 and abs(partida["mandante"]["gols"] - partida["visitante"]["gols"]) <= 1):
        return {
            "tem_vermelho": True,
            "classificacao": "favoravel",
            "pontos_score": 20,
            "ajuste_prob": 5.5,
            "badge": {"texto": "VERMELHO A FAVOR (+20)", "tipo": "vermelho"},
            "resumo": (
                f"Gatilho forte: {nome_expulso} com jogador expulso{min_txt}{tempo_decorrido_txt}; "
                f"{nome_com_11} joga com 1 a mais e já registra {sot_11} chute(s) no alvo e {bc_11} grande(s) chance(s) no 2ºT (+20 pts)."
            ),
            "minutos_desde_expulsao": mins_desde,
        }

    # 3) NEUTRO: expulsão sem armadilha clara, mas ainda sem pressão consolidada
    return {
        "tem_vermelho": True,
        "classificacao": "neutro",
        "pontos_score": 8,
        "ajuste_prob": 1.5,
        "badge": {"texto": "VERMELHO · MONITORAR (+8)", "tipo": "amarelo"},
        "resumo": (
            f"Cartão vermelho para {nome_expulso}{min_txt}{tempo_decorrido_txt}: bônus moderado (+8 pts) "
            f"enquanto {nome_com_11} confirma pressão efetiva no 2ºT."
        ),
        "minutos_desde_expulsao": mins_desde,
    }


def _calcular_score(
    partida: Dict[str, Any],
    cenario: Dict[str, Any],
    impacto_vermelho: Optional[Dict[str, Any]] = None,
) -> Tuple[int, Dict[str, int]]:
    """Calcula pontuação de 0 a 100 detalhada por pilar + impacto contextual do cartão vermelho."""
    stats = partida["estatisticas_2t"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]
    imp_red = impacto_vermelho if impacto_vermelho is not None else _avaliar_impacto_vermelho(partida, cenario)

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

    # 4. Impacto Contextual do Cartão Vermelho (+20 favorável / +8 neutro / -8 armadilha)
    pts_vermelho = int(imp_red["pontos_score"])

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
    impacto_vermelho: Optional[Dict[str, Any]] = None,
) -> Dict[str, float]:
    """
    Calcula Probabilidade Real (P_real) de sair >= +1 gol até o fim da partida,
    Odd Justa (1 / P_real) e Odd Mínima Recomendada (+4% EV = Odd Justa * 1.04).
    """
    minuto = int(partida["minuto"])
    stats = partida["estatisticas_2t"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]
    imp_red = impacto_vermelho if impacto_vermelho is not None else _avaliar_impacto_vermelho(partida, cenario)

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

    # Impacto contextual do cartão vermelho (favorável soma, armadilha reduz)
    prob += float(imp_red["ajuste_prob"])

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


def _gerar_diagnostico(
    partida: Dict[str, Any],
    cenario: Dict[str, Any],
    impacto_vermelho: Optional[Dict[str, Any]] = None,
) -> List[str]:
    """
    Gera de 3 a 5 bullet points objetivos explicando o motivo matemático e comportamental
    do valor na partida.
    """
    motivos: List[str] = []
    odds = partida["odds_pre"]
    stats = partida["estatisticas_2t"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]
    imp_red = impacto_vermelho if impacto_vermelho is not None else _avaliar_impacto_vermelho(partida, cenario)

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

    # Bullet 5: Impacto contextual de cartão vermelho
    if imp_red["tem_vermelho"] and imp_red["resumo"]:
        motivos.append(imp_red["resumo"])

    return motivos[:5]


def avaliar_momentum_e_veredito(
    partida: Dict[str, Any],
    snapshots: Optional[List[Dict[str, Any]]] = None,
    cenario: Optional[Dict[str, Any]] = None,
    precificacao: Optional[Dict[str, float]] = None,
    score: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Analisa a evolução recente da partida (deltas dos últimos minutos) e gera
    um parecer tático objetivo respondendo: 'Ainda vale entrar nesta aposta agora?'.
    """
    minuto = int(partida["minuto"])
    total_gols = int(partida["total_gols_atual"])
    stats = partida["estatisticas_2t"]
    odds = partida["odds_pre"]
    hist_h = partida["historico"]["home"]
    hist_a = partida["historico"]["away"]

    sot_total = stats["shots_on_target"]["total"]
    bc_total = stats["big_chances"]["total"]
    sib_total = stats["shots_inside_box"]["total"]
    ts_total = stats.get("total_shots", {}).get("total", 0)
    corners_total = stats.get("corners", {}).get("total", 0)

    imp_red = _avaliar_impacto_vermelho(partida, cenario)

    # Calcula deltas em relação ao snapshot de referência (~5-10 min atrás ou inicial)
    snaps = snapshots or []
    delta_min = 0
    delta_sot = 0
    delta_bc = 0
    delta_sib = 0
    delta_shots = 0
    delta_corners = 0
    delta_gols = 0
    gols_inicial = total_gols

    if snaps:
        primeiro = snaps[0]
        gols_inicial = int(primeiro.get("total_gols", total_gols))
        delta_gols = max(0, total_gols - gols_inicial)

        # Escolhe snapshot de ~6 minutos atrás (ou o mais antigo disponível)
        ref = primeiro
        for s in reversed(snaps[:-1]):
            if (minuto - int(s.get("minuto", minuto))) >= 5:
                ref = s
                break

        delta_min = max(0, minuto - int(ref.get("minuto", minuto)))
        delta_sot = max(0, sot_total - int(ref.get("sot", sot_total)))
        delta_bc = max(0, bc_total - int(ref.get("bc", bc_total)))
        delta_sib = max(0, sib_total - int(ref.get("sib", sib_total)))
        delta_shots = max(0, ts_total - int(ref.get("total_shots", ts_total)))
        delta_corners = max(0, corners_total - int(ref.get("corners", corners_total)))

    # Monta resumo de variação recente
    partes_delta: List[str] = []
    if delta_bc > 0:
        partes_delta.append(f"+{delta_bc} GC")
    if delta_sot > 0:
        partes_delta.append(f"+{delta_sot} Ch.Alvo")
    if delta_sib > 0:
        partes_delta.append(f"+{delta_sib} Área")
    if delta_corners > 0:
        partes_delta.append(f"+{delta_corners} Esc.")

    if delta_min > 0 and partes_delta:
        texto_momentum = f"Últimos {delta_min} min: {' · '.join(partes_delta)}"
    elif delta_min >= 5:
        texto_momentum = f"Últimos {delta_min} min: sem novas finalizações perigosas"
    else:
        texto_momentum = "Iniciando rastreamento de momentum em tempo real"

    # Classificação do momentum e decisão tática
    pontos_favor: List[str] = []
    riscos: List[str] = []

    media_comb = round(
        (float(hist_h.get("media_gols_10j") or 0) + float(hist_a.get("media_gols_10j") or 0)) / 2.0,
        2,
    )
    pct_2t_comb = round(
        (float(hist_h.get("pct_gol_2t") or 0) + float(hist_a.get("pct_gol_2t") or 0)) / 2.0,
        1,
    )
    pct_61_comb = round(
        (float(hist_h.get("pct_gol_61_plus") or 0) + float(hist_a.get("pct_gol_61_plus") or 0)) / 2.0,
        1,
    )

    if sot_total >= 3:
        pontos_favor.append(f"Pressão ativa no 2ºT: {sot_total} chutes no alvo e {sib_total} finalizações dentro da área.")
    elif sot_total >= 2:
        pontos_favor.append(f"Volume moderado no 2ºT: {sot_total} chutes no alvo ({ts_total} finalizações totais).")

    if bc_total >= 1:
        pontos_favor.append(f"Chances reais criadas: {bc_total} grande(s) chance(s) no 2º tempo.")
    else:
        riscos.append("Nenhuma grande chance clara registrada no 2º tempo até agora.")

    if media_comb > total_gols:
        pontos_favor.append(
            f"Déficit estatístico: média combinada de {media_comb:.2f} gols/jogo contra {total_gols} gol(s) até os {minuto}'."
        )
    if pct_2t_comb >= 75:
        pontos_favor.append(f"Histórico tardio favorável: {pct_2t_comb:.0f}% gol no 2ºT e {pct_61_comb:.0f}% após os 60'.")

    if delta_sot >= 1 or delta_bc >= 1:
        pontos_favor.append(f"Momentum recente positivo ({texto_momentum}).")
    elif delta_min >= 6:
        riscos.append(f"Jogo esfriou recentemente ({texto_momentum}).")

    if imp_red["tem_vermelho"]:
        if imp_red["classificacao"] == "favoravel":
            pontos_favor.append(imp_red["resumo"])
        elif imp_red["classificacao"] == "armadilha":
            riscos.append(imp_red["resumo"])
        else:
            riscos.append(imp_red["resumo"])

    if minuto >= 80:
        riscos.append(f"Minuto avançado ({minuto}'): janela de tempo curta exige odd bem mais alta.")
    if total_gols == 0 and corners_total <= 1 and bc_total == 0:
        riscos.append("Placar zerado (0-0) com baixíssima pressão territorial (poucos escanteios e 0 grandes chances).")

    odd_rec = precificacao["odd_recomendada"] if precificacao else None
    odd_rec_txt = f">= {odd_rec:.2f}" if odd_rec else "com +EV validado"

    # Define veredito principal
    if delta_gols > 0:
        status_code = "gol"
        badge_momentum = "GOL CONFIRMADO"
        veredito = f"GOL SAIU (+{delta_gols} GOL) · MERCADO BATEU"
        nivel = "ciano"
        recomendacao = "O gol previsto já aconteceu desde o início do acompanhamento. Evite reentrar no calor sem nova leitura."
    elif imp_red["classificacao"] == "armadilha":
        status_code = "armadilha"
        badge_momentum = "VERMELHO TRAVA · EVITAR"
        veredito = "FICAR DE FORA · VERMELHO ARMADILHA"
        nivel = "vermelho"
        recomendacao = "Não force entrada. O time mais forte levou vermelho em placar travado e a tendência é retranca/cera."
    elif minuto >= 82 and bc_total == 0 and delta_sot == 0:
        status_code = "frio"
        badge_momentum = "ESFRIOU · TEMPO CURTO"
        veredito = "NÃO VALE · JOGO TRAVADO NO FIM"
        nivel = "vermelho"
        recomendacao = f"Aos {minuto}' sem grandes chances e sem criação recente, o risco de encerrar sem gol é alto."
    elif delta_min >= 6 and delta_sot == 0 and delta_bc == 0 and delta_sib <= 1:
        status_code = "frio"
        badge_momentum = "JOGO ESFRIOU"
        veredito = "CAUTELA · PRESSÃO ESFRIOU"
        nivel = "amarelo"
        recomendacao = f"Aguarde uma nova onda de pressão (chute no alvo / escanteio seguido) ou só entre com odd bem acima de {odd_rec_txt}."
    elif (delta_bc >= 1) or (delta_sot >= 2) or (delta_sot >= 1 and (delta_sib >= 2 or delta_corners >= 2)) or (bc_total >= 2 and minuto <= 78):
        status_code = "quente"
        badge_momentum = "MOMENTUM QUENTE"
        veredito = f"VALE ENTRAR · PRESSÃO ATIVA (ODD {odd_rec_txt})"
        nivel = "verde"
        recomendacao = f"Cenário vivo com pressão recente comprovada. Valide a odd na 1win/99play ({odd_rec_txt}) e entre com gestão 1/4 Kelly."
    elif (score is not None and score >= 70) and minuto <= 78 and len(riscos) <= 1:
        status_code = "estavel"
        badge_momentum = "CENÁRIO SÓLIDO"
        veredito = f"AINDA VALE · VALIDAR ODD ({odd_rec_txt})"
        nivel = "verde"
        recomendacao = f"Estatísticas e padrão continuam favoráveis. Só confirme se a odd na casa estiver {odd_rec_txt}."
    else:
        status_code = "estavel"
        badge_momentum = "MONITORAR PRESSÃO"
        veredito = f"CAUTELA · AGUARDAR ODD {odd_rec_txt}"
        nivel = "amarelo"
        recomendacao = "Partida no limite dos critérios. Espere mais pressão ou odd mais alta antes de colocar stake."

    resumo_executivo = (
        f"{partida['mandante']['nome']} {partida['placar']} {partida['visitante']['nome']} ({minuto}' · {partida['liga']}). "
        f"No 2ºT soma {sot_total} chutes no alvo, {bc_total} grande(s) chance(s), {sib_total} finalizações na área e "
        f"{corners_total} escanteio(s). {texto_momentum}."
    )

    return {
        "status": status_code,
        "badge": badge_momentum,
        "nivel": nivel,
        "veredito": veredito,
        "texto_momentum": texto_momentum,
        "deltas": {
            "minutos": delta_min,
            "sot": delta_sot,
            "big_chances": delta_bc,
            "shots_inside_box": delta_sib,
            "total_shots": delta_shots,
            "corners": delta_corners,
            "gols_desde_inicio": delta_gols,
        },
        "impacto_vermelho": imp_red,
        "parecer_tatico": {
            "origem": "analisador_tatico_local",
            "veredito": veredito,
            "nivel": nivel,
            "resumo_executivo": resumo_executivo,
            "pontos_a_favor": pontos_favor[:4],
            "riscos_e_alertas": riscos[:4],
            "recomendacao_acao": recomendacao,
        },
    }


def avaliar_partida(
    partida: Dict[str, Any],
    snapshots: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    Avalia uma partida enriquecida e determina se ela entra no Radar 60' ou no Radar 70'.
    """
    minuto = int(partida["minuto"])
    cenario, motivos_rejeicao = _identificar_cenario(partida)
    impacto_vermelho = _avaliar_impacto_vermelho(partida, cenario)

    if cenario is None:
        return {
            "aprovado": False,
            "radar": None,
            "event_id": partida["event_id"],
            "impacto_vermelho": impacto_vermelho,
            "motivos_rejeicao": motivos_rejeicao,
        }

    score, breakdown = _calcular_score(partida, cenario, impacto_vermelho=impacto_vermelho)
    stats = partida["estatisticas_2t"]
    sot_total = stats["shots_on_target"]["total"]
    bc_total = stats["big_chances"]["total"]
    deficit = float(cenario["deficit_gols"])

    radar_destino: Optional[str] = None
    # Bloqueia entrada automática quando cartão vermelho caracteriza armadilha clara em 0-0
    if impacto_vermelho["classificacao"] == "armadilha":
        motivos_rejeicao.append(impacto_vermelho["resumo"])
    # RADAR 60 MIN (Janela: 55' a 67'): Score >= 65/100
    elif 55 <= minuto <= 67:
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
            "impacto_vermelho": impacto_vermelho,
            "motivos_rejeicao": motivos_rejeicao,
        }

    precificacao = _calcular_precificacao(partida, cenario, radar_destino, impacto_vermelho=impacto_vermelho)
    diagnostico = _gerar_diagnostico(partida, cenario, impacto_vermelho=impacto_vermelho)
    momentum = avaliar_momentum_e_veredito(
        partida,
        snapshots=snapshots,
        cenario=cenario,
        precificacao=precificacao,
        score=score,
    )

    badges: List[Dict[str, str]] = [
        {"texto": f"CENÁRIO {cenario['codigo']} · {cenario['badge']}", "tipo": cenario["cor_tema"]}
    ]
    if partida["odds_pre"]["classificacao"] == "superfavorito" and cenario["codigo"] == "C":
        badges.append({"texto": "SUPERFAVORITO", "tipo": "amarelo"})
    if impacto_vermelho["tem_vermelho"] and impacto_vermelho["badge"]:
        badges.append(impacto_vermelho["badge"])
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
        "impacto_vermelho": impacto_vermelho,
        "momentum": momentum,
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


def processar_partidas(
    partidas: List[Dict[str, Any]],
    snapshots_map: Optional[Dict[int, List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Processa todas as partidas coletadas e separa nas filas Radar 60' e Radar 70'."""
    radar_60: List[Dict[str, Any]] = []
    radar_70: List[Dict[str, Any]] = []
    em_observacao: List[Dict[str, Any]] = []
    smap = snapshots_map or {}

    for partida in partidas:
        eid = int(partida["event_id"])
        avaliacao = avaliar_partida(partida, snapshots=smap.get(eid))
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
