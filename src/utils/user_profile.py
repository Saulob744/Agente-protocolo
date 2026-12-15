import base64
import ctypes
import ctypes.wintypes
import json
import os
import shutil
import sys
from typing import Dict, List, Optional, Tuple


APP_NOME = "AgenteProtocolo"


def esta_empacotado() -> bool:
    return bool(getattr(sys, "frozen", False))


def obter_pasta_recurso(caminho_relativo: str) -> str:
    base = getattr(sys, "_MEIPASS", os.path.abspath("."))
    return os.path.join(base, caminho_relativo)


def obter_pasta_dados_app() -> str:
    appdata = os.getenv("APPDATA") or os.path.expanduser("~")
    pasta_appdata = os.path.join(appdata, APP_NOME)

    if esta_empacotado() or os.path.exists(os.path.join(pasta_appdata, "config.json")):
        os.makedirs(pasta_appdata, exist_ok=True)
        return pasta_appdata

    return "."


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_criptografar(texto: str) -> str:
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
    dados = base64.b64decode(texto_b64.encode("ascii"))
    if os.name != "nt":
        return dados.decode("utf-8")

    blob_in = _DATA_BLOB(len(dados), ctypes.create_string_buffer(dados, len(dados)))
    blob_out = _DATA_BLOB()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    ):
        raise OSError("Falha ao descriptografar credenciais.")

    try:
        decifrado = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        return decifrado.decode("utf-8")
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)


def _garantir_pasta_appdata() -> str:
    appdata = os.getenv("APPDATA") or os.path.expanduser("~")
    pasta = os.path.join(appdata, APP_NOME)
    os.makedirs(pasta, exist_ok=True)
    return pasta


def salvar_credenciais_seguras(usuario: str, senha: str) -> str:
    pasta = _garantir_pasta_appdata()
    caminho = os.path.join(pasta, "credenciais.dpapi")
    payload = json.dumps({"usuario": usuario.strip(), "senha": senha}, ensure_ascii=False)
    protegido = _dpapi_criptografar(payload)
    with open(caminho, "w", encoding="utf-8") as f:
        f.write(protegido)
    return caminho


def carregar_credenciais_seguras() -> Tuple[str, str]:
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
    setor: str = "",
    modelo_docx_origem: Optional[str] = None,
    ollama_model: str = "llama3.1-8b",
    ollama_num_thread: int = 4,
    headless: bool = True,
    atribuicao_setor: str = "",
    setores_usuario: Optional[List[str]] = None,
    pasta_modelos_resposta: str = "",
    pasta_relatorios: str = "",
) -> Dict[str, object]:
    pasta = _garantir_pasta_appdata()
    caminho_modelo_usuario = ""

    if modelo_docx_origem and os.path.exists(modelo_docx_origem):
        destino_docx = os.path.join(pasta, "despacho_modelo_usuario.docx")
        if os.path.abspath(modelo_docx_origem) != os.path.abspath(destino_docx):
            shutil.copy2(modelo_docx_origem, destino_docx)
        caminho_modelo_usuario = destino_docx

    lista_setores = [s.strip() for s in (setores_usuario or []) if s and s.strip()]
    if not lista_setores and setor.strip():
        lista_setores = [setor.strip()]

    setor_principal = lista_setores[0] if lista_setores else ""

    dados = {
        "SETOR_PROTOCOLO": setor_principal,
        "SETORES_USUARIO": lista_setores,
        "ATRIBUICAO_SETOR": atribuicao_setor.strip(),
        "PASTA_MODELOS_RESPOSTA": pasta_modelos_resposta.strip(),
        "PASTA_RELATORIOS": pasta_relatorios.strip(),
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
    usuario, senha = carregar_credenciais_seguras()
    cfg = carregar_config_usuario()
    tem_setor = bool(cfg.get("SETOR_PROTOCOLO") or cfg.get("SETORES_USUARIO"))
    return bool(usuario and senha and tem_setor)