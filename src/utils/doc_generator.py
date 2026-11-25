# src/utils/doc_generator.py

import os
from typing import Optional
from docxtpl import DocxTemplate
from config.settings import settings
from src.utils.logger import get_logger
from src.utils.user_profile import obter_pasta_recurso

logger = get_logger(__name__)

CAMINHO_MODELO_PADRAO = settings.CAMINHO_MODELO_PADRAO
PASTA_SAIDA = settings.PASTA_RELATORIOS


def resolver_modelo_despacho(caminho_modelo: Optional[str] = None) -> str:
    """
    Resolve qual arquivo .docx usar como base na ordem de prioridade:
    1) Modelo personalizado informado pelo usuário (parâmetro ou perfil %APPDATA%);
    2) Modelo padrão distribuído com o programa ('templates/despacho_modelo padrao.docx');
    3) Fallback legado ('templates/despacho_modelo.docx').
    """
    candidatos = [
        caminho_modelo,
        settings.CAMINHO_MODELO_USUARIO,
        CAMINHO_MODELO_PADRAO,
        obter_pasta_recurso(os.path.join("templates", "despacho_modelo.docx")),
    ]
    for candidato in candidatos:
        if candidato and os.path.exists(candidato):
            return candidato

    raise FileNotFoundError(
        f"Nenhum modelo de despacho (.docx) encontrado. Esperado em: {os.path.abspath(CAMINHO_MODELO_PADRAO)}"
    )


def gerar_despacho_docx(
    numero_protocolo: str,
    assunto: str,
    resumo_breve: str,
    corpo_resposta: str,
    caminho_modelo: Optional[str] = None,
    pasta_saida: str = PASTA_SAIDA,
) -> str:
    """
    Preenche as tags do modelo oficial (.docx) preservando cabeçalho,
    rodapé e o bloco final de assinaturas intactos.
    """
    modelo_efetivo = resolver_modelo_despacho(caminho_modelo)
    os.makedirs(pasta_saida, exist_ok=True)

    # Limpa pontos/traços para o nome do arquivo ficar padronizado
    num_limpo = "".join(ch for ch in numero_protocolo if ch.isdigit())
    caminho_saida = os.path.join(pasta_saida, f"despacho_{num_limpo}.docx")

    doc = DocxTemplate(modelo_efetivo)
    contexto = {
        "protocolo": numero_protocolo,
        "assunto": assunto.strip(),
        "resumo_breve": resumo_breve.strip(),
        "corpo_resposta": corpo_resposta.strip(),
    }

    doc.render(contexto)
    doc.save(caminho_saida)
    logger.info(f"[DOCX] Despacho oficial gerado em: {caminho_saida} (base: {os.path.basename(modelo_efetivo)})")
    return caminho_saida
