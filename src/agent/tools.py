# src/agent/tools.py

from langchain_core.tools import tool
from src.scraper.monitor import ProtocoloMonitor
from src.browser.session import get_browser_session
from config.settings import settings
from src.utils.logger import get_logger

logger = get_logger(__name__)

# -------------------------------------------------------------------------
# O MISTÉRIO DO @tool:
# Quando você coloca `@tool` em cima de uma função, o LangChain lê o 
# "docstring" (o texto em vermelho abaixo) e envia para a IA. 
# É LENDO ESSE TEXTO que a IA decide se deve usar essa ferramenta ou não.
# Se o texto for ruim, a IA fica burra. Se for bom, ela trabalha perfeitamente.
# -------------------------------------------------------------------------

@tool
def listar_protocolos_pendentes() -> str:
    """
    ÚTIL PARA DESCOBRIR O QUE PRECISA SER FEITO NA FILA DO E-PROTOCOLO.
    Use esta ferramenta PRIMEIRO para entrar na caixa do setor SESP/CTIC/SGD 
    e descobrir quantos e quais protocolos estão aguardando análise.
    Retorna uma lista de números de protocolos separados por vírgula.
    """
    logger.info("[Agent Action] Acionando Playwright para listar fila...")
    
    try:
        with get_browser_session() as context:
            page = context.pages[0] if context.pages else context.new_page()
            
            # Navegação base e garantia de login
            page.goto(settings.URL_PROTOCOLO, wait_until="domcontentloaded")
            page.wait_for_url("https://www.eprotocolo.pr.gov.br/spiweb**", timeout=20000)
            
            monitor = ProtocoloMonitor(page)
            monitor.preparar_caixa_de_trabalho()
            
            # Pega a lista (ex: ['12345', '67890']) e transforma em texto 
            # porque LLMs lidam melhor com textos do que com listas complexas
            protocolos = monitor.listar_protocolos_nao_analisados()
            
            if not protocolos:
                return "A fila está limpa. Não há protocolos pendentes no momento."
            
            return f"Encontrei os seguintes protocolos pendentes: {', '.join(protocolos)}"
            
    except Exception as e:
        logger.error(f"[Agent Tool Error] Falha ao listar fila: {e}")
        return f"Erro ao tentar ler a fila do sistema: {str(e)}. Tente novamente mais tarde."


@tool
def ler_conteudo_do_protocolo(numero_protocolo: str) -> str:
    """
    OBRIGATÓRIO PARA ENTENDER DO QUE SE TRATA UM PROCESSO.
    Recebe OBRIGATORIAMENTE um número de protocolo (ex: '267633118').
    Baixa o PDF original do processo no sistema do Governo e extrai todo o texto.
    Use o resultado desta ferramenta para basear sua resposta ou resumo executivo.
    """
    logger.info(f"[Agent Action] Baixando PDF do protocolo {numero_protocolo}...")
    
    try:
        with get_browser_session() as context:
            page = context.pages[0] if context.pages else context.new_page()
            
            # Navegação base
            page.goto(settings.URL_PROTOCOLO, wait_until="domcontentloaded")
            page.wait_for_url("https://www.eprotocolo.pr.gov.br/spiweb**", timeout=20000)
            
            monitor = ProtocoloMonitor(page)
            texto_pdf = monitor.analisar_protocolo_especifico(numero_protocolo)
            
            if not texto_pdf:
                return f"Erro: O documento do protocolo {numero_protocolo} estava vazio ou protegido."
            
            return texto_pdf
            
    except Exception as e:
        logger.error(f"[Agent Tool Error] Falha ao ler PDF {numero_protocolo}: {e}")
        return f"Erro de automação ao tentar baixar o protocolo {numero_protocolo}. Avise o usuário que houve falha técnica."