import os
from contextlib import contextmanager
from playwright.sync_api import sync_playwright, BrowserContext
from typing import Generator
from src.utils.logger import get_logger
from config.settings import settings

logger = get_logger(__name__)

@contextmanager
def get_browser_session() -> Generator[BrowserContext, None, None]:
    """
    Context manager to launch a persistent Playwright browser context.
    Ensures the browser_profile directory exists and configures anti-detection arguments.
    """
    os.makedirs(settings.BROWSER_DATA_DIR, exist_ok=True)
    
    args = [
        "--disable-blink-features=AutomationControlled",
        "--disable-infobars",
        "--start-maximized"
    ]
    
    playwright = sync_playwright().start()
    try:
        logger.info(f"Launching persistent browser context at {settings.BROWSER_DATA_DIR}")
        # 1. Primeiro criamos o navegador sem os tempos limites
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=settings.BROWSER_DATA_DIR,
            headless=settings.HEADLESS,
            args=args,
            no_viewport=True
        )
        
        # 2. Depois aplicamos as regras de tempo ao contexto criado
        context.set_default_navigation_timeout(settings.BROWSER_TIMEOUT_MS)
        context.set_default_timeout(settings.BROWSER_TIMEOUT_MS)
        
        yield context
    except Exception as e:
        logger.error(f"Failed to launch browser context: {e}")
        if "lock" in str(e).lower() or "in use" in str(e).lower():
             logger.error("The browser profile directory is currently locked. Please ensure no other instances of the browser are running.")
        raise e
    finally:
        try:
            if 'context' in locals():
                context.close()
        except Exception as e:
            logger.warning(f"Error closing context: {e}")
        playwright.stop()
        logger.info("Browser context closed.")
