import os
import re
import unicodedata
from typing import Dict, List
import pdfplumber
from docx import Document
from src.utils.logger import get_logger

logger = get_logger(__name__)

EXTENSOES_SUPORTADAS = {".pdf", ".docx", ".txt", ".md"}

PADROES_RUIDO = [
    r"Assinatura Avançada realizada por:.*",
    r"Documento assinado nos termos do Art\..*",
    r"A autenticidade deste documento pode ser validada.*",
    r"https?://[^\s]*validarDocumento[^\s]*",
    r"Inserido ao protocolo\s+[\d\.\-]+\s+por:.*",
    r"Documento:\s*\S+\.pdf\.?",
]


def _limpar_ruido(texto: str) -> str:
    limpo = texto
    for padrao in PADROES_RUIDO:
        limpo = re.sub(padrao, "", limpo, flags=re.IGNORECASE)
    limpo = re.sub(r"\n{3,}", "\n\n", limpo)
    return limpo.strip()


def _normalizar_tokens(texto: str) -> set[str]:
    sem_acento = unicodedata.normalize("NFKD", texto.lower()).encode("ascii", "ignore").decode("ascii")
    return {p for p in re.findall(r"[a-z0-9]{4,}", sem_acento)}


def _ler_arquivo_modelo(caminho: str) -> str:
    ext = os.path.splitext(caminho)[1].lower()
    try:
        if ext in {".txt", ".md"}:
            with open(caminho, "r", encoding="utf-8", errors="ignore") as f:
                return _limpar_ruido(f.read())

        if ext == ".docx":
            doc = Document(caminho)
            partes = [p.text.strip() for p in doc.paragraphs if p.text.strip()]
            return _limpar_ruido("\n".join(partes))

        if ext == ".pdf":
            partes = []
            with pdfplumber.open(caminho) as pdf:
                for pagina in pdf.pages[:6]:
                    txt = pagina.extract_text() or ""
                    if txt.strip():
                        partes.append(txt.strip())
            return _limpar_ruido("\n".join(partes))
    except Exception as e:
        logger.warning(f"[Modelos Usuário] Falha ao ler '{caminho}': {e}")
    return ""


def buscar_modelos_usuario(
    pasta_modelos: str,
    texto_protocolo: str,
    assunto_tabela: str = "",
    top_k: int = 4,
) -> List[Dict[str, str]]:
    if not pasta_modelos or not os.path.isdir(pasta_modelos):
        return []

    modelos = []
    for nome in sorted(os.listdir(pasta_modelos)):
        caminho = os.path.join(pasta_modelos, nome)
        if not os.path.isfile(caminho):
            continue
        if os.path.splitext(nome)[1].lower() not in EXTENSOES_SUPORTADAS:
            continue

        conteudo = _ler_arquivo_modelo(caminho)
        if not conteudo:
            continue

        modelos.append(
            {
                "nome": os.path.splitext(nome)[0],
                "arquivo": nome,
                "conteudo": conteudo[:2500],
            }
        )

    if len(modelos) <= top_k:
        return modelos

    tokens_alvo = _normalizar_tokens(f"{assunto_tabela} {texto_protocolo[:4000]}")

    def pontuar(item: Dict[str, str]) -> int:
        tokens_modelo = _normalizar_tokens(f"{item['nome']} {item['conteudo']}")
        return len(tokens_alvo & tokens_modelo)

    modelos.sort(key=pontuar, reverse=True)
    return modelos[:top_k]