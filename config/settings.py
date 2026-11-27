import os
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
    ATRIBUICAO_SETOR: str = ""

    # Configurações do Ollama e Controle de Recursos ("Freio de CPU")
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3.1-8b"
    OLLAMA_MODEL_RAPIDO: str = "llama3.2:latest"
    OLLAMA_NUM_CTX: int = 6144
    OLLAMA_NUM_THREAD: int = 4

    # Caminhos padrão de saída, temporários, logs e modelo oficial
    PASTA_RELATORIOS: str = os.path.join(_PASTA_DADOS, "relatorios")
    PASTA_TEMP_PDFS: str = os.path.join(_PASTA_DADOS, "temp_pdfs")
    PASTA_LOGS: str = os.path.join(_PASTA_DADOS, "logs_debug")
    CAMINHO_MODELO_PADRAO: str = obter_pasta_recurso(os.path.join("templates", "despacho_modelo padrao.docx"))
    CAMINHO_MODELO_USUARIO: str = ""
    DEBUG_MODE: bool = True

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


def carregar_settings() -> Settings:
    """Carrega Settings (.env / ambiente) e sobrepõe com o perfil salvo em %APPDATA%, se existir."""
    instancia = Settings()

    cfg_usuario = carregar_config_usuario()
    for chave, valor in cfg_usuario.items():
        if hasattr(instancia, chave) and valor not in (None, ""):
            setattr(instancia, chave, valor)

    usuario_dpapi, senha_dpapi = carregar_credenciais_seguras()
    if usuario_dpapi and senha_dpapi:
        instancia.USUARIO_PROTOCOLO = usuario_dpapi
        instancia.SENHA_PROTOCOLO = senha_dpapi

    return instancia


settings = carregar_settings()
