# -*- mode: python ; coding: utf-8 -*-
import os
from PyInstaller.utils.hooks import collect_all

block_cipher = None

# Coleta recursos do playwright e docx caso necessário
datas = [
    ("../templates/base_conhecimento_limpa.json", "templates"),
    ("../templates/despacho_modelo.docx", "templates"),
    ("../assets/agente_protocolo.ico", "assets"),
    ("../src/agent/system_prompt.md", "src/agent"),
    ("../Modelfile_8b", "."),
]

hiddenimports = [
    "win32timezone",
    "win32crypt",
    "pywintypes",
    "pydantic",
    "pydantic_settings",
    "docx",
    "pypdf",
    "fitz",
    "playwright",
    "playwright.sync_api",
]

a = Analysis(
    ["../app_ui.py"],
    pathex=[".."],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "agente_gran",
        "agente_gran_completo",
        "analisar_html",
        "analisar_questao",
        "extrair_html",
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AgenteProtocolo",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    icon="../assets/agente_protocolo.ico",
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="AgenteProtocolo",
)