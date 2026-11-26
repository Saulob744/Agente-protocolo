import json
import os
import re
import time
import unicodedata
from datetime import datetime
from typing import Any, Dict, List, Optional
from config.settings import settings
from src.browser.session import aplicar_baixa_prioridade_windows, get_browser_session
from src.scraper.monitor import ProtocoloMonitor
from src.utils.logger import get_logger
from src.utils.ollama_client import chamar_ollama_chat, extrair_json_seguro
from src.utils.user_profile import obter_pasta_recurso

logger = get_logger(__name__)

_STOPWORDS = {
    "de", "da", "do", "das", "dos", "para", "por", "com", "sem", "em", "no", "na",
    "nos", "nas", "ao", "aos", "a", "o", "as", "os", "e", "ou", "que", "um", "uma",
    "solicitacao", "solicita", "protocolo", "oficio", "of", "gestao", "processo",
}


def _caminho_base_escrita() -> str:
    os.makedirs(settings.PASTA_RELATORIOS, exist_ok=True)
    return os.path.join(settings.PASTA_RELATORIOS, "base_conhecimento.json")


def _caminho_regras_md() -> str:
    os.makedirs(settings.PASTA_RELATORIOS, exist_ok=True)
    return os.path.join(settings.PASTA_RELATORIOS, "regras_aprendidas.md")


def carregar_base_conhecimento() -> Dict[str, Any]:
    """
    Carrega a base aprendida do usuário (%APPDATA%/relatorios/base_conhecimento.json).
    Caso ainda não exista, tenta carregar a base pré-treinada empacotada em templates/.
    """
    caminho_usuario = _caminho_base_escrita()
    candidatos = [
        caminho_usuario,
        obter_pasta_recurso(os.path.join("templates", "base_conhecimento.json")),
    ]
    for arq in candidatos:
        if arq and os.path.exists(arq):
            try:
                with open(arq, "r", encoding="utf-8") as f:
                    dados = json.load(f)
                if isinstance(dados, dict) and "casos" in dados:
                    return dados
            except Exception as e:
                logger.warning(f"[Aprendizado] Falha ao ler {arq}: {e}")

    return {"atualizado_em": "", "casos": [], "protocolos_estudados": []}


def salvar_base_conhecimento(base: Dict[str, Any]) -> str:
    base["atualizado_em"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    caminho = _caminho_base_escrita()
    with open(caminho, "w", encoding="utf-8") as f:
        json.dump(base, f, ensure_ascii=False, indent=2)
    logger.debug(f"[Aprendizado] Base salva em {caminho} ({len(base.get('casos', []))} casos).")
    return caminho


def _remover_acentos(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def normalizar_assunto(palavra_chave: str = "", detalhamento: str = "") -> str:
    """
    Agrupa assuntos parecidos removendo números de ofício, datas e siglas finais variáveis
    (ex: 'Usuários da VPN - DPC' e 'Usuários da VPN - BM' viram 'usuarios da vpn').
    """
    bruto = detalhamento.strip() or palavra_chave.strip() or "geral"
    texto = _remover_acentos(bruto.lower())
    # Remove números de ofício/processo/datas
    texto = re.sub(r"\bof\.?\s*\d+(/\d+)?\b", " ", texto)
    texto = re.sub(r"\b\d+[./-]?\d*\b", " ", texto)
    # Remove sufixo após hífen quando for sigla curta de órgão (ex: - dpc, - bm, - deppen)
    texto = re.sub(r"\s+-\s*[a-z]{2,8}\s*$", "", texto)
    palavras = [p for p in re.findall(r"[a-z]+", texto) if p not in _STOPWORDS and len(p) > 2]
    if not palavras:
        palavras = re.findall(r"[a-z]+", _remover_acentos(palavra_chave.lower()))[:3]
    return " ".join(palavras[:4]) or "assunto_geral"


def selecionar_amostras_diversificadas(
    todos_registros: List[Dict[str, str]],
    base_existente: Dict[str, Any],
    max_por_tema: int = 2,
) -> List[Dict[str, str]]:
    """
    Seleciona apenas amostras variadas por assunto, ignorando protocolos já estudados
    ou assuntos repetidos que já atingiram o limite de exemplos.
    """
    ja_estudados = set(base_existente.get("protocolos_estudados", []))
    contagem_tema: Dict[str, int] = {}

    for caso in base_existente.get("casos", []):
        chave = caso.get("chave_assunto") or normalizar_assunto(caso.get("tema", ""))
        contagem_tema[chave] = contagem_tema.get(chave, 0) + 1

    selecionados = []
    ignorados_repetidos = 0
    ignorados_estudados = 0

    for reg in todos_registros:
        num = reg.get("protocolo_limpo", "")
        if not num or num in ja_estudados:
            ignorados_estudados += 1
            continue

        chave = normalizar_assunto(reg.get("palavra_chave", ""), reg.get("detalhamento", ""))
        qtd_atual = contagem_tema.get(chave, 0)
        if qtd_atual >= max_por_tema:
            ignorados_repetidos += 1
            continue

        reg["chave_assunto"] = chave
        selecionados.append(reg)
        contagem_tema[chave] = qtd_atual + 1

    logger.info(
        f"[Amostragem Inteligente] Total lido nas caixas: {len(todos_registros)} | "
        f"Selecionados p/ aprender: {len(selecionados)} | "
        f"Ignorados (assunto parecido já coberto): {ignorados_repetidos} | "
        f"Já estudados antes: {ignorados_estudados}"
    )
    return selecionados


def extrair_conhecimento_do_pdf(texto_pdf: str, metadados: Dict[str, str]) -> Optional[Dict[str, Any]]:
    """
    Analisa os despachos reais de um protocolo para aprender a lógica:
    [Gatilho/Pedido] -> [Condição] -> [Decisão/Resposta Real].
    """
    inicio = time.perf_counter()
    numero = metadados.get("protocolo", metadados.get("protocolo_limpo", ""))
    caixa = metadados.get("caixa_setor", "")
    logger.debug(f"[Aprendizado IA] Extraindo padrão de resposta do protocolo {numero} (caixa={caixa})...")

    prompt_sistema = """Você é um analista observando protocolos reais do sistema e-Protocolo (PR) para aprender COMO os servidores respondem a cada tipo de demanda.
Leia o histórico de despachos no texto abaixo e identifique se existe alguma resposta substantiva real dada por algum setor técnico (não apenas 'Ciente' ou 'Encaminhe-se' vazio).

Responda OBRIGATORIAMENTE em JSON válido com estas chaves:
{
  "tem_conteudo_util": true ou false,
  "tema": "Nome curto da categoria (ex: Exclusão de VPN, Backup de pasta, Acesso a sistema, Contrato)",
  "gatilho_pedido": "O que foi solicitado no despacho anterior (1 a 2 frases)",
  "condicao_decisao": "Condição observada para a decisão (ex: lista completa informada | faltou matrícula/termo | demanda de outro setor)",
  "tipo_decisao": "ATENDIDO ou DEVOLVIDO_ORIGEM ou ENCAMINHADO_TERCEIRO ou CIENCIA_ARQUIVO",
  "padrao_resposta": "Texto/estrutura real de como o servidor respondeu e encaminhou (preservando o tom formal e o fluxo lógico)"
}

Regras:
- Se o protocolo ainda não tiver nenhuma resposta técnica real (ou só tiver 'Ciente'/'Ao arquivo' vazio), marque "tem_conteudo_util": false.
- Seja fiel ao que realmente aconteceu no documento."""

    mensagens = [
        {"role": "system", "content": prompt_sistema},
        {
            "role": "user",
            "content": (
                f"Protocolo: {numero} | Caixa: {caixa} | Assunto na tabela: {metadados.get('detalhamento', '')}\n\n"
                f"Texto do processo:\n{texto_pdf[:18000]}"
            ),
        },
    ]

    try:
        bruto = chamar_ollama_chat(
            base_url=settings.OLLAMA_BASE_URL,
            modelo=settings.OLLAMA_MODEL,
            messages=mensagens,
            num_ctx=settings.OLLAMA_NUM_CTX,
            num_thread=settings.OLLAMA_NUM_THREAD,
            exigir_json=True,
            timeout=600,
        )
        dados = extrair_json_seguro(bruto)
        logger.debug(
            f"[Aprendizado IA] Protocolo {numero} analisado em {time.perf_counter() - inicio:.2f}s | "
            f"util={dados.get('tem_conteudo_util')} | tema={dados.get('tema')}"
        )
        return dados
    except Exception as e:
        logger.warning(f"[Aprendizado IA] Falha ao extrair conhecimento de {numero}: {e}")
        return None


def gerar_markdown_regras(base: Dict[str, Any]) -> str:
    """Gera um arquivo Markdown legível para o usuário revisar tudo que a IA aprendeu."""
    caminho_md = _caminho_regras_md()
    casos = base.get("casos", [])

    linhas = [
        "# 🎓 Base de Conhecimento Aprendida — e-Protocolo",
        f"**Última atualização:** {base.get('atualizado_em', 'Agora')} | **Total de precedentes úteis:** {len(casos)}\n",
        "> Este arquivo é usado automaticamente na redação de novos despachos. Você pode consultar ou revisar os padrões aprendidos abaixo.\n",
        "---\n",
    ]

    if not casos:
        linhas.append("*Nenhum padrão útil registrado ainda. Execute o Modo Aprendizado nas caixas do setor.*\n")
    else:
        for i, c in enumerate(casos, start=1):
            linhas.extend([
                f"## {i}. {c.get('tema', 'Tema Geral')} (`{c.get('tipo_decisao', '')}`)",
                f"- **Origem:** Protocolo `{c.get('protocolo', '')}` | Caixa `{c.get('caixa_setor', '')}`",
                f"- **Gatilho / Pedido:** {c.get('gatilho_pedido', '')}",
                f"- **Condição para decidir:** {c.get('condicao_decisao', '')}",
                f"- **Padrão de Resposta Aprendido:**\n```text\n{c.get('padrao_resposta', '')}\n```\n---\n",
            ])

    with open(caminho_md, "w", encoding="utf-8") as f:
        f.write("\n".join(linhas))
    logger.info(f"[Aprendizado] Manual revisável salvo em: {caminho_md}")
    return caminho_md


def buscar_exemplos_parecidos(
    texto_protocolo: str,
    assunto_tabela: str = "",
    top_k: int = 2,
) -> List[Dict[str, Any]]:
    """
    Busca em Python puro (em milissegundos, sem libs pesadas) os Top-K precedentes
    mais parecidos na base aprendida para orientar a redação de um novo despacho.
    """
    base = carregar_base_conhecimento()
    casos = base.get("casos", [])
    if not casos:
        return []

    consulta_norm = _remover_acentos(f"{assunto_tabela} {texto_protocolo[:2500]}".lower())
    tokens_consulta = {
        t for t in re.findall(r"[a-z]+", consulta_norm) if len(t) > 2 and t not in _STOPWORDS
    }
    if not tokens_consulta:
        return casos[:top_k]

    ranqueados = []
    for caso in casos:
        texto_caso = _remover_acentos(
            f"{caso.get('tema', '')} {caso.get('chave_assunto', '')} "
            f"{caso.get('gatilho_pedido', '')} {caso.get('condicao_decisao', '')}".lower()
        )
        tokens_caso = {
            t for t in re.findall(r"[a-z]+", texto_caso) if len(t) > 2 and t not in _STOPWORDS
        }
        intersecao = tokens_consulta.intersection(tokens_caso)
        if not intersecao:
            continue
        # Peso maior quando bate palavras do tema/assunto
        tokens_tema = set(re.findall(r"[a-z]+", _remover_acentos(caso.get("tema", "").lower())))
        bonus_tema = len(tokens_consulta.intersection(tokens_tema)) * 2
        score = len(intersecao) + bonus_tema
        ranqueados.append((score, caso))

    ranqueados.sort(key=lambda x: x[0], reverse=True)
    escolhidos = [item[1] for item in ranqueados[:top_k]]
    logger.debug(
        f"[RAG Busca] {len(escolhidos)} precedente(s) selecionado(s) de {len(casos)} casos aprendidos."
    )
    return escolhidos


def executar_aprendizado_setores(max_por_tema: int = 2) -> str:
    """
    Orquestrador completo do Modo Aprendizado:
    1) Faz login seguro via .env / DPAPI;
    2) Percorre TODAS as caixas disponíveis em #codLocal sem trava de responsável;
    3) Seleciona apenas amostras variadas (ignorando assuntos repetidos);
    4) Baixa cada amostra, extrai o par [Pedido -> Decisão -> Resposta] e apaga o PDF temp;
    5) Atualiza base_conhecimento.json e regras_aprendidas.md.
    """
    aplicar_baixa_prioridade_windows()
    inicio_total = time.perf_counter()
    logger.info("============================================================")
    logger.info("=== INICIANDO MODO APRENDIZADO MULTI-CAIXA (e-PROTOCOLO) ===")
    logger.info("============================================================")

    base = carregar_base_conhecimento()

    with get_browser_session() as context:
        page = context.pages[0] if context.pages else context.new_page()
        monitor = ProtocoloMonitor(page)

        estado_inicial = monitor.observar_estado_pagina()
        if "Deslogado" in estado_inicial:
            monitor.garantir_login()

        caixas = monitor.listar_caixas_disponiveis()
        todos_registros: List[Dict[str, str]] = []
        for cx in caixas:
            cod = cx.get("value", "")
            if not cod:
                continue
            regs = monitor.listar_todos_protocolos_caixa(cod)
            todos_registros.extend(regs)

        amostras = selecionar_amostras_diversificadas(
            todos_registros=todos_registros,
            base_existente=base,
            max_por_tema=max_por_tema,
        )

        novos_aprendidos = 0
        for idx, reg in enumerate(amostras, start=1):
            num = reg["protocolo_limpo"]
            logger.info(
                f"[Aprendizado {idx}/{len(amostras)}] Estudando {reg['protocolo']} "
                f"(assunto='{reg.get('chave_assunto')}', caixa='{reg.get('caixa_setor')}')"
            )
            texto_pdf = monitor.analisar_protocolo_especifico(
                num,
                paginas_inicio=2,
                paginas_fim=6,
                apagar_pdf_apos=True,
            )

            if num not in base["protocolos_estudados"]:
                base["protocolos_estudados"].append(num)

            if not texto_pdf:
                salvar_base_conhecimento(base)
                continue

            conhecimento = extrair_conhecimento_do_pdf(texto_pdf, reg)
            if conhecimento and conhecimento.get("tem_conteudo_util"):
                base["casos"].append({
                    "protocolo": reg.get("protocolo", num),
                    "protocolo_limpo": num,
                    "caixa_setor": reg.get("caixa_setor", ""),
                    "chave_assunto": reg.get("chave_assunto", ""),
                    "tema": conhecimento.get("tema", "Geral"),
                    "gatilho_pedido": conhecimento.get("gatilho_pedido", ""),
                    "condicao_decisao": conhecimento.get("condicao_decisao", ""),
                    "tipo_decisao": conhecimento.get("tipo_decisao", ""),
                    "padrao_resposta": conhecimento.get("padrao_resposta", ""),
                })
                novos_aprendidos += 1

            salvar_base_conhecimento(base)

    caminho_md = gerar_markdown_regras(base)
    duracao = time.perf_counter() - inicio_total
    logger.info(
        f"=== MODO APRENDIZADO CONCLUÍDO em {duracao:.1f}s | "
        f"Novos precedentes: {novos_aprendidos} | Total na base: {len(base['casos'])} ==="
    )
    return caminho_md
