import os
from typing import List
from pydantic_settings import BaseSettings, SettingsConfigDict
from src.utils.user_profile import (
    carregar_config_usuario,
    carregar_credenciais_seguras,
    obter_pasta_dados_app,
    obter_pasta_recurso,
)

_PASTA_DADOS = obter_pasta_dados_app()


class Settings(BaseSettings):
    URL_PROTOCOLO: str = "https://www.eprotocolo.pr.gov.br/spiweb"
    HEADLESS: bool = True
    BROWSER_CHANNEL: str = "msedge"
    BROWSER_DATA_DIR: str = os.path.join(_PASTA_DADOS, "browser_profile")
    BROWSER_TIMEOUT_MS: int = 30000
    USUARIO_PROTOCOLO: str = ""
    SENHA_PROTOCOLO: str = ""
    SETOR_PROTOCOLO: str = "SESP/CTIC/SGD"
    SETORES_USUARIO: List[str] = []
    ATRIBUICAO_SETOR: str = ""
    PASTA_MODELOS_RESPOSTA: str = ""

    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3.1-8b"
    OLLAMA_MODEL_RAPIDO: str = "llama3.2:latest"
    OLLAMA_NUM_CTX: int = 8192
    OLLAMA_NUM_THREAD: int = 4

    PASTA_RELATORIOS: str = os.path.join(_PASTA_DADOS, "relatorios")
    PASTA_TEMP_PDFS: str = os.path.join(_PASTA_DADOS, "temp_pdfs")
    PASTA_LOGS: str = os.path.join(_PASTA_DADOS, "logs_debug")
    CAMINHO_MODELO_PADRAO: str = obter_pasta_recurso(os.path.join("templates", "despacho_modelo padrao.docx"))
    CAMINHO_MODELO_USUARIO: str = ""
    DEBUG_MODE: bool = True

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


def carregar_settings() -> Settings:
    instancia = Settings()

    cfg_usuario = carregar_config_usuario()
    campos_opcionais_limpaveis = {"PASTA_MODELOS_RESPOSTA", "CAMINHO_MODELO_USUARIO", "ATRIBUICAO_SETOR"}

    for chave, valor in cfg_usuario.items():
        if not hasattr(instancia, chave):
            continue
        if chave in campos_opcionais_limpaveis and valor is not None:
            setattr(instancia, chave, valor)
        elif valor not in (None, "", []):
            setattr(instancia, chave, valor)

    if instancia.SETORES_USUARIO:
        instancia.SETOR_PROTOCOLO = instancia.SETORES_USUARIO[0]
    elif instancia.SETOR_PROTOCOLO:
        instancia.SETORES_USUARIO = [instancia.SETOR_PROTOCOLO]

    usuario_dpapi, senha_dpapi = carregar_credenciais_seguras()
    if usuario_dpapi and senha_dpapi:
        instancia.USUARIO_PROTOCOLO = usuario_dpapi
        instancia.SENHA_PROTOCOLO = senha_dpapi

    return instancia


settings = carregar_settings()