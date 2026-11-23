import inspect
import json
import os
import urllib.request
from typing import Callable, Dict, List, Any
from config.settings import settings
from src.utils.logger import get_logger

logger = get_logger(__name__)


def load_system_prompt() -> str:
    """Carrega as instruções gerais de identidade do agente (system_prompt.md)."""
    prompt_path = os.path.join(os.path.dirname(__file__), "system_prompt.md")
    with open(prompt_path, "r", encoding="utf-8") as f:
        return f.read()


# =========================================================================
# NÚCLEO 1: TRADUTOR DE FUNÇÕES PYTHON -> CARDÁPIO JSON PARA A IA
# =========================================================================
def converter_funcao_em_tool(funcao: Callable) -> Dict[str, Any]:
    """
    Lê automaticamente o nome, os parâmetros e a docstring (dica em texto)
    de uma função Python e monta o JSON que o Ollama entende como ferramenta.
    A IA NÃO vê o código interno da função — apenas o que sai daqui!
    """
    assinatura = inspect.signature(funcao)
    descricao = inspect.getdoc(funcao) or "Sem descrição."

    propriedades = {}
    obrigatorios = []

    for nome_param, param in assinatura.parameters.items():
        propriedades[nome_param] = {
            "type": "string",
            "description": f"Parâmetro '{nome_param}'"
        }
        if param.default is inspect.Parameter.empty:
            obrigatorios.append(nome_param)

    return {
        "type": "function",
        "function": {
            "name": funcao.__name__,
            "description": descricao,
            "parameters": {
                "type": "object",
                "properties": propriedades,
                "required": obrigatorios,
            },
        },
    }


# =========================================================================
# NÚCLEO 2: PONTE DE COMUNICAÇÃO PYTHON <-> OLLAMA (PORTA 11434)
# =========================================================================
def consultar_ollama(historico: List[Dict[str, Any]], cardapio_tools: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Envia o histórico de curto prazo + cardápio de ferramentas para o Ollama local
    e devolve a decisão da IA (seja chamar uma tool ou encerrar com texto final).
    """
    url_chat = f"{settings.OLLAMA_BASE_URL.rstrip('/')}/api/chat"
    payload = {
        "model": settings.OLLAMA_MODEL,
        "messages": historico,
        "tools": cardapio_tools,
        "stream": False,
        "options": {
            "temperature": 0.1,
            "num_ctx": settings.OLLAMA_NUM_CTX,
        },
    }

    dados_json = json.dumps(payload).encode("utf-8")

    # ProxyHandler vazio garante que localhost:11434 nunca caia no proxy da rede SESP
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    requisicao = urllib.request.Request(
        url_chat,
        data=dados_json,
        headers={"Content-Type": "application/json"},
    )

    with opener.open(requisicao, timeout=300) as resposta:
        dados = json.loads(resposta.read().decode("utf-8"))
        return dados.get("message", {})


# =========================================================================
# NÚCLEO 3: O MAESTRO (LOOP AUTÔNOMO + GESTÃO DE MEMÓRIA CURTA)
# =========================================================================
def compactar_mapas_antigos(historico: List[Dict[str, Any]], nome_tool_tela: str = "observar_pagina_atual"):
    """
    Evita que o histórico fique gigante: quando um novo mapa de tela chega,
    substitui mapas de telas passadas por um aviso curto de 1 linha.
    """
    for msg in historico:
        if msg.get("role") == "tool" and msg.get("name") == nome_tool_tela:
            msg["content"] = "[Mapa HTML antigo descartado — vale apenas a tela mais recente]"


def executar_loop_agente(objetivo_missao: str, lista_funcoes: List[Callable], max_passos: int = 20) -> str:
    """
    Ciclo principal do Agente:
    1. Monta o histórico zerado desta execução;
    2. Pergunta para a IA qual ferramenta usar;
    3. Executa a ferramenta escolhida e devolve a observação para o histórico;
    4. Repete até a IA concluir o objetivo (sem chamar mais tools).
    """
    # Mapeia nome_da_funcao -> função real do Python, e gera o cardápio JSON para a IA
    mapa_execucao = {fn.__name__: fn for fn in lista_funcoes}
    cardapio_tools = [converter_funcao_em_tool(fn) for fn in lista_funcoes]

    # Memória de Curto Prazo: nasce limpa a cada execução
    historico: List[Dict[str, Any]] = [
        {"role": "system", "content": load_system_prompt()},
        {"role": "user", "content": objetivo_missao},
    ]

    for passo in range(1, max_passos + 1):
        logger.info(f"[Passo {passo}/{max_passos}] Consultando cérebro ({settings.OLLAMA_MODEL})...")
        mensagem_ia = consultar_ollama(historico, cardapio_tools)
        historico.append(mensagem_ia)

        chamadas_tools = mensagem_ia.get("tool_calls") or []

        # Se a IA não pediu mais nenhuma ferramenta, ela concluiu a missão!
        if not chamadas_tools:
            resposta_final = mensagem_ia.get("content", "").strip()
            logger.info("[Missão Concluída] A IA encerrou o ciclo autônomo.")
            return resposta_final

        # Executa cada ferramenta solicitada pela IA nesta volta
        for chamada in chamadas_tools:
            dados_fn = chamada.get("function", {})
            nome_fn = dados_fn.get("name", "")
            argumentos = dados_fn.get("arguments") or {}

            logger.info(f"  -> IA escolheu a Tool: {nome_fn}({argumentos})")

            funcao_python = mapa_execucao.get(nome_fn)
            if not funcao_python:
                resultado_str = f"Erro: Ferramenta '{nome_fn}' não existe no cardápio."
            else:
                # Se vai observar uma nova tela, limpa os mapas antigos do histórico antes
                if nome_fn == "observar_pagina_atual":
                    compactar_mapas_antigos(historico)
                try:
                    resultado_str = str(funcao_python(**argumentos))
                except Exception as e:
                    resultado_str = f"Erro ao executar '{nome_fn}': {e}"

            logger.info(f"  <- Retorno da Tool: {resultado_str[:140]}...")

            # Devolve a observação para o histórico da IA decidir o próximo passo
            historico.append({
                "role": "tool",
                "name": nome_fn,
                "content": resultado_str,
            })

    logger.warning("[Limite Atingido] O agente atingiu o número máximo de passos de segurança.")
    return "Ciclo encerrado por limite máximo de passos."


# =========================================================================
# TESTE RÁPIDO DE COMUNICAÇÃO (SIMULAÇÃO SEM ABRIR NAVEGADOR)
# =========================================================================
if __name__ == "__main__":
    estado_simulado = {"logado": False}

    def observar_pagina_atual() -> str:
        """
        Olha para a página atual do navegador e retorna o mapa limpo do que está na tela.
        Use SEMPRE que precisar saber em qual tela estamos ou quais protocolos existem.
        """
        if not estado_simulado["logado"]:
            return "TELA ATUAL: Central de Segurança PR (Login). Campos visíveis: CPF, Senha. Status: Deslogado."
        return (
            "TELA ATUAL: Caixa SESP/CTIC/SGD | Aba: Protocolos no Local | "
            "Protocolos novos pendentes: 267633118 | Outras abas já limpas."
        )

    def fazer_login_seguro() -> str:
        """
        Realiza o login automático no e-Protocolo usando as credenciais seguras do cofre (.env).
        Use APENAS quando observar_pagina_atual indicar que estamos na tela de Login/Deslogado.
        """
        estado_simulado["logado"] = True
        return "Sucesso: Login realizado via .env sem expor credenciais. Página redirecionada para o painel."

    def analisar_protocolo_e_gerar_despacho(numero_protocolo: str) -> str:
        """
        Baixa o PDF do protocolo informado, analisa o pedido em sala separada e salva o resumo + pré-despacho.
        ATENÇÃO: Só use DEPOIS de chamar observar_pagina_atual() e usar um número real visto na tela!
        """
        if not estado_simulado["logado"]:
            return "Bloqueado: Você ainda está deslogado. Use observar_pagina_atual() e fazer_login_seguro() primeiro."
        return f"OK: Protocolo {numero_protocolo} lido, resumo executivo e pré-despacho salvos em relatorios/."

    resposta = executar_loop_agente(
        objetivo_missao=(
            "Observe onde estamos no sistema, faça login se estiver deslogado, "
            "verifique novamente a página pós-login, analise os protocolos pendentes encontrados "
            "e ao terminar me dê um resumo curto do que foi feito."
        ),
        lista_funcoes=[observar_pagina_atual, fazer_login_seguro, analisar_protocolo_e_gerar_despacho],
        max_passos=8,
    )
    print("\n=== RESPOSTA FINAL DO AGENTE ===\n", resposta)
