import inspect
import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, List, Any
from config.settings import settings
from src.utils.logger import get_logger
from src.utils.user_profile import obter_pasta_recurso

logger = get_logger(__name__)


def load_system_prompt() -> str:
    """Carrega as instruções gerais de identidade do agente (system_prompt.md)."""
    prompt_path = obter_pasta_recurso(os.path.join("src", "agent", "system_prompt.md"))
    if not os.path.exists(prompt_path):
        prompt_path = os.path.join(os.path.dirname(__file__), "system_prompt.md")
    logger.debug(f"[Debug] Carregando system prompt de: {prompt_path}")
    with open(prompt_path, "r", encoding="utf-8") as f:
        return f.read()


# =========================================================================
# NÚCLEO 1: TRADUTOR DE FUNÇÕES PYTHON -> CARDÁPIO JSON PARA A IA
# =========================================================================
def converter_funcao_em_tool(funcao: Callable) -> Dict[str, Any]:
    """
    Lê automaticamente o nome, os parâmetros e a docstring (dica em texto)
    de uma função Python e monta a ficha descritiva para o cérebro da IA.
    A IA NÃO vê o código interno da função — apenas o que sai daqui!
    """
    assinatura = inspect.signature(funcao)
    descricao = " ".join((inspect.getdoc(funcao) or "Sem descrição.").split())

    parametros = {}
    obrigatorios = []

    for nome_param, param in assinatura.parameters.items():
        parametros[nome_param] = "texto (string)"
        if param.default is inspect.Parameter.empty:
            obrigatorios.append(nome_param)

    logger.debug(f"[Debug Tool Registrada] {funcao.__name__}(obrigatorios={obrigatorios})")
    return {
        "nome": funcao.__name__,
        "quando_usar": descricao,
        "argumentos_esperados": parametros,
        "obrigatorios": obrigatorios,
    }


def montar_prompt_com_cardapio(cardapio_tools: List[Dict[str, Any]]) -> str:
    """
    Une as diretrizes do system_prompt.md com o cardápio JSON de ferramentas
    e define o contrato estrito de resposta JSON (compatível com qualquer modelo GGUF/Ollama).
    """
    base = load_system_prompt()
    cardapio_txt = json.dumps(cardapio_tools, ensure_ascii=False, indent=2)

    contrato_json = f"""

## FERRAMENTAS DISPONÍVEIS (SEU CARDÁPIO DE BOTÕES):
{cardapio_txt}

## FORMATO OBRIGATÓRIO DE RESPOSTA (JSON PURO):
A cada passo, responda APENAS um único objeto JSON neste formato exato:
{{
  "pensamento": "Explique em 1 frase curta onde estamos e por que escolheu este próximo passo",
  "acao": "nome_exato_da_ferramenta_ou_FINALIZAR",
  "argumentos": {{}},
  "resposta_final": "Preencha APENAS quando acao for FINALIZAR"
}}
"""
    return base + contrato_json


# =========================================================================
# NÚCLEO 2: PONTE DE COMUNICAÇÃO PYTHON <-> OLLAMA (PORTA 11434)
# =========================================================================
def consultar_ollama(historico: List[Dict[str, str]]) -> Dict[str, Any]:
    """
    Envia o histórico para o Ollama usando gramática JSON garantida ("format": "json"),
    evitando falhas do parser 'peg-native' em modelos GGUF customizados.
    """
    inicio = time.perf_counter()
    url_chat = f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/chat"
    opcoes_ollama = {
        "temperature": 0.1,
        "num_ctx": settings.OLLAMA_NUM_CTX,
    }
    if settings.OLLAMA_NUM_THREAD > 0:
        opcoes_ollama["num_thread"] = settings.OLLAMA_NUM_THREAD

    payload = {
        "model": settings.OLLAMA_MODEL,
        "messages": historico,
        "format": "json",
        "stream": False,
        "options": opcoes_ollama,
    }

    dados_json = json.dumps(payload).encode("utf-8")
    logger.debug(
        f"[Debug Ollama ->] POST {url_chat} | msgs_no_historico={len(historico)} | bytes={len(dados_json)}"
    )

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    requisicao = urllib.request.Request(
        url_chat,
        data=dados_json,
        headers={"Content-Type": "application/json"},
    )

    try:
        with opener.open(requisicao, timeout=300) as resposta:
            dados = json.loads(resposta.read().decode("utf-8"))
            conteudo_bruto = dados.get("message", {}).get("content", "{}").strip()
            duracao = time.perf_counter() - inicio
            logger.debug(f"[Debug Ollama <-] JSON recebido em {duracao:.2f}s: {conteudo_bruto}")
            return json.loads(conteudo_bruto)
    except urllib.error.HTTPError as e:
        detalhe_ollama = ""
        try:
            detalhe_ollama = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        logger.exception(
            f"[ERRO DEBUG] Ollama retornou HTTP {e.code} em {url_chat} | Detalhe interno: {detalhe_ollama}"
        )
        raise
    except json.JSONDecodeError as e:
        logger.exception(f"[ERRO DEBUG] Resposta da IA não era JSON válido: {e}")
        return {"pensamento": "Falha de formatação JSON", "acao": "observar_pagina_atual", "argumentos": {}}
    except Exception as e:
        logger.exception(f"[ERRO DEBUG] Falha na chamada consultar_ollama ({url_chat}): {e}")
        raise


# =========================================================================
# NÚCLEO 3: O MAESTRO (LOOP AUTÔNOMO + GESTÃO DE MEMÓRIA CURTA)
# =========================================================================
def compactar_mapas_antigos(historico: List[Dict[str, str]]):
    """
    Evita que o histórico fique gigante: quando um novo mapa de tela chega,
    substitui mapas antigos por um aviso curto de 1 linha.
    """
    compactados = 0
    for msg in historico:
        if msg.get("role") == "user" and msg.get("content", "").startswith("[RESULTADO observar_pagina_atual]"):
            msg["content"] = "[RESULTADO observar_pagina_atual]: (Mapa antigo descartado — vale a observação mais recente)"
            compactados += 1
    if compactados:
        logger.debug(f"[Memória Curta] {compactados} mapa(s) antigo(s) compactado(s) no histórico.")


def executar_loop_agente(objetivo_missao: str, lista_funcoes: List[Callable], max_passos: int = 35) -> str:
    """
    Ciclo principal do Agente:
    1. Monta o histórico zerado desta execução com o cardápio de ferramentas;
    2. Pergunta para a IA qual ferramenta usar (recebendo pensamento + ação em JSON);
    3. Executa a ferramenta escolhida e devolve a observação para o histórico;
    4. Repete até a IA responder "acao": "FINALIZAR".
    """
    logger.info(f"=== Iniciando Loop Autônomo do Agente (max_passos={max_passos}) ===")
    mapa_execucao = {fn.__name__: fn for fn in lista_funcoes}
    cardapio_tools = [converter_funcao_em_tool(fn) for fn in lista_funcoes]

    historico: List[Dict[str, str]] = [
        {"role": "system", "content": montar_prompt_com_cardapio(cardapio_tools)},
        {"role": "user", "content": objetivo_missao},
    ]

    for passo in range(1, max_passos + 1):
        logger.info(f"[Passo {passo}/{max_passos}] Aguardando decisão do cérebro ({settings.OLLAMA_MODEL})...")
        decisao = consultar_ollama(historico)

        pensamento = decisao.get("pensamento", "")
        nome_fn = str(decisao.get("acao") or "").strip()
        argumentos = decisao.get("argumentos") or {}
        if not isinstance(argumentos, dict):
            argumentos = {}

        logger.info(f"  [Pensamento IA] {pensamento}")
        historico.append({"role": "assistant", "content": json.dumps(decisao, ensure_ascii=False)})

        # Condição de parada natural quando o Agente conclui tudo
        if not nome_fn or nome_fn.upper() in ("FINALIZAR", "CONCLUIR", "FIM", "NONE"):
            resposta_final = decisao.get("resposta_final") or pensamento or "Triagem concluída."
            logger.info("[Missão Concluída] O Agente sinalizou FINALIZAR.")
            return str(resposta_final)

        logger.info(f"  -> [Ação IA] Executando Tool: {nome_fn}({argumentos})")

        funcao_python = mapa_execucao.get(nome_fn)
        if not funcao_python:
            resultado_str = (
                f"Erro: Ferramenta '{nome_fn}' não existe. Escolha apenas entre: {list(mapa_execucao.keys())} ou 'FINALIZAR'."
            )
            logger.warning(f"  <- {resultado_str}")
        else:
            if nome_fn == "observar_pagina_atual":
                compactar_mapas_antigos(historico)
            try:
                resultado_str = str(funcao_python(**argumentos))
            except Exception as e:
                logger.exception(f"[ERRO DEBUG] Exceção ao executar tool '{nome_fn}': {e}")
                resultado_str = f"Erro técnico ao executar '{nome_fn}': {e}"

        previa = resultado_str.replace("\n", " | ")[:180]
        logger.info(f"  <- [Retorno Tool] {previa}...")

        historico.append(
            {
                "role": "user",
                "content": f"[RESULTADO {nome_fn}]:\n{resultado_str}",
            }
        )

    logger.warning(f"[Limite Atingido] O agente alcançou o teto de segurança de {max_passos} passos.")
    return "Ciclo encerrado após atingir o limite máximo de passos configurados."
