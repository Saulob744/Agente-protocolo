import inspect
import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, List, Any
from config.settings import settings
from src.utils.logger import get_logger
from src.utils.ollama_client import chamar_ollama_chat, extrair_json_seguro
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
    Envia o histórico para o Ollama local usando o cliente compatível com qualquer versão,
    garantindo extração segura do JSON de decisão.
    """
    try:
        conteudo_bruto = chamar_ollama_chat(
            base_url=settings.OLLAMA_BASE_URL,
            modelo=settings.OLLAMA_MODEL,
            messages=historico,
            num_ctx=settings.OLLAMA_NUM_CTX,
            num_thread=settings.OLLAMA_NUM_THREAD,
            exigir_json=True,
            timeout=300,
        )
        logger.debug(f"[Debug Ollama <-] JSON recebido: {conteudo_bruto}")
        return extrair_json_seguro(conteudo_bruto)
    except json.JSONDecodeError as e:
        logger.exception(f"[ERRO DEBUG] Resposta da IA não era JSON válido: {e}")
        return {"pensamento": "Falha de formatação JSON", "acao": "observar_pagina_atual", "argumentos": {}}


# =========================================================================
# NÚCLEO 3: O MAESTRO (LOOP AUTÔNOMO + GESTÃO DE MEMÓRIA CURTA)
# =========================================================================
def compactar_mapas_antigos(historico: List[Dict[str, str]], manter_ultimas: int = 6):
    """
    Evita que o histórico estoure o num_ctx (4096/6144 tokens) em filas grandes:
    1) Substitui mapas HTML antigos por aviso curto;
    2) Mantém sempre [system, missao_inicial] + apenas as últimas N mensagens,
       pois o [Placar da Sessão] mais recente já informa todo o estado atual.
    """
    compactados = 0
    for msg in historico:
        if msg.get("role") == "user" and msg.get("content", "").startswith("[RESULTADO observar_pagina_atual]"):
            msg["content"] = "[RESULTADO observar_pagina_atual]: (Mapa antigo descartado — vale a observação mais recente)"
            compactados += 1

    if len(historico) > (2 + manter_ultimas):
        historico[:] = historico[:2] + historico[-manter_ultimas:]
        compactados += 1

    if compactados:
        logger.debug(f"[Memória Curta] Histórico compactado ({len(historico)} msgs mantidas).")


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
        compactar_mapas_antigos(historico)

    logger.warning(f"[Limite Atingido] O agente alcançou o teto de segurança de {max_passos} passos.")
    return "Ciclo encerrado após atingir o limite máximo de passos configurados."
