import json
import os
import re
import shutil
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from docx import Document

from config.settings import settings
from src.browser.session import aplicar_baixa_prioridade_windows, get_browser_session
from src.scraper.monitor import ProtocoloMonitor
from src.utils.logger import get_logger
from src.utils.ollama_client import chamar_ollama_chat, extrair_json_seguro

logger = get_logger(__name__)

_STOPWORDS = {
    "de", "da", "do", "das", "dos", "para", "por", "com", "sem", "em", "no", "na",
    "nos", "nas", "ao", "aos", "a", "o", "as", "os", "e", "ou", "que", "um", "uma",
    "solicitacao", "solicitação", "solicita", "protocolo", "oficio", "ofício", "of",
    "gestao", "gestão", "processo", "referente", "sobre", "pelo", "pela", "pelos",
    "pelas", "este", "esta", "esse", "essa", "presente", "autos", "fls", "memorando",
}


def _caminho_base_templates() -> Path:
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            cand = Path(meipass) / "templates" / "base_conhecimento_limpa.json"
            if cand.exists():
                return cand
        base_dir = Path(sys.executable).resolve().parent
    else:
        base_dir = Path(__file__).resolve().parent.parent.parent
    return base_dir / "templates" / "base_conhecimento_limpa.json"


def _caminho_base_appdata() -> Path:
    os.makedirs(settings.PASTA_RELATORIOS, exist_ok=True)
    return Path(settings.PASTA_RELATORIOS) / "base_conhecimento_limpa.json"


def _caminho_regras_md() -> str:
    os.makedirs(settings.PASTA_RELATORIOS, exist_ok=True)
    return os.path.join(settings.PASTA_RELATORIOS, "regras_aprendidas.md")


def carregar_base_conhecimento() -> Dict[str, Any]:
    """
    Carrega a base limpa priorizando o arquivo mais atualizado entre
    templates/base_conhecimento_limpa.json e PASTA_RELATORIOS/base_conhecimento_limpa.json.
    """
    candidatos = [_caminho_base_templates(), _caminho_base_appdata()]
    existentes = [p for p in candidatos if p.exists()]

    # Ordena pelo mais recentemente modificado para não perder casos já validados
    existentes.sort(key=lambda p: p.stat().st_mtime, reverse=True)

    for arq in existentes:
        try:
            with open(arq, "r", encoding="utf-8") as f:
                dados = json.load(f)
            if isinstance(dados, dict) and "casos" in dados:
                dados.setdefault("protocolos_estudados", [])
                return dados
        except Exception as e:
            logger.warning(f"[Aprendizado] Falha ao ler {arq}: {e}")

    return {"atualizado_em": "", "casos": [], "protocolos_estudados": []}


def salvar_base_conhecimento(base: Dict[str, Any]) -> str:
    """
    Salva a base limpa no AppData (sempre gravável) e sincroniza com
    templates/base_conhecimento_limpa.json para consumo imediato do analyzer.py.
    """
    base["atualizado_em"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conteudo = json.dumps(base, ensure_ascii=False, indent=2)

    caminho_appdata = _caminho_base_appdata()
    with open(caminho_appdata, "w", encoding="utf-8") as f:
        f.write(conteudo)

    caminho_tpl = _caminho_base_templates()
    try:
        caminho_tpl.parent.mkdir(parents=True, exist_ok=True)
        with open(caminho_tpl, "w", encoding="utf-8") as f:
            f.write(conteudo)
        destino_principal = str(caminho_tpl)
    except Exception as e:
        logger.debug(f"[Aprendizado] Pasta templates somente leitura, mantendo apenas em AppData: {e}")
        destino_principal = str(caminho_appdata)

    ativos = sum(1 for c in base.get("casos", []) if c.get("tem_texto_real"))
    logger.debug(
        f"[Aprendizado] Base limpa salva em {destino_principal} "
        f"(total={len(base.get('casos', []))} | ativos={ativos})."
    )
    return destino_principal


def _remover_acentos(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto or "")
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def anonimizar_texto_lgpd(texto: str) -> str:
    """Mascara dados pessoais sensíveis (CPF, RG, e-mail, telefone) antes de persistir."""
    if not texto:
        return ""
    limpo = texto
    # CPF formatado ou 11 dígitos isolados
    limpo = re.sub(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b", "[CPF]", limpo)
    # RG padrão PR (ex: 12.345.678-9 ou 9.876.543-2)
    limpo = re.sub(r"\b\d{1,2}\.\d{3}\.\d{3}-[\dXx]\b", "[RG]", limpo)
    # E-mails
    limpo = re.sub(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "[EMAIL]", limpo)
    # Telefones com DDD
    limpo = re.sub(r"\(?\b\d{2}\)?\s*9?\d{4}-\d{4}\b", "[TELEFONE]", limpo)
    return limpo.strip()


def normalizar_assunto(palavra_chave: str = "", detalhamento: str = "") -> str:
    bruto = detalhamento.strip() or palavra_chave.strip() or "geral"
    texto = _remover_acentos(bruto.lower())
    texto = re.sub(r"\bof\.?\s*\d+(/\d+)?\b", " ", texto)
    texto = re.sub(r"\b\d+[./-]?\d*\b", " ", texto)
    texto = re.sub(r"\s+-\s*[a-z]{2,8}\s*$", "", texto)
    palavras = [p for p in re.findall(r"[a-z]+", texto) if p not in _STOPWORDS and len(p) > 2]
    if not palavras:
        palavras = re.findall(r"[a-z]+", _remover_acentos(palavra_chave.lower()))[:3]
    return " ".join(palavras[:4]) or "assunto_geral"


def _gerar_palavras_chave(tema: str, gatilho: str, chave_assunto: str) -> List[str]:
    """
    Gera lista de palavras-chave preservando acentuação natural para
    compatibilidade direta com buscar_exemplo_semelhante() do analyzer.py.
    """
    fonte = f"{tema} {chave_assunto} {gatilho}".lower()
    tokens = re.findall(r"[a-zà-ú]{4,}", fonte)
    resultado: List[str] = []
    vistos = set()

    for tok in tokens:
        if tok in _STOPWORDS or tok in vistos:
            continue
        vistos.add(tok)
        resultado.append(tok)
        sem_acento = _remover_acentos(tok)
        if sem_acento != tok and sem_acento not in vistos:
            vistos.add(sem_acento)
            resultado.append(sem_acento)
        if len(resultado) >= 10:
            break

    return resultado


def selecionar_amostras_diversificadas(
    todos_registros: List[Dict[str, str]],
    base_existente: Dict[str, Any],
    max_por_tema: int = 2,
) -> List[Dict[str, str]]:
    ja_estudados = set(base_existente.get("protocolos_estudados", [])) | {
        str(c.get("protocolo_limpo", "")).strip()
        for c in base_existente.get("casos", [])
        if c.get("protocolo_limpo")
    }
    for caso in base_existente.get("casos", []):
        if caso.get("protocolo_limpo"):
            ja_estudados.add(str(caso["protocolo_limpo"]))

    contagem_tema: Dict[str, int] = {}
    for caso in base_existente.get("casos", []):
        if not caso.get("tem_texto_real"):
            continue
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


def _limpar_ruido_eprotocolo(texto: str) -> str:
    if not texto:
        return ""
    padroes_ruido = [
        r"(?im)^.*Assinatura\s+Avan[çc]ada\s+realizada\s+por:.*$",
        r"(?im)^.*ASSINAT(?:URA|A)\s+AVAN[ÇC]ADA\s+REALIZADA\s+POR:.*$",
        r"(?im)^.*Inserido\s+ao\s+protocolo\s+[\d.-]+\s+por:.*$",
        r"(?im)^.*Documento\s+assinado\s+nos\s+termos\s+do\s+Art\.\s*38.*$",
        r"(?im)^.*autenticidade\s+deste\s+documento\s+pode\s+ser\s+validada.*$",
        r"(?im)^.*https?://www\.eprotocolo\.pr\.gov\.br/spiweb/validarDocumento.*$",
        r"(?im)^.*O\s+sistema\s+eProtocolo\s+certifica,?\s+que\s+o\s+usu[áa]rio.*$",
        r"(?im)^.*Demais\s+assinaturas\s+na\s+folha.*$",
    ]
    limpo = texto
    for padrao in padroes_ruido:
        limpo = re.sub(padrao, "", limpo)
    limpo = re.sub(r"\n{3,}", "\n\n", limpo)
    return limpo.strip()


def _validar_despacho_real(texto_despacho: str) -> bool:
    """
    Garante que o texto extraído é um despacho administrativo real do setor,
    e não uma meta-descrição da IA ou manifestação de órgão externo.
    """
    txt = (texto_despacho or "").strip()
    if len(txt) < 85:
        return False

    txt_lower = txt.lower()
    sinais_meta_descricao = [
        "3ª pessoa",
        "terceira pessoa",
        "voz impessoal",
        "estrutura formal",
        "quantos pontos",
        "expressões formais",
        "o despacho utiliza",
        "o servidor redigiu",
        "padrão encontrado",
        "decreto estadual nº 7304",
        "validardocumento",
        "não há conteúdo técnico real",
    ]
    if any(s in txt_lower for s in sinais_meta_descricao):
        return False

    # Evita capturar respostas escritas em nome de órgãos externos
    vozes_externas = [
        "a polícia civil do paraná manifesta-se",
        "a policia civil do parana manifesta-se",
        "a polícia militar do paraná manifesta-se",
        "o corpo de bombeiros militar manifesta-se",
    ]
    if any(v in txt_lower for v in vozes_externas):
        return False

    return True


def _resultado_aprendizado_valido(dados: Optional[Dict[str, Any]]) -> bool:
    if not isinstance(dados, dict) or not dados.get("tem_conteudo_util"):
        return False

    tema = str(dados.get("tema", "")).strip()
    gatilho = str(dados.get("gatilho_pedido", "")).strip()
    exemplo_real = str(dados.get("exemplo_despacho_real") or dados.get("padrao_resposta") or "").strip()

    if len(tema) < 3 or len(gatilho) < 10:
        return False

    return _validar_despacho_real(exemplo_real)


def extrair_conhecimento_do_pdf(
    texto_pdf: str,
    metadados: Dict[str, str],
    andamentos_completo: str = "",
) -> Optional[Dict[str, Any]]:
    inicio = time.perf_counter()
    numero = metadados.get("protocolo", metadados.get("protocolo_limpo", ""))
    caixa = metadados.get("caixa_setor", "")
    logger.debug(f"[Aprendizado IA] Extraindo despacho real do protocolo {numero} (caixa={caixa})...")

    texto_limpo = _limpar_ruido_eprotocolo(texto_pdf)
    if len(texto_limpo) < 80:
        logger.debug(f"[Aprendizado IA] Protocolo {numero} sem texto útil após limpeza de carimbos.")
        return None

    prompt_sistema = """Você é um extrator de precedentes administrativos do sistema e-Protocolo (PR) para o setor CTIC/SESP.
Sua tarefa é localizar no texto abaixo um DESPACHO FORMAL E SUBSTANTIVO elaborado pela unidade técnica/administrativa (CTIC/SGD/SIS/SGTIC/SCC) em resposta a uma demanda.

REGRAS ESTRITAS:
1. Ignore despachos vazios ou meros encaminhamentos secos ("Ciente", "À consideração", "Encaminhe-se conforme solicitado" sem fundamentação).
2. Ignore respostas assinadas por órgãos externos (ex.: PCPR, PMPR, CBMPR) falando em nome próprio; extraia apenas despachos do setor de TIC/Governança da SESP.
3. No campo "exemplo_despacho_real", TRANSCREVA O TEXTO REAL DO DESPACHO encontrado no documento (limpando apenas carimbos de assinatura, cabeçalho e substituindo nomes/CPFs de pessoas físicas por [SERVIDOR] ou [CPF]). NÃO descreva o estilo — copie a redação oficial real!

Responda OBRIGATORIAMENTE em JSON válido com exatamente estas 6 chaves:
- "tem_conteudo_util": booleano (true apenas se houver pedido claro + redação real de despacho substantivo do setor; false caso contrário)
- "tema": string curta com a categoria real do assunto (ex: "Saneamento de Acessos ao Banco de Dados", "Adesão ao Termo de Sigilo", "Alteração de Plano de Trabalho PDTIC")
- "gatilho_pedido": string resumindo em 1 a 2 frases impessoais o que foi solicitado no protocolo
- "condicao_decisao": string indicando a condição que motivou a decisão (ex: "documentação completa apresentada", "manifestação técnica favorável", "competência de outra subdivisão")
- "tipo_decisao": exatamente um de "ATENDIDO", "DEVOLVIDO_ORIGEM", "ENCAMINHADO_TERCEIRO", "CIENCIA_ARQUIVO"
- "exemplo_despacho_real": string contendo a transcrição limpa do despacho oficial real encontrado no texto (mínimo 2 frases formais)."""

    bloco_andamentos = (
        f"\n\nHistórico de andamentos (apoio secundário):\n{andamentos_completo[:1500]}"
        if andamentos_completo
        else ""
    )

    mensagens = [
        {"role": "system", "content": prompt_sistema},
        {
            "role": "user",
            "content": (
                f"Protocolo: {numero} | Caixa: {caixa} | Assunto na tabela: {metadados.get('detalhamento', '')}"
                f"{bloco_andamentos}\n\n"
                f"Texto do processo:\n{texto_limpo[:16000]}"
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
        valido = _resultado_aprendizado_valido(dados)
        logger.debug(
            f"[Aprendizado IA] Protocolo {numero} analisado em {time.perf_counter() - inicio:.2f}s | "
            f"valido={valido} | tema={dados.get('tema') if isinstance(dados, dict) else ''}"
        )
        return dados if valido else None
    except Exception as e:
        logger.warning(f"[Aprendizado IA] Falha ao extrair conhecimento de {numero}: {e}")
        return None


def gerar_markdown_regras(base: Dict[str, Any]) -> str:
    caminho_md = _caminho_regras_md()
    casos_ativos = [c for c in base.get("casos", []) if c.get("tem_texto_real")]

    linhas = [
        "# 🎓 Base de Conhecimento Limpa — e-Protocolo",
        f"**Última atualização:** {base.get('atualizado_em', 'Agora')} | **Precedentes reais ativos:** {len(casos_ativos)}\n",
        "> Este manual reflete exclusivamente os despachos reais anonimizados de `base_conhecimento_limpa.json`.\n",
        "---\n",
    ]

    if not casos_ativos:
        linhas.append("*Nenhum precedente real ativo registrado ainda.*\n")
    else:
        for i, c in enumerate(casos_ativos, start=1):
            texto_ex = c.get("exemplo_despacho_real") or c.get("padrao_resposta", "")
            linhas.extend([
                f"## {i}. {c.get('tema', 'Tema Geral')} (`{c.get('tipo_decisao', '')}`)",
                f"- **Origem:** Protocolo `{c.get('protocolo', '')}` | Caixa `{c.get('caixa_setor', '')}`",
                f"- **Palavras-chave:** `{', '.join(c.get('palavras_chave', []))}`",
                f"- **Gatilho / Pedido:** {c.get('gatilho_pedido', '')}",
                f"- **Despacho Real de Referência:**\n```text\n{texto_ex}\n```\n---\n",
            ])

    with open(caminho_md, "w", encoding="utf-8") as f:
        f.write("\n".join(linhas))
    logger.info(f"[Aprendizado] Manual revisável salvo em: {caminho_md}")
    return caminho_md


def buscar_exemplos_parecidos(
    texto_protocolo: str,
    assunto_tabela: str = "",
    top_k: int = 2,
    setor_usuario: str = "",
    andamentos_completo: str = "",
) -> List[Dict[str, Any]]:
    """Mantido por compatibilidade caso algum módulo auxiliar consulte diretamente."""
    base = carregar_base_conhecimento()
    casos = [c for c in base.get("casos", []) if c.get("tem_texto_real") and c.get("exemplo_despacho_real")]
    if not casos:
        return []

    texto_busca = f"{assunto_tabela} {texto_protocolo[:4000]}".lower()
    ranqueados = []
    for caso in casos:
        palavras = caso.get("palavras_chave", [])
        matches = sum(1 for p in palavras if p in texto_busca)
        if matches >= 2:
            score = matches * 2 + (1 if setor_usuario and caso.get("caixa_setor") in setor_usuario else 0)
            ranqueados.append((score, caso))

    ranqueados.sort(key=lambda x: x[0], reverse=True)
    return [item[1] for item in ranqueados[:top_k]]


def executar_aprendizado_setores(
    max_por_tema: int = 2,
    max_amostras_sessao: int = 15,
    ao_atualizar_progresso: Optional[Callable[[int, int, str], None]] = None,
) -> str:
    aplicar_baixa_prioridade_windows()
    inicio_total = time.perf_counter()
    logger.info("============================================================")
    logger.info("=== INICIANDO MODO APRENDIZADO LIMPO (e-PROTOCOLO) ===")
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
        if max_amostras_sessao > 0 and len(amostras) > max_amostras_sessao:
            logger.info(
                f"[Aprendizado] Limitando esta rodada a {max_amostras_sessao} amostras "
                f"(restantes {len(amostras) - max_amostras_sessao} ficarão para as próximas rodadas)."
            )
            amostras = amostras[:max_amostras_sessao]

        novos_aprendidos = 0
        for idx, reg in enumerate(amostras, start=1):
            num = reg["protocolo_limpo"]
            if ao_atualizar_progresso:
                ao_atualizar_progresso(idx - 1, len(amostras), f"Estudando {idx}/{len(amostras)}: {reg['protocolo']}...")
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
            if ao_atualizar_progresso:
                ao_atualizar_progresso(idx, len(amostras), f"Aprendido {idx}/{len(amostras)}: {reg['protocolo']}")
                continue

            conhecimento = extrair_conhecimento_do_pdf(
                texto_pdf,
                reg,
                andamentos_completo=monitor.ultimo_andamentos_extraido,
            )
            if conhecimento and conhecimento.get("tem_conteudo_util"):
                tema_limpo = anonimizar_texto_lgpd(str(conhecimento.get("tema", "Geral")))
                gatilho_limpo = anonimizar_texto_lgpd(str(conhecimento.get("gatilho_pedido", "")))
                condicao_limpa = anonimizar_texto_lgpd(str(conhecimento.get("condicao_decisao", "")))
                despacho_real = anonimizar_texto_lgpd(
                    str(conhecimento.get("exemplo_despacho_real") or conhecimento.get("padrao_resposta") or "")
                )
                palavras_chave = _gerar_palavras_chave(
                    tema_limpo, gatilho_limpo, reg.get("chave_assunto", "")
                )

                base["casos"].append({
                    "protocolo": reg.get("protocolo", num),
                    "protocolo_limpo": num,
                    "caixa_setor": reg.get("caixa_setor", ""),
                    "chave_assunto": reg.get("chave_assunto", ""),
                    "tema": tema_limpo,
                    "palavras_chave": palavras_chave,
                    "gatilho_pedido": gatilho_limpo,
                    "condicao_decisao": condicao_limpa,
                    "tipo_decisao": str(conhecimento.get("tipo_decisao", "ATENDIDO")).strip(),
                    "tem_texto_real": True,
                    "exemplo_despacho_real": despacho_real,
                })
                novos_aprendidos += 1
                logger.info(f"[Aprendizado +1] Precedente real adicionado: '{tema_limpo}' ({len(palavras_chave)} keywords).")

            salvar_base_conhecimento(base)
            if ao_atualizar_progresso:
                ao_atualizar_progresso(idx, len(amostras), f"Aprendido {idx}/{len(amostras)}: {reg['protocolo']}")

    caminho_md = gerar_markdown_regras(base)
    duracao = time.perf_counter() - inicio_total
    ativos_total = sum(1 for c in base.get("casos", []) if c.get("tem_texto_real"))
    logger.info(
        f"=== MODO APRENDIZADO LIMPO CONCLUÍDO em {duracao:.1f}s | "
        f"Novos precedentes: {novos_aprendidos} | Ativos na base limpa: {ativos_total} ==="
    )
    return caminho_md


def _ler_indice_relatorios(pasta_rel: str) -> tuple[str, Dict[str, Any]]:
    caminho_indice = os.path.join(pasta_rel, "indice_analisados.json")
    if not os.path.exists(caminho_indice):
        return caminho_indice, {}
    try:
        with open(caminho_indice, "r", encoding="utf-8") as f:
            dados = json.load(f)
        return caminho_indice, dados if isinstance(dados, dict) else {}
    except Exception:
        return caminho_indice, {}


def _extrair_texto_docx_aprovado(caminho_docx: str) -> str:
    doc = Document(caminho_docx)
    paragrafos = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    linhas_filtradas = []
    for p in paragrafos:
        low = p.lower()
        if low.startswith("protocolo:") or low.startswith("assunto:") or "datado e assinado" in low:
            continue
        linhas_filtradas.append(p)
    return "\n".join(linhas_filtradas).strip()


def listar_despachos_pendentes_aprovacao(pasta_relatorios: Optional[str] = None) -> List[Dict[str, str]]:
    """Lista despachos .docx na pasta de relatórios que ainda aguardam aval do usuário."""
    pasta_rel = pasta_relatorios or settings.PASTA_RELATORIOS
    if not pasta_rel or not os.path.isdir(pasta_rel):
        return []

    _, indice = _ler_indice_relatorios(pasta_rel)
    pendentes: List[Dict[str, str]] = []

    for nome in sorted(os.listdir(pasta_rel)):
        if not (nome.lower().startswith("despacho_") and nome.lower().endswith(".docx")):
            continue
        if nome.startswith("~$"):
            continue
        caminho = os.path.join(pasta_rel, nome)
        if not os.path.isfile(caminho):
            continue

        num_limpo = re.sub(r"\D", "", nome)
        reg = indice.get(num_limpo, {})
        if reg.get("status_aprovacao") in ("APROVADO", "DESCARTADO"):
            continue

        dados_est = reg.get("dados_estruturados") or {}
        assunto = str(dados_est.get("assunto") or "").strip()
        if not assunto:
            caminho_md = os.path.join(pasta_rel, f"resumo_{num_limpo}.md")
            if os.path.exists(caminho_md):
                try:
                    with open(caminho_md, "r", encoding="utf-8") as f:
                        m = re.search(r"-\s*\*\*Assunto Principal:\*\*\s*(.+)", f.read())
                        if m:
                            assunto = m.group(1).strip()
                except Exception:
                    pass

        prot_fmt = (
            f"{num_limpo[:2]}.{num_limpo[2:5]}.{num_limpo[5:8]}-{num_limpo[8:]}"
            if len(num_limpo) == 9
            else num_limpo
        )
        pendentes.append({
            "protocolo_limpo": num_limpo,
            "protocolo": prot_fmt,
            "assunto": assunto or f"Despacho {prot_fmt}",
            "arquivo_docx": caminho,
            "nome_arquivo": nome,
        })

    return pendentes


def aprovar_despacho_para_matriz(caminho_docx: str, pasta_relatorios: Optional[str] = None) -> Dict[str, Any]:
    """
    Aprova um despacho revisado pelo usuário: extrai o texto final do .docx,
    anonimiza dados pessoais, grava na matriz de conhecimento com prioridade máxima
    e move o arquivo para a subpasta 'aprovados/'.
    """
    pasta_rel = pasta_relatorios or settings.PASTA_RELATORIOS
    if not os.path.exists(caminho_docx):
        raise FileNotFoundError(f"Arquivo não encontrado: {caminho_docx}")

    texto_bruto = _extrair_texto_docx_aprovado(caminho_docx)
    if len(texto_bruto) < 30:
        raise ValueError("O documento está vazio ou curto demais para virar precedente.")

    texto_limpo = anonimizar_texto_lgpd(texto_bruto)
    nome_arq = os.path.basename(caminho_docx)
    num_limpo = re.sub(r"\D", "", nome_arq)

    caminho_indice, indice = _ler_indice_relatorios(pasta_rel)
    reg = indice.get(num_limpo, {})
    dados_est = reg.get("dados_estruturados") or {}
    assunto = str(dados_est.get("assunto") or f"Despacho {num_limpo}").strip()
    prot_fmt = (
        f"{num_limpo[:2]}.{num_limpo[2:5]}.{num_limpo[5:8]}-{num_limpo[8:]}"
        if len(num_limpo) == 9
        else num_limpo
    )

    pasta_aprovados = os.path.join(pasta_rel, "aprovados")
    os.makedirs(pasta_aprovados, exist_ok=True)
    destino_docx = os.path.join(pasta_aprovados, nome_arq)

    try:
        shutil.move(caminho_docx, destino_docx)
    except PermissionError as e:
        raise PermissionError(
            "O documento está aberto no Word. Feche o Word antes de aprovar para que ele possa ser movido."
        ) from e

    base = carregar_base_conhecimento()
    casos = [c for c in base.get("casos", []) if c.get("protocolo_limpo") != num_limpo]
    setor_usuario = (settings.SETORES_USUARIO[0] if settings.SETORES_USUARIO else settings.SETOR_PROTOCOLO) or ""
    palavras_chave = _gerar_palavras_chave(assunto, texto_limpo[:400], "")

    casos.append({
        "protocolo": prot_fmt,
        "protocolo_limpo": num_limpo,
        "caixa_setor": setor_usuario.split(" - ")[0].strip(),
        "chave_assunto": normalizar_assunto(detalhamento=assunto),
        "tema": anonimizar_texto_lgpd(assunto),
        "palavras_chave": palavras_chave,
        "gatilho_pedido": anonimizar_texto_lgpd(assunto),
        "condicao_decisao": "Validado pelo usuário após uso real",
        "tipo_decisao": "ATENDIDO",
        "tem_texto_real": True,
        "validado_usuario": True,
        "exemplo_despacho_real": texto_limpo[:2500],
    })
    base["casos"] = casos
    if num_limpo and num_limpo not in base["protocolos_estudados"]:
        base["protocolos_estudados"].append(num_limpo)

    salvar_base_conhecimento(base)
    gerar_markdown_regras(base)

    if num_limpo:
        reg["status_aprovacao"] = "APROVADO"
        reg["arquivo_docx"] = destino_docx
        reg["arquivo"] = destino_docx
        indice[num_limpo] = reg
        with open(caminho_indice, "w", encoding="utf-8") as f:
            json.dump(indice, f, ensure_ascii=False, indent=2)

    logger.info(f"[Matriz Conhecimento] Despacho {prot_fmt} aprovado, movido para '{destino_docx}' e salvo com validado_usuario=True.")
    return {"protocolo": prot_fmt, "assunto": assunto, "destino": destino_docx}


def descartar_despacho_aprovacao(caminho_docx: str, pasta_relatorios: Optional[str] = None) -> None:
    """Remove um rascunho da fila de aprovação sem adicioná-lo à matriz de conhecimento."""
    pasta_rel = pasta_relatorios or settings.PASTA_RELATORIOS
    num_limpo = re.sub(r"\D", "", os.path.basename(caminho_docx))
    if not num_limpo:
        return
    caminho_indice, indice = _ler_indice_relatorios(pasta_rel)
    reg = indice.get(num_limpo, {})
    reg["status_aprovacao"] = "DESCARTADO"
    indice[num_limpo] = reg
    with open(caminho_indice, "w", encoding="utf-8") as f:
        json.dump(indice, f, ensure_ascii=False, indent=2)