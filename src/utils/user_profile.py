import base64
import ctypes
import ctypes.wintypes
import json
import os
import shutil
import sys
from typing import Dict, Optional, Tuple


APP_NOME = "AgenteProtocolo"


def esta_empacotado() -> bool:
    """Retorna True quando executado a partir de um executável PyInstaller (.exe)."""
    return bool(getattr(sys, "frozen", False))


def obter_pasta_recurso(caminho_relativo: str) -> str:
    """
    Resolve caminhos de recursos somente-leitura (ex: templates/, system_prompt.md)
    tanto em desenvolvimento quanto dentro de um executável PyInstaller (sys._MEIPASS).
    """
    base = getattr(sys, "_MEIPASS", os.path.abspath("."))
    return os.path.join(base, caminho_relativo)


def obter_pasta_dados_app() -> str:
    """
    Define onde o programa grava dados editáveis (relatórios, perfil do navegador,
    configurações e logs) sem precisar de permissão de Administrador em Arquivos de Programas:
    - Empacotado (.exe) ou se já existir perfil em %APPDATA%: usa %APPDATA%\\AgenteProtocolo.
    - Desenvolvimento local sem perfil em %APPDATA%: usa a pasta atual do projeto ('.').
    """
    appdata = os.getenv("APPDATA") or os.path.expanduser("~")
    pasta_appdata = os.path.join(appdata, APP_NOME)

    if esta_empacotado() or os.path.exists(os.path.join(pasta_appdata, "config.json")):
        os.makedirs(pasta_appdata, exist_ok=True)
        return pasta_appdata

    return "."


# =========================================================================
# CRIPTOGRAFIA NATIVA DO WINDOWS (DPAPI - CryptProtectData / CryptUnprotectData)
# =========================================================================
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_criptografar(texto: str) -> str:
    """Criptografa texto vinculado exclusivamente ao usuário logado no Windows."""
    dados = texto.encode("utf-8")
    if os.name != "nt":
        return base64.b64encode(dados).decode("ascii")

    blob_in = _DATA_BLOB(len(dados), ctypes.create_string_buffer(dados, len(dados)))
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise OSError("Falha ao criptografar credenciais com Windows DPAPI.")

    try:
        cifrado = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return base64.b64encode(cifrado).decode("ascii")
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _dpapi_descriptografar(texto_b64: str) -> str:
    """Descriptografa texto protegido pelo Windows DPAPI na conta do usuário atual."""
    dados = base64.b64decode(texto_b64.encode("ascii"))
    if os.name != "nt":
        return dados.decode("utf-8")

    blob_in = _DATA_BLOB(len(dados), ctypes.create_string_buffer(dados, len(dados)))
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise OSError("Falha ao descriptografar credenciais (usuário diferente ou arquivo corrompido).")

    try:
        decifrado = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return decifrado.decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


# =========================================================================
# LEITURA E GRAVAÇÃO DO PERFIL DO COLEGA (%APPDATA%\AgenteProtocolo)
# =========================================================================
def _garantir_pasta_appdata() -> str:
    appdata = os.getenv("APPDATA") or os.path.expanduser("~")
    pasta = os.path.join(appdata, APP_NOME)
    os.makedirs(pasta, exist_ok=True)
    return pasta


def salvar_credenciais_seguras(usuario: str, senha: str) -> str:
    """Salva CPF e senha criptografados em %APPDATA%\\AgenteProtocolo\\credenciais.dpapi."""
    pasta = _garantir_pasta_appdata()
    caminho = os.path.join(pasta, "credenciais.dpapi")
    payload = json.dumps({"usuario": usuario.strip(), "senha": senha}, ensure_ascii=False)
    protegido = _dpapi_criptografar(payload)
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(protegido)
    return caminho


def carregar_credenciais_seguras() -> Tuple[str, str]:
    """Carrega CPF e senha descriptografados do perfil do usuário, se existirem."""
    appdata = os.getenv("APPDATA") or os.path.expanduser("~")
    caminho = os.path.join(appdata, APP_NOME, "credenciais.dpapi")
    if not os.path.exists(caminho):
        return "", ""
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            conteudo = f.read().strip()
        dados = json.loads(_dpapi_descriptografar(conteudo))
        return dados.get("usuario", ""), dados.get("senha", "")
    except Exception:
        return "", ""


def salvar_config_usuario(
    setor: str,
    modelo_docx_origem: Optional[str] = None,
    ollama_model: str = "llama3.1-8b",
    ollama_num_thread: int = 4,
    headless: bool = True,
    atribuicao_setor: str = "",
) -> Dict[str, object]:
    """
    Grava as preferências do colega em %APPDATA%\\AgenteProtocolo\\config.json.
    Se um .docx personalizado for informado, copia para a pasta de perfil do usuário.
    """
    pasta = _garantir_pasta_appdata()
    caminho_modelo_usuario = ""

    if modelo_docx_origem and os.path.exists(modelo_docx_origem):
        destino_docx = os.path.join(pasta, "despacho_modelo_usuario.docx")
        if os.path.abspath(modelo_docx_origem) != os.path.abspath(destino_docx):
            shutil.copy2(modelo_docx_origem, destino_docx)
        caminho_modelo_usuario = destino_docx

    dados = {
        "SETOR_PROTOCOLO": setor.strip(),
        "ATRIBUICAO_SETOR": atribuicao_setor.strip(),
        "OLLAMA_MODEL": ollama_model.strip(),
        "OLLAMA_NUM_THREAD": int(ollama_num_thread),
        "HEADLESS": bool(headless),
        "CAMINHO_MODELO_USUARIO": caminho_modelo_usuario,
    }
    caminho_cfg = os.path.join(pasta, "config.json")
    with open(caminho_cfg, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
    return dados


def carregar_config_usuario() -> Dict[str, object]:
    """Lê %APPDATA%\\AgenteProtocolo\\config.json se existir."""
    appdata = os.getenv("APPDATA") or os.path.expanduser("~")
    caminho_cfg = os.path.join(appdata, APP_NOME, "config.json")
    if not os.path.exists(caminho_cfg):
        return {}
    try:
        with open(caminho_cfg, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def perfil_usuario_configurado() -> bool:
    """Retorna True se o colega já completou a configuração inicial."""
    usuario, senha = carregar_credenciais_seguras()
    cfg = carregar_config_usuario()
    return bool(usuario and senha and cfg.get("SETOR_PROTOCOLO"))
