import re
from typing import Callable, List, Optional
from config.settings import settings
from src.ai.analyzer import ProtocoloAIAnalyzer
from src.scraper.monitor import ProtocoloMonitor
from src.utils.logger import get_logger

logger = get_logger(__name__)


def criar_ferramentas_eprotocolo(
    monitor: ProtocoloMonitor,
    analyzer: ProtocoloAIAnalyzer,
    gerar_docx: bool = True,
    ao_atualizar_progresso: Optional[Callable[[int, int, str], None]] = None,
) -> List[Callable]:
    setores_configurados = [
        s.strip() for s in (settings.SETORES_USUARIO or []) if s and str(s).strip()
    ]
    if not setores_configurados:
        setor_unico = (settings.SETOR_PROTOCOLO or "").strip()
        setores_configurados = [setor_unico] if setor_unico else [None]

    estado = {
        "aba_pendencias_lida": False,
        "setores": setores_configurados,
        "indice_caixa_atual": 0,
        "caixa_atual_lida": False,
        "fila_mapeada": {},
        "concluidos_sessao": set(),
    }

    def _emitir_progresso(mensagem: str) -> None:
        if not ao_atualizar_progresso:
            return
        total = len(estado["fila_mapeada"])
        concluidos = len(estado["concluidos_sessao"])
        try:
            ao_atualizar_progresso(concluidos, total, mensagem)
        except Exception:
            pass

    def _avancar_caixa_se_necessario():
        """Avança para a próxima caixa SOMENTE quando todos os protocolos mapeados da caixa atual foram concluídos."""
        faltam_protocolos = [
            num for num in estado["fila_mapeada"] if num not in estado["concluidos_sessao"]
        ]
        if faltam_protocolos:
            return

        if estado["aba_pendencias_lida"] and estado["caixa_atual_lida"]:
            if estado["indice_caixa_atual"] + 1 < len(estado["setores"]):
                estado["indice_caixa_atual"] += 1
                estado["caixa_atual_lida"] = False
                proxima = estado["setores"][estado["indice_caixa_atual"]]
                logger.info(
                    f"[Loop Caixas] Caixa anterior finalizada 100%. Avançando para próxima caixa "
                    f"({estado['indice_caixa_atual'] + 1}/{len(estado['setores'])}): {proxima}"
                )

    def _resumo_pendencias_restantes() -> str:
        _avancar_caixa_se_necessario()

        faltam_protocolos = [
            num for num in estado["fila_mapeada"] if num not in estado["concluidos_sessao"]
        ]
        total_caixas = len(estado["setores"])
        idx_caixa = estado["indice_caixa_atual"]
        todas_caixas_lidas = (idx_caixa >= total_caixas - 1) and estado["caixa_atual_lida"]

        if faltam_protocolos:
            caixa_em_curso = (
                estado["setores"][idx_caixa]
                if estado["caixa_atual_lida"] and idx_caixa < total_caixas
                else "Minhas Pendências"
            )
            dica = (
                f"Conclua primeiro todos os protocolos da caixa atual ({caixa_em_curso}). "
                f"Próxima ação obrigatória: chamar 'processar_protocolo' com numero_protocolo='{faltam_protocolos[0]}'."
            )
        elif not estado["aba_pendencias_lida"]:
            dica = "Próxima ação obrigatória: chamar 'ler_aba_minhas_pendencias'."
        elif not todas_caixas_lidas:
            caixa_alvo = estado["setores"][idx_caixa]
            dica = (
                f"Próxima caixa ({idx_caixa + 1}/{total_caixas}: '{caixa_alvo}'): "
                f"chame 'ler_aba_protocolos_no_local' para ler os protocolos desta caixa."
            )
        else:
            dica = "Todas as abas e todas as caixas foram 100% concluídas! Próxima ação obrigatória: responder acao='FINALIZAR'."

        status_caixas = (
            f"Caixa {idx_caixa + 1}/{total_caixas} ({estado['setores'][idx_caixa]})"
            if idx_caixa < total_caixas
            else "Todas concluídas"
        )
        return (
            f"[Placar da Sessão] Fila da etapa atual: {faltam_protocolos or 'Vazia'} | "
            f"Minhas Pendências lida: {estado['aba_pendencias_lida']} | "
            f"Etapa Caixas: {status_caixas} (lida={estado['caixa_atual_lida']}) | {dica}"
        )

    def observar_pagina_atual() -> str:
        """
        Inspeciona a página aberta no navegador e informa se estamos deslogados
        na Central de Segurança ou já autenticados no painel do e-Protocolo.
        Use SEMPRE como primeiro passo da execução.
        """
        logger.debug("[Tool -> Entrada] observar_pagina_atual()")
        try:
            mapa = monitor.observar_estado_pagina()
            retorno = f"{mapa}\n{_resumo_pendencias_restantes()}"
            logger.debug(f"[Tool <- Saída] observar_pagina_atual: {retorno}")
            return retorno
        except Exception as e:
            logger.exception(f"[ERRO DEBUG Tool] observar_pagina_atual falhou: {e}")
            return f"Erro ao observar página atual: {e}"

    def fazer_login_seguro() -> str:
        """
        Autentica no e-Protocolo usando as credenciais protegidas no arquivo .env.
        Use APENAS quando observar_pagina_atual indicar status Deslogado.
        """
        logger.debug("[Tool -> Entrada] fazer_login_seguro()")
        try:
            msg = monitor.garantir_login()
            retorno = f"{msg}\nAgora inspecione primeiro 'ler_aba_minhas_pendencias'."
            logger.debug(f"[Tool <- Saída] fazer_login_seguro: {retorno}")
            return retorno
        except Exception as e:
            logger.exception(f"[ERRO DEBUG Tool] fazer_login_seguro falhou: {e}")
            return f"Erro crítico ao realizar login: {e}"

    def ler_aba_minhas_pendencias() -> str:
        """
        Abre a aba 'Minhas Pendências' (#div_pendencias), verifica o ícone de assinatura
        (icon_confirmar.svg vs pendência de assinatura) e lista os protocolos novos para processar.
        """
        logger.debug("[Tool -> Entrada] ler_aba_minhas_pendencias()")
        try:
            registros = monitor.listar_minhas_pendencias()
            estado["aba_pendencias_lida"] = True

            novos = []
            ja_vistos = 0
            panorama = []
            for reg in registros:
                num = reg["protocolo_limpo"]
                ja_ok = analyzer.ja_foi_analisado(num, reg.get("data_envio", ""), exigir_docx=gerar_docx)
                reg_pan = dict(reg)
                reg_pan["triagem_status"] = "Já analisado" if ja_ok else f"Na fila ({reg['tipo_fluxo']})"
                panorama.append(reg_pan)
                if ja_ok:
                    ja_vistos += 1
                    continue
                reg["origem_aba"] = "Minhas Pendências"
                reg["caixa_origem"] = reg.get("local_atual") or (estado["setores"][0] or settings.SETOR_PROTOCOLO)
                estado["fila_mapeada"][num] = reg
                novos.append(
                    f"- {num} ({reg['protocolo']}) | Local: {reg.get('local_atual', '')} | Fluxo: {reg['tipo_fluxo']} | "
                    f"Situação: {reg.get('situacao_detalhada') or reg['status_assinatura']} | Dias: {reg['dias_no_local']} | "
                    f"Detalhe: {reg['detalhamento']}"
                )

            analyzer.pendencias_usuario = panorama
            analyzer.pendencias_verificadas = True

            if not novos:
                resumo = (
                    f"Aba 'Minhas Pendências' verificada: {len(registros)} na tabela "
                    f"({ja_vistos} já analisados anteriormente, 0 novos).\n{_resumo_pendencias_restantes()}"
                )
            else:
                lista_txt = "\n".join(novos)
                resumo = (
                    f"Aba 'Minhas Pendências' verificada ({len(novos)} novos para processar, {ja_vistos} já analisados):\n"
                    f"{lista_txt}\n{_resumo_pendencias_restantes()}"
                )
            _emitir_progresso(
                f"Minhas Pendências lida: {len(estado['fila_mapeada'])} protocolo(s) na fila."
            )
            logger.debug(f"[Tool <- Saída] ler_aba_minhas_pendencias:\n{resumo}")
            return resumo
        except Exception as e:
            logger.exception(f"[ERRO DEBUG Tool] ler_aba_minhas_pendencias falhou: {e}")
            return f"Erro ao ler aba Minhas Pendências: {e}"

    def ler_aba_protocolos_no_local() -> str:
        """
        Abre a aba 'Protocolos no Local' (#div_protocolos), seleciona a caixa atual da fila
        (uma caixa por ciclo, terminando todos os protocolos dela antes de passar para a próxima)
        e lista os protocolos sem responsável (icon_capturar.svg).
        """
        logger.debug("[Tool -> Entrada] ler_aba_protocolos_no_local()")
        try:
            faltam_antes = [num for num in estado["fila_mapeada"] if num not in estado["concluidos_sessao"]]
            if faltam_antes:
                return (
                    f"Bloqueado: Ainda existem protocolos pendentes da etapa anterior ({faltam_antes}). "
                    f"Processe todos eles antes de trocar de caixa!\n{_resumo_pendencias_restantes()}"
                )

            idx = estado["indice_caixa_atual"]
            total_caixas = len(estado["setores"])
            if idx >= total_caixas:
                return f"Todas as {total_caixas} caixas já foram lidas e processadas.\n{_resumo_pendencias_restantes()}"

            setor_atual = estado["setores"][idx]
            logger.info(f"[Loop Caixas] Lendo caixa {idx + 1}/{total_caixas}: {setor_atual}")
            registros = monitor.listar_protocolos_no_local(setor_alvo=setor_atual)
            estado["caixa_atual_lida"] = True

            novos = []
            ja_vistos = 0
            for reg in registros:
                num = reg["protocolo_limpo"]
                if num in estado["concluidos_sessao"] or num in estado["fila_mapeada"]:
                    ja_vistos += 1
                    continue
                if analyzer.ja_foi_analisado(num, reg.get("data_envio", ""), exigir_docx=gerar_docx):
                    ja_vistos += 1
                    continue
                caixa_nome = setor_atual or settings.SETOR_PROTOCOLO
                reg["caixa_origem"] = caixa_nome
                reg["origem_aba"] = f"Protocolos no Local ({caixa_nome})"
                estado["fila_mapeada"][num] = reg
                novos.append(
                    f"- {num} ({reg['protocolo']}) | Caixa: {caixa_nome} | Fluxo: GERAR_DESPACHO | "
                    f"Interessado: {reg['interessado']} | Dias: {reg['dias_no_local']} | "
                    f"Detalhe: {reg['detalhamento']}"
                )

            rotulo_caixa = f"Caixa {idx + 1}/{total_caixas} ({setor_atual or 'Padrão'})"
            if not novos:
                resumo = (
                    f"Aba 'Protocolos no Local' [{rotulo_caixa}] verificada: {len(registros)} sem dono na tabela "
                    f"({ja_vistos} já analisados anteriormente, 0 novos).\n{_resumo_pendencias_restantes()}"
                )
            else:
                lista_txt = "\n".join(novos)
                resumo = (
                    f"Aba 'Protocolos no Local' [{rotulo_caixa}] verificada ({len(novos)} sem dono novos para processar, {ja_vistos} já analisados):\n"
                    f"{lista_txt}\n{_resumo_pendencias_restantes()}"
                )
            _emitir_progresso(
                f"{rotulo_caixa}: {len(estado['fila_mapeada']) - len(estado['concluidos_sessao'])} pendente(s) na fila."
            )
            logger.debug(f"[Tool <- Saída] ler_aba_protocolos_no_local:\n{resumo}")
            return resumo
        except Exception as e:
            logger.exception(f"[ERRO DEBUG Tool] ler_aba_protocolos_no_local falhou: {e}")
            return f"Erro ao ler aba Protocolos no Local: {e}"

    def processar_protocolo(numero_protocolo: str) -> str:
        """
        Baixa o PDF do protocolo informado em aba auxiliar e gera na Sala Separada:
        - Relatório Executivo + Pré-Despacho (quando fluxo normal), OU
        - Alerta de Assinatura curto de 2 linhas (quando há pendência de assinatura).
        Passe apenas um número real listado pelas ferramentas de leitura das abas!
        """
        numero_limpo = re.sub(r"\D", "", str(numero_protocolo))
        logger.debug(f"[Tool -> Entrada] processar_protocolo(numero_protocolo='{numero_limpo}')")

        if not estado["aba_pendencias_lida"] and not estado["caixa_atual_lida"]:
            return (
                "Bloqueado: Leia primeiro 'ler_aba_minhas_pendencias' ou 'ler_aba_protocolos_no_local' "
                "antes de processar um protocolo."
            )

        if numero_limpo not in estado["fila_mapeada"]:
            return (
                f"Aviso: Protocolo '{numero_limpo}' não consta na fila mapeada das abas atuais. "
                f"{_resumo_pendencias_restantes()}"
            )

        if numero_limpo in estado["concluidos_sessao"]:
            return f"Protocolo {numero_limpo} já foi processado nesta sessão. {_resumo_pendencias_restantes()}"

        metadados = estado["fila_mapeada"][numero_limpo]
        prot_fmt = metadados.get("protocolo", numero_limpo)
        modo = metadados.get("tipo_fluxo", "GERAR_DESPACHO")
        _emitir_progresso(
            f"Processando {prot_fmt} ({len(estado['concluidos_sessao']) + 1}/{len(estado['fila_mapeada'])})..."
        )

        try:
            if gerar_docx and modo != "ALERTA_ASSINATURA":
                docx_aproveitado = analyzer.gerar_docx_de_resumo_existente(numero_limpo, metadados=metadados)
                if docx_aproveitado:
                    estado["concluidos_sessao"].add(numero_limpo)
                    _avancar_caixa_se_necessario()
                    rest = len(estado["fila_mapeada"]) - len(estado["concluidos_sessao"])
                    _emitir_progresso(
                        f"Concluído {len(estado['concluidos_sessao'])}/{len(estado['fila_mapeada'])} ({prot_fmt}). Restam {rest}."
                    )
                    retorno = (
                        f"Sucesso (resumo já existente aproveitado): Despacho Word gerado em '{docx_aproveitado}'.\n"
                        f"{_resumo_pendencias_restantes()}"
                    )
                    logger.debug(f"[Tool <- Saída] processar_protocolo: {retorno}")
                    return retorno

            texto_pdf = monitor.analisar_protocolo_especifico(numero_limpo)
            if not texto_pdf:
                estado["concluidos_sessao"].add(numero_limpo)
                _avancar_caixa_se_necessario()
                _emitir_progresso(f"Falha ao ler {prot_fmt}. Avançando...")
                return (
                    f"Falha ao extrair texto/PDF do protocolo {numero_limpo} (verifique logs_debug/). "
                    f"Avance para o próximo.\n{_resumo_pendencias_restantes()}"
                )

            metadados["andamentos_completo"] = monitor.ultimo_andamentos_extraido

            caminho_salvo = analyzer.analisar_protocolo(
                numero_protocolo=numero_limpo,
                texto_documento=texto_pdf,
                modo=modo,
                metadados=metadados,
                gerar_docx=gerar_docx,
            )
            estado["concluidos_sessao"].add(numero_limpo)
            _avancar_caixa_se_necessario()
            rest = len(estado["fila_mapeada"]) - len(estado["concluidos_sessao"])
            _emitir_progresso(
                f"Concluído {len(estado['concluidos_sessao'])}/{len(estado['fila_mapeada'])} ({prot_fmt}). Restam {rest}."
            )

            if not caminho_salvo:
                return f"Erro na geração de IA para {numero_limpo}. {_resumo_pendencias_restantes()}"

            retorno = (
                f"Sucesso: Protocolo {metadados.get('protocolo', numero_limpo)} (Caixa: {metadados.get('caixa_origem', '')}) "
                f"processado no modo '{modo}' e salvo em '{caminho_salvo}'.\n{_resumo_pendencias_restantes()}"
            )
            logger.debug(f"[Tool <- Saída] processar_protocolo: {retorno}")
            return retorno
        except Exception as e:
            logger.exception(f"[ERRO DEBUG Tool] processar_protocolo({numero_limpo}) falhou: {e}")
            estado["concluidos_sessao"].add(numero_limpo)
            return f"Erro inesperado ao processar {numero_limpo}: {e}\n{_resumo_pendencias_restantes()}"

    return [
        observar_pagina_atual,
        fazer_login_seguro,
        ler_aba_minhas_pendencias,
        ler_aba_protocolos_no_local,
        processar_protocolo,
    ]