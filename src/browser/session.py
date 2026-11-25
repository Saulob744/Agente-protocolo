import ctypes
import os
from contextlib import contextmanager
from typing import Generator
from playwright.sync_api import sync_playwright, BrowserContext
from config.settings import settings
from src.utils.logger import get_logger

logger = get_logger(__name__)


def aplicar_baixa_prioridade_windows() -> None:
    """
    Reduz a prioridade do processo Python no Windows para BELOW_NORMAL_PRIORITY_CLASS
    (0x00004000), garantindo que o computador continue responsivo para o usuário.
    """
    if os.name != "nt":
        return
    try:
        BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        ctypes.windll.kernel32.SetPriorityClass(handle, BELOW_NORMAL_PRIORITY_CLASS)
        logger.debug("[Recursos] Prioridade do processo ajustada para BELOW_NORMAL no Windows.")
    except Exception as e:
        logger.debug(f"[Recursos] Não foi possível ajustar prioridade do processo: {e}")


@contextmanager
def get_browser_session() -> Generator[BrowserContext, None, None]:
    """
    Gerenciador de sessão persistente do navegador.
    Usa o Microsoft Edge nativo do Windows (channel='msedge') quando configurado,
    com fallback automático para o Chromium padrão do Playwright.
    """
    os.makedirs(settings.BROWSER_DATA_DIR, exist_ok=True)

    args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-infobars",
    ]
    if not settings.HEADLESS:
        args.append("--start-maximized")

    playwright = sync_playwright().start()
    try:
        viewport_config = {"width": 1920, "height": 1080} if settings.HEADLESS else None
        opcoes_lancamento = {
            "user_data_dir": settings.BROWSER_DATA_DIR,
            "headless": settings.HEADLESS,
            "accept_downloads": True,
            "args": args,
            "no_viewport": not settings.HEADLESS,
            "viewport": viewport_config,
        }

        canal = (settings.BROWSER_CHANNEL or "").strip()
        logger.info(
            f"Launching persistent browser context at {settings.BROWSER_DATA_DIR} "
            f"(headless={settings.HEADLESS}, channel={canal or 'chromium'})"
        )

        if canal:
            try:
                context = playwright.chromium.launch_persistent_context(**opcoes_lancamento, channel=canal)
            except Exception as e:
                logger.warning(
                    f"Não foi possível abrir canal '{canal}' ({e}). Usando Chromium padrão do Playwright..."
                )
                context = playwright.chromium.launch_persistent_context(**opcoes_lancamento)
        else:
            context = playwright.chromium.launch_persistent_context(**opcoes_lancamento)

        context.set_default_navigation_timeout(settings.BROWSER_TIMEOUT_MS)
        context.set_default_timeout(settings.BROWSER_TIMEOUT_MS)

        yield context
    except Exception as e:
        logger.error(f"Failed to launch browser context: {e}")
        if "lock" in str(e).lower() or "in use" in str(e).lower():
            logger.error(
                "The browser profile directory is currently locked. Please ensure no other instances of the browser are running."
            )
        raise e
    finally:
        try:
            if "context" in locals():
                context.close()
        except Exception as e:
            logger.warning(f"Error closing context: {e}")
        playwright.stop()
        logger.info("Browser context closed.")
