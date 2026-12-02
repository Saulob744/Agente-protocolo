# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = [
    ("../templates/despacho_modelo padrao.docx", "templates"),
    ("../templates/base_conhecimento_limpa.json", "templates"),
    ("../src/agent/system_prompt.md", "src/agent"),
]
binaries = []
hiddenimports = [
    "pydantic_settings",
    "dotenv",
    "docxtpl",
    "docx",
    "pdfplumber",
    "playwright",
]

for pkg in ("playwright", "docxtpl", "pdfplumber", "pydantic_settings"):
    tmp_ret = collect_all(pkg)
    datas += tmp_ret[0]
    binaries += tmp_ret[1]
    hiddenimports += tmp_ret[2]

a = Analysis(
    ["../app_ui.py"],
    pathex=[".."],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "langchain",
        "langchain_community",
        "torch",
        "torchvision",
        "torchaudio",
        "transformers",
        "tensorflow",
        "onnxruntime",
        "scipy",
        "pandas",
        "numpy",
        "cv2",
        "pyarrow",
        "openpyxl",
        "sqlalchemy",
        "matplotlib",
        "IPython",
        "jupyter",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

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
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="AgenteProtocolo",
)
