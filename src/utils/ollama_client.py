import json
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional
from src.utils.logger import get_logger

logger = get_logger(__name__)


def _abrir_requisicao(requisicao: urllib.request.Request, timeout: int = 300) -> str:
    """Executa requisição HTTP ignorando proxy corporativo para tráfego local."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(requisicao, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def listar_modelos_ollama(base_url: str, timeout: int = 5) -> List[str]:
    """Consulta GET /api/tags e retorna os nomes dos modelos instalados no Ollama."""
    url = f"{base_url.rstrip('/')}/api/tags"
    req = urllib.request.Request(url, method="GET")
    try:
        dados = json.loads(_abrir_requisicao(req, timeout=timeout))
        return [m.get("name", "") for m in dados.get("models", []) if m.get("name")]
    except Exception:
        return []


def resolver_modelo_disponivel(base_url: str, modelo_preferido: str) -> str:
    """
    Garante compatibilidade entre máquinas de colegas:
    Se o modelo configurado (ex: 'llama3.1-8b') não existir exatamente com esse nome,
    procura equivalentes instalados (ex: 'llama3.1:8b', 'llama3.1:latest', 'llama3.2:latest')
    ou usa o primeiro modelo disponível no Ollama do usuário.
    """
    instalados = listar_modelos_ollama(base_url)
    if not instalados:
        return modelo_preferido

    if modelo_preferido in instalados:
        return modelo_preferido

    # Normaliza hífen vs dois-pontos e :latest; se não bater, escolhe qualquer modelo instalado
    pref_norm = modelo_preferido.replace("-", ":").lower()
    for m in instalados:
        m_norm = m.replace("-", ":").lower()
        if m_norm == pref_norm or m_norm.startswith(pref_norm.split(":")[0]):
            logger.info(f"[Ollama] Modelo '{modelo_preferido}' mapeado automaticamente para '{m}'.")
            return m

    # Fallback final: pega qualquer modelo disponível (mesmo 1B/3B menor) para nunca falhar por 404
    for familia in ("llama3.1", "qwen2.5", "llama3.2", "llama3", "gemma", "mistral", "phi"):
        for m in instalados:
            if familia in m.lower():
                logger.warning(f"[Ollama Fallback] Usando modelo disponível '{m}' no lugar de '{modelo_preferido}'.")
                return m

    logger.warning(
        f"[Ollama Fallback] Modelo '{modelo_preferido}' não encontrado em {instalados}. Usando '{instalados[0]}'."
    )
    return instalados[0]


def extrair_json_seguro(texto_bruto: str) -> Dict[str, Any]:
    """
    Extrai JSON válido mesmo que versões antigas do Ollama envolvam a resposta
    em blocos ```json ... ``` ou adicionem texto antes/depois das chaves.
    """
    texto = (texto_bruto or "").strip()
    if not texto:
        return {}

    try:
        return json.loads(texto)
    except json.JSONDecodeError:
        pass

    # Tenta capturar o primeiro bloco { ... } completo
    match = re.search(r"\{[\s\S]*\}", texto)
    if match:
        try:
            return json.loads(match.group(0))
        except json.JSONDecodeError:
            pass

    raise json.JSONDecodeError("Não foi possível extrair JSON válido da resposta do Ollama.", texto, 0)


def chamar_ollama_chat(
    base_url: str,
    modelo: str,
    messages: List[Dict[str, str]],
    num_ctx: int = 4096,
    num_thread: int = 4,
    exigir_json: bool = False,
    timeout: int = 600,
) -> str:
    """
    Envia requisição ao /api/chat compatível com qualquer versão do Ollama.
    Se uma versão antiga rejeitar o parâmetro 'format': 'json', tenta novamente sem ele.
    """
    inicio = time.perf_counter()
    url_chat = f"{base_url.rstrip('/')}/api/chat"
    modelo_real = resolver_modelo_disponivel(base_url, modelo)

    opcoes: Dict[str, Any] = {
        "temperature": 0.1,
        "num_ctx": num_ctx,
    }
    if num_thread > 0:
        opcoes["num_thread"] = num_thread

    payload: Dict[str, Any] = {
        "model": modelo_real,
        "messages": messages,
        "stream": False,
        "options": opcoes,
    }
    if exigir_json:
        payload["format"] = "json"

    def _enviar(url_destino: str, corpo: Dict[str, Any], eh_generate: bool = False) -> str:
        dados_json = json.dumps(corpo).encode("utf-8")
        req = urllib.request.Request(
            url_destino,
            data=dados_json,
            headers={"Content-Type": "application/json"},
        )
        resposta_raw = _abrir_requisicao(req, timeout=timeout)
        dados = json.loads(resposta_raw)
        if eh_generate:
            return dados.get("response", "").strip()
        return dados.get("message", {}).get("content", "").strip()

    try:
        conteudo = _enviar(url_chat, payload)
        logger.debug(f"[Ollama] Resposta ({modelo_real}) em {time.perf_counter() - inicio:.2f}s.")
        return conteudo
    except urllib.error.HTTPError as e:
        detalhe = e.read().decode("utf-8", errors="replace")
        # Fallback 1: versões antigas do Ollama sem parâmetro format='json'
        if exigir_json and e.code in (400, 422, 500) and "format" in detalhe.lower():
            logger.warning("[Ollama] Servidor não aceitou format='json'; reenviando em modo texto compatível...")
            payload.pop("format", None)
            return _enviar(url_chat, payload)

        # Fallback 2: se /api/chat retornou 404 de rota (versão muito antiga), tenta /api/generate
        if e.code == 404 and "model" not in detalhe.lower():
            logger.warning("[Ollama] Rota /api/chat retornou 404; tentando rota legada /api/generate...")
            prompt_unico = "\n\n".join(f"[{m['role'].upper()}]\n{m['content']}" for m in messages)
            payload_gen: Dict[str, Any] = {
                "model": modelo_real,
                "prompt": prompt_unico,
                "stream": False,
                "options": opcoes,
            }
            url_gen = f"{base_url.rstrip('/')}/api/generate"
            return _enviar(url_gen, payload_gen, eh_generate=True)

        if e.code == 404:
            raise RuntimeError(
                f"Modelo '{modelo_real}' não encontrado no Ollama (HTTP 404). "
                f"Detalhe: {detalhe}. Verifique com 'ollama list' se há um modelo instalado."
            ) from e

        logger.exception(f"[ERRO DEBUG] Ollama HTTP {e.code} em {url_chat} | Detalhe: {detalhe}")
        raise
