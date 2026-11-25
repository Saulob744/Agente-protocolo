import logging
import os
from datetime import datetime
from src.utils.user_profile import obter_pasta_dados_app

PASTA_DEBUG = os.path.join(obter_pasta_dados_app(), "logs_debug")
os.makedirs(PASTA_DEBUG, exist_ok=True)
ARQUIVO_LOG_SESSAO = os.path.join(PASTA_DEBUG, "execucao_detalhada.log")


def get_logger(name: str) -> logging.Logger:
    """
    Configura logger duplo: exibe progresso claro no terminal e grava
    rastreamento completo de DEBUG em ./logs_debug/execucao_detalhada.log.
    """
    logger = logging.getLogger(name)
    if not logger.handlers:
        logger.setLevel(logging.DEBUG)

        formato = logging.Formatter(
            "%(asctime)s | %(levelname)-7s | %(name)s:%(funcName)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )

        # 1. Saída em tempo real no terminal
        console_handler = logging.StreamHandler()
        console_handler.setLevel(logging.DEBUG)
        console_handler.setFormatter(formato)
        logger.addHandler(console_handler)

        # 2. Gravação persistente em arquivo para auditoria/diagnóstico
        file_handler = logging.FileHandler(ARQUIVO_LOG_SESSAO, encoding="utf-8")
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(formato)
        logger.addHandler(file_handler)

    return logger


def salvar_evidencia_debug(page, nome_etapa: str, salvar_html: bool = False) -> None:
    """
    Salva screenshot (.png) e opcionalmente o HTML (.html) da página atual em ./logs_debug/
    para inspeção visual passo a passo ou diagnóstico imediato caso algo falhe.
    """
    log = get_logger("src.utils.debug")
    try:
        if page is None or page.is_closed():
            log.debug(f"[Evidência] Página indisponível/fechada na etapa '{nome_etapa}'.")
            return

        carimbo = datetime.now().strftime("%H%M%S")
        etapa_segura = "".join(c if c.isalnum() or c in ("_", "-") else "_" for c in nome_etapa)
        caminho_png = os.path.join(PASTA_DEBUG, f"{carimbo}_{etapa_segura}.png")
        page.screenshot(path=caminho_png)
        log.debug(f"[Evidência] Print salvo em: {caminho_png}")

        if salvar_html:
            caminho_html = os.path.join(PASTA_DEBUG, f"{carimbo}_{etapa_segura}.html")
            conteudo_html = page.content()
            with open(caminho_html, "w", encoding="utf-8") as f:
                f.write(conteudo_html)
            log.debug(f"[Evidência] Snapshot HTML salvo em: {caminho_html} ({len(conteudo_html)} chars)")
    except Exception as e:
        log.warning(f"[Evidência] Não foi possível capturar evidência em '{nome_etapa}': {e}")
