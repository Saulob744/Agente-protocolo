import re
from typing import Callable, Dict, List
from src.ai.analyzer import ProtocoloAIAnalyzer
from src.scraper.monitor import ProtocoloMonitor
from src.utils.logger import get_logger

logger = get_logger(__name__)


def criar_ferramentas_eprotocolo(
    monitor: ProtocoloMonitor,
    analyzer: ProtocoloAIAnalyzer,
    gerar_docx: bool = True,
) -> List[Callable]:
    """
    Cria os 5 botões (Tools) conectados à mesma janela aberta do navegador
    e ao analisador de IA, mantendo controle de estado e logs de DEBUG em cada ação.
    """
    estado = {
        "aba_pendencias_lida": False,
        "aba_local_lida": False,
        "fila_mapeada": {},       # numero_limpo -> dicionário de metadados da tabela
        "concluidos_sessao": set(),
    }

    def _resumo_pendencias_restantes() -> str:
        faltam_protocolos = [
            num for num in estado["fila_mapeada"] if num not in estado["concluidos_sessao"]
        ]
        faltam_abas = []
        if not estado["aba_pendencias_lida"]:
            faltam_abas.append("ler_aba_minhas_pendencias")
        if not estado["aba_local_lida"]:
            faltam_abas.append("ler_aba_protocolos_no_local")

        if faltam_abas:
            dica = f"Próxima ação recomendada: chamar '{faltam_abas[0]}'."
        elif faltam_protocolos:
            dica = f"Próxima ação recomendada: chamar 'processar_protocolo' com numero_protocolo='{faltam_protocolos[0]}'."
        else:
            dica = "Tudo concluído! Próxima ação obrigatória: responder acao='FINALIZAR'."

        return (
            f"[Placar da Sessão] Protocolos pendentes na fila mapeada: {faltam_protocolos or 'Nenhum'} | "
            f"Abas ainda não lidas: {faltam_abas or 'Nenhuma (todas lidas)'} | {dica}"
        )

    # -----------------------------------------------------------------
    # TOOL 1: OBSERVAR ONDE ESTAMOS
    # -----------------------------------------------------------------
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

    # -----------------------------------------------------------------
    # TOOL 2: LOGIN SEGURO VIA COFRE (.ENV)
    # -----------------------------------------------------------------
    def fazer_login_seguro() -> str:
        """
        Autentica no e-Protocolo usando as credenciais protegidas no arquivo .env.
        Use APENAS quando observar_pagina_atual indicar status Deslogado.
        """
        logger.debug("[Tool -> Entrada] fazer_login_seguro()")
        try:
            msg = monitor.garantir_login()
            retorno = f"{msg}\nAgora inspecione as abas 'ler_aba_minhas_pendencias' e 'ler_aba_protocolos_no_local'."
            logger.debug(f"[Tool <- Saída] fazer_login_seguro: {retorno}")
            return retorno
        except Exception as e:
            logger.exception(f"[ERRO DEBUG Tool] fazer_login_seguro falhou: {e}")
            return f"Erro crítico ao realizar login: {e}"

    # -----------------------------------------------------------------
    # TOOL 3: LER GUIA 'MINHAS PENDÊNCIAS' (#div_pendencias)
    # -----------------------------------------------------------------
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
            for reg in registros:
                num = reg["protocolo_limpo"]
                if analyzer.ja_foi_analisado(num, reg.get("data_envio", ""), exigir_docx=gerar_docx):
                    ja_vistos += 1
                    continue
                reg["origem_aba"] = "Minhas Pendências"
                estado["fila_mapeada"][num] = reg
                novos.append(
                    f"- {num} ({reg['protocolo']}) | Fluxo: {reg['tipo_fluxo']} | "
                    f"Assinatura: {reg['status_assinatura']} | Dias: {reg['dias_no_local']} | "
                    f"Detalhe: {reg['detalhamento']}"
                )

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
            logger.debug(f"[Tool <- Saída] ler_aba_minhas_pendencias:\n{resumo}")
            return resumo
        except Exception as e:
            logger.exception(f"[ERRO DEBUG Tool] ler_aba_minhas_pendencias falhou: {e}")
            return f"Erro ao ler aba Minhas Pendências: {e}"

    # -----------------------------------------------------------------
    # TOOL 4: LER GUIA 'PROTOCOLOS NO LOCAL' SEM DONO (#div_protocolos)
    # -----------------------------------------------------------------
    def ler_aba_protocolos_no_local() -> str:
        """
        Abre a aba 'Protocolos no Local' (#div_protocolos), filtra pelo setor configurado
        e lista APENAS os protocolos sem responsável (identificados por icon_capturar.svg).
        """
        logger.debug("[Tool -> Entrada] ler_aba_protocolos_no_local()")
        try:
            registros = monitor.listar_protocolos_no_local()
            estado["aba_local_lida"] = True

            novos = []
            ja_vistos = 0
            for reg in registros:
                num = reg["protocolo_limpo"]
                if analyzer.ja_foi_analisado(num, reg.get("data_envio", ""), exigir_docx=gerar_docx):
                    ja_vistos += 1
                    continue
                reg["origem_aba"] = "Protocolos no Local (Sem Responsável)"
                estado["fila_mapeada"][num] = reg
                novos.append(
                    f"- {num} ({reg['protocolo']}) | Fluxo: GERAR_DESPACHO | "
                    f"Interessado: {reg['interessado']} | Dias: {reg['dias_no_local']} | "
                    f"Detalhe: {reg['detalhamento']}"
                )

            if not novos:
                resumo = (
                    f"Aba 'Protocolos no Local' verificada: {len(registros)} sem dono na tabela "
                    f"({ja_vistos} já analisados anteriormente, 0 novos).\n{_resumo_pendencias_restantes()}"
                )
            else:
                lista_txt = "\n".join(novos)
                resumo = (
                    f"Aba 'Protocolos no Local' verificada ({len(novos)} sem dono novos para processar, {ja_vistos} já analisados):\n"
                    f"{lista_txt}\n{_resumo_pendencias_restantes()}"
                )
            logger.debug(f"[Tool <- Saída] ler_aba_protocolos_no_local:\n{resumo}")
            return resumo
        except Exception as e:
            logger.exception(f"[ERRO DEBUG Tool] ler_aba_protocolos_no_local falhou: {e}")
            return f"Erro ao ler aba Protocolos no Local: {e}"

    # -----------------------------------------------------------------
    # TOOL 5: PROCESSAR UM PROTOCOLO (DOWNLOAD PDF + SALA SEPARADA IA)
    # -----------------------------------------------------------------
    def processar_protocolo(numero_protocolo: str) -> str:
        """
        Baixa o PDF do protocolo informado em aba auxiliar e gera na Sala Separada:
        - Relatório Executivo + Pré-Despacho (quando fluxo normal), OU
        - Alerta de Assinatura curto de 2 linhas (quando há pendência de assinatura).
        Passe apenas um número real listado pelas ferramentas de leitura das abas!
        """
        numero_limpo = re.sub(r"\D", "", str(numero_protocolo))
        logger.debug(f"[Tool -> Entrada] processar_protocolo(numero_protocolo='{numero_limpo}')")

        if not estado["aba_pendencias_lida"] and not estado["aba_local_lida"]:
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
        modo = metadados.get("tipo_fluxo", "GERAR_DESPACHO")

        try:
            # Se o usuário pediu Despacho (.docx) e o protocolo já tem resumo válido sem nova movimentação,
            # gera o .docx direto em segundos sem precisar baixar PDF nem rechamar o Ollama!
            if gerar_docx and modo != "ALERTA_ASSINATURA":
                docx_aproveitado = analyzer.gerar_docx_de_resumo_existente(numero_limpo, metadados=metadados)
                if docx_aproveitado:
                    estado["concluidos_sessao"].add(numero_limpo)
                    retorno = (
                        f"Sucesso (resumo já existente aproveitado): Despacho Word gerado em '{docx_aproveitado}'.\n"
                        f"{_resumo_pendencias_restantes()}"
                    )
                    logger.debug(f"[Tool <- Saída] processar_protocolo: {retorno}")
                    return retorno

            texto_pdf = monitor.analisar_protocolo_especifico(numero_limpo)
            if not texto_pdf:
                estado["concluidos_sessao"].add(numero_limpo)
                return (
                    f"Falha ao extrair texto/PDF do protocolo {numero_limpo} (verifique logs_debug/). "
                    f"Avance para o próximo.\n{_resumo_pendencias_restantes()}"
                )

            caminho_salvo = analyzer.analisar_protocolo(
                numero_protocolo=numero_limpo,
                texto_documento=texto_pdf,
                modo=modo,
                metadados=metadados,
                gerar_docx=gerar_docx,
            )
            estado["concluidos_sessao"].add(numero_limpo)

            if not caminho_salvo:
                return (
                    f"Erro na geração de IA para {numero_limpo}. {_resumo_pendencias_restantes()}"
                )

            retorno = (
                f"Sucesso: Protocolo {metadados.get('protocolo', numero_limpo)} processado no modo "
                f"'{modo}' e salvo em '{caminho_salvo}'.\n{_resumo_pendencias_restantes()}"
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
