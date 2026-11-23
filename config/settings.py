import os
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    URL_PROTOCOLO: str = "https://example.com/protocolo"
    HEADLESS: bool = False
    BROWSER_DATA_DIR: str = "./browser_profile"
    BROWSER_TIMEOUT_MS: int = 30000
    USUARIO_PROTOCOLO: str = ""
    SENHA_PROTOCOLO: str = ""
    SETOR_PROTOCOLO: str = "SESP/CTIC/SGD"
    # Configurações do Ollama
    OLLAMA_BASE_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "llama3.1-8b"
    OLLAMA_NUM_CTX: int = 8192

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

settings = Settings()
