from config.settings import settings
from src.browser.session import get_browser_session
from src.scraper.monitor import ProtocoloMonitor
from src.ai.analyzer import ProtocoloAIAnalyzer  # <--- NOVO IMPORT
from src.utils.logger import get_logger
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

logger = get_logger(__name__)

def run_agent():
    logger.info("=== Iniciando Agente de Protocolo ===")
    
    with get_browser_session() as context:
        page = context.pages[0] if context.pages else context.new_page()
        
        try:
            logger.info(f"[PASSO 1] Navegando para a URL base: {settings.URL_PROTOCOLO}")
            page.goto(settings.URL_PROTOCOLO, wait_until="domcontentloaded")
            
            if "identidadedigital.pr.gov.br/centralautenticacao" in page.url:
                logger.info("[INFO] Sessão expirada ou não iniciada. Iniciando fluxo de login...")
                
                logger.info("[PASSO 2] Clicando em 'Central de Segurança'...")
                botao_central = page.locator("#btnCentral")
                if botao_central.is_visible():
                    botao_central.click()
                else:
                    botao_central = page.get_by_role("button", name="Central de Segurança")
                    if not botao_central.is_visible():
                        botao_central = page.locator("a, div[onclick]").filter(has_text="Central de Segurança").first
                    botao_central.click()
                    
                logger.info("[PASSO 3] Verificando os campos de login...")
                campo_cpf = page.locator("input[type='text'], input[id*='cpf']").first
                campo_senha = page.locator("input[type='password']").first
                
                campo_cpf.wait_for(state="visible", timeout=10000)
                texto_no_campo = campo_cpf.input_value()
                
                if not texto_no_campo:
                    logger.info("[INFO] Campos vazios! Pegando credenciais do cofre seguro (.env)...")
                    campo_cpf.fill(settings.USUARIO_PROTOCOLO)
                    campo_senha.press_sequentially(settings.SENHA_PROTOCOLO, delay=50)
                else:
                    logger.info("[INFO] Os campos já estavam auto-preenchidos. Prosseguindo...")
                
                logger.info("[PASSO 4] Clicando em 'Entrar' e aguardando redirecionamento...")
                botao_entrar = page.locator("#btn-central-acessar")
                botao_entrar.click()
                page.wait_for_url("https://www.eprotocolo.pr.gov.br/spiweb**", timeout=20000)
            else:
                logger.info("[INFO] Sessão ativa detectada! Pulando fluxo de login...")

            logger.info(f"[SUCESSO TOTAL] Painel autenticado carregado. URL atual: {page.url}")
            page.wait_for_timeout(2000)
            
            # --- FASE 2: EXTRAÇÃO ---
            logger.info("Iniciando a operação do Monitor de Protocolos...")
            monitor = ProtocoloMonitor(page)
            monitor.preparar_caixa_de_trabalho()
            
            numero_alvo = "267633118"
            texto_do_pdf = monitor.analisar_protocolo_especifico(numero_alvo)
            
            # --- FASE 3: INTELIGÊNCIA ARTIFICIAL (OLLAMA) ---
            if texto_do_pdf:
                logger.info("Encaminhando o documento extraído para o Ollama...")
                ia = ProtocoloAIAnalyzer()
                relatorio = ia.gerar_resumo(numero_protocolo=numero_alvo, texto_documento=texto_do_pdf)
                
                if relatorio:
                    print("\n" + "="*60)
                    print(relatorio)
                    print("="*60 + "\n")
                
            page.wait_for_timeout(3000)

        except PlaywrightTimeoutError:
            logger.error("[FALHA] O robô não conseguiu encontrar o elemento ou a página demorou muito.")
            page.screenshot(path="erro_login.png")
            
        except Exception as e:
            logger.critical(f"[ERRO CRÍTICO] Ocorreu uma falha inesperada: {str(e)}")
            
        finally:
            logger.info("=== Encerrando o Agente ===")

if __name__ == "__main__":
    run_agent()