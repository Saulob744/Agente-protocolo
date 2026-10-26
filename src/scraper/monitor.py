import os
import pdfplumber
from src.utils.logger import get_logger

logger = get_logger(__name__)

class ProtocoloMonitor:
    def __init__(self, page):
        self.page = page
        self.pasta_pdfs = "./temp_pdfs"
        os.makedirs(self.pasta_pdfs, exist_ok=True)

    def preparar_caixa_de_trabalho(self):
        """
        Navega para a aba 'Protocolos no Local', define o setor via select_option e dispara a busca.
        """
        from config.settings import settings

        logger.info("--- Preparando a Caixa de Trabalho ---")
        
        # PASSO 1: Abrir a aba Protocolos no Local
        logger.info("[PASSO 1] Clicando na aba 'Protocolos no Local'...")
        aba_local = self.page.locator("a[href='#div_protocolos']").first
        
        # Garante que a aba receba o clique mesmo com animações do Bootstrap
        aba_local.scroll_into_view_if_needed()
        aba_local.click(force=True)
        self.page.wait_for_timeout(1000)

        # PASSO 2: Seleção direta no <select id="codLocal">
        logger.info(f"[PASSO 2] Verificando seleção no #codLocal para: {settings.SETOR_PROTOCOLO}...")
        select_local = self.page.locator("#codLocal")
        select_local.wait_for(state="attached", timeout=10000)
        
        # Verifica se o setor atual já é o configurado
        valor_atual = select_local.input_value()
        if valor_atual != settings.SETOR_PROTOCOLO:
            logger.info(f"Alterando setor de '{valor_atual}' para '{settings.SETOR_PROTOCOLO}'...")
            select_local.select_option(value=settings.SETOR_PROTOCOLO)
        else:
            logger.info("[OK] Setor já selecionado por padrão no formulário.")

        # PASSO 3: Clicar no botão Pesquisar
        logger.info("[PASSO 3] Clicando no botão 'Pesquisar'...")
        botao_pesquisar = self.page.locator("#botaoPesquisar")
        botao_pesquisar.wait_for(state="visible", timeout=10000)
        
        # O botão executa a função JS listarProtocoloResponsavel()
        botao_pesquisar.click()

        # PASSO 4: Aguardar o carregamento da lista
        logger.info("[PASSO 4] Aguardando retorno da pesquisa...")
        
        # Aguarda a requisição assíncrona (AJAX) atualizar o conteúdo da aba
        self.page.wait_for_load_state("domcontentloaded")
        self.page.wait_for_timeout(3000)

        # Seletor flexível: busca a tabela ou as linhas geradas dentro do container de protocolos
        seletor_tabela = "#div_protocolos table tbody tr, #div_protocolos .table tbody tr"
        self.page.wait_for_selector(seletor_tabela, timeout=20000)

        total_linhas = self.page.locator(seletor_tabela).count()
        logger.info(f"[SUCESSO] Tabela renderizada com {total_linhas} protocolos encontrados.")

    def analisar_protocolo_especifico(self, numero_protocolo: str):
        """
        Navega até o protocolo, clica no botão de download nativo e extrai o texto.
        """
        logger.info(f"--- Iniciando análise do Protocolo {numero_protocolo} ---")
        
        # 1. Teletransporte direto para o protocolo
        url_direta = f"https://www.eprotocolo.pr.gov.br/spiweb/consultarProtocoloDigital.do?action=pesquisar&origemChamada=abaProtocolo&numeroProtocolo={numero_protocolo.replace('.', '').replace('-', '')}"
        
        logger.info("[PASSO 1] Teletransportando para os detalhes do protocolo...")
        self.page.goto(url_direta, wait_until="domcontentloaded")
        self.page.wait_for_timeout(1000)
        
        # 2. Localiza o ícone de DOWNLOAD DIRETO que você encontrou!
        botao_download = self.page.locator("img[src*='icon_download.svg']").first
        
        if not botao_download.is_visible():
            logger.error("Ícone de download nativo não encontrado nesta tela.")
            # Salva uma foto para entendermos o que carregou se o botão não estiver lá
            self.page.screenshot(path=f"erro_download_{numero_protocolo}.png")
            return None

        logger.info("[PASSO 2] Interceptando o clique e baixando o arquivo direto...")
        caminho_arquivo = os.path.join(self.pasta_pdfs, f"protocolo_{numero_protocolo}.pdf")
        
        try:
            # O Playwright fica de 'tocaia' esperando o site disparar o download real
            with self.page.expect_download(timeout=30000) as download_info:
                botao_download.click()
                
            download = download_info.value
            
            # Salva o arquivo capturado
            download.save_as(caminho_arquivo)
            logger.info(f"[OK] Download concluído com sucesso e salvo em: {caminho_arquivo}")
            
        except Exception as e:
            logger.error(f"O clique não disparou um download padrão. Erro: {e}")
            return None
        
        # 3. Leitura do PDF
        return self.extrair_texto_pdf(caminho_arquivo)
        

    def extrair_texto_pdf(self, caminho_arquivo: str) -> str:
        # ... (MANTENHA O CÓDIGO DA MENSAGEM ANTERIOR AQUI)
        logger.info("[PASSO 3] Extraindo texto do documento PDF...")
        texto_completo = ""
        try:
            with pdfplumber.open(caminho_arquivo) as pdf:
                for pagina in pdf.pages:
                    texto = pagina.extract_text()
                    if texto:
                        texto_completo += texto + "\n"
            logger.info(f"[OK] Extração concluída. Total de caracteres: {len(texto_completo)}")
            return texto_completo
        except Exception as e:
            logger.error(f"Falha ao ler o PDF: {e}")
            return ""