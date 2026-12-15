from typing import Callable, Optional
from config.settings import settings
from src.agent.brain import executar_loop_agente
from src.agent.tools import criar_ferramentas_eprotocolo
from src.ai.analyzer import ProtocoloAIAnalyzer
from src.browser.session import aplicar_baixa_prioridade_windows, get_browser_session
from src.scraper.monitor import ProtocoloMonitor
from src.utils.logger import ARQUIVO_LOG_SESSAO, PASTA_DEBUG, get_logger, salvar_evidencia_debug

logger = get_logger(__name__)


def run_agent(
    modo_rapido: bool = False,
    caminho_modelo_docx: Optional[str] = None,
    pasta_relatorios: Optional[str] = None,
    ao_atualizar_progresso: Optional[Callable[[int, int, str], None]] = None,
):
    """
    Executa a triagem completa do e-Protocolo:
    - modo_rapido=False: Análise completa + geração de despacho oficial (.docx).
    - modo_rapido=True:  Apenas resumo executivo (.md), sem gerar .docx.
    """
    aplicar_baixa_prioridade_windows()

    logger.info("============================================================")
    logger.info("=== INICIANDO AGENTE AUTÔNOMO DE TRIAGEM (e-PROTOCOLO) ===")
    logger.info(
        f"Configuração ativa -> Modelo: {settings.OLLAMA_MODEL} | Threads CPU: {settings.OLLAMA_NUM_THREAD} "
        f"| Modo Rápido: {modo_rapido} | Headless: {settings.HEADLESS} | Debug: {settings.DEBUG_MODE}"
    )
    logger.info(f"Logs detalhados e prints salvos em: {PASTA_DEBUG}/ ({ARQUIVO_LOG_SESSAO})")
    logger.info("============================================================")

    analyzer = ProtocoloAIAnalyzer(
        pasta_relatorios=pasta_relatorios,
        caminho_modelo_docx=caminho_modelo_docx,
    )

    with get_browser_session() as context:
        page = context.pages[0] if context.pages else context.new_page()
        monitor = ProtocoloMonitor(page)
        ferramentas = criar_ferramentas_eprotocolo(
            monitor=monitor,
            analyzer=analyzer,
            gerar_docx=not modo_rapido,
            ao_atualizar_progresso=ao_atualizar_progresso,
        )

        missao = (
            "Inicie a triagem completa do e-Protocolo: "
            "1) Observe a página atual; "
            "2) Faça login seguro se estiver deslogado; "
            "3) Inspecione a aba 'Minhas Pendências' e a aba 'Protocolos no Local'; "
            "4) Processe todos os protocolos novos encontrados (um por vez) até zerar o placar."
        )

        try:
            resumo_agente = executar_loop_agente(
                objetivo_missao=missao,
                lista_funcoes=ferramentas,
                max_passos=50,
            )
            caminho_painel = analyzer.consolidar_painel_sessao()

            print("\n" + "=" * 65)
            print("RESUMO FINAL DO AGENTE:")
            print(resumo_agente)
            print("-" * 65)
            print(f"Painel consolidado salvo em : {caminho_painel}")
            print(f"Logs e prints de debug em   : {PASTA_DEBUG}/")
            print("=" * 65 + "\n")
            return caminho_painel

        except KeyboardInterrupt:
            logger.warning("[Parada Manual] Execução interrompida pelo usuário (Ctrl+C).")
            return analyzer.consolidar_painel_sessao()
        except Exception as e:
            logger.exception(f"[ERRO FATAL] Ocorreu uma falha inesperada no fluxo principal: {e}")
            salvar_evidencia_debug(page, "erro_fatal_main", salvar_html=True)
            raise
        finally:
            logger.info("=== Encerrando sessão do Agente ===")


if __name__ == "__main__":
    run_agent()
