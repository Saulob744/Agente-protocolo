import json
import os
import urllib.request
from config.settings import settings
from src.utils.logger import get_logger

logger = get_logger(__name__)

class ProtocoloAIAnalyzer:
    def __init__(self):
        self.base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        self.model = settings.OLLAMA_MODEL
        self.pasta_relatorios = "./relatorios"
        os.makedirs(self.pasta_relatorios, exist_ok=True)

    def gerar_resumo(self, numero_protocolo: str, texto_documento: str) -> str:
        """
        Envia o texto do PDF para o Ollama local e extrai os pontos críticos do protocolo.
        """
        logger.info(f"--- Solicitando análise do Protocolo {numero_protocolo} ao Ollama ({self.model}) ---")

        prompt_sistema = """Você é um analista sênior de administração pública especialista no sistema e-Protocolo do Paraná.
Sua missão é analisar o texto extraído de um protocolo administrativo e gerar um relatório conciso, direto e executivo.

Estruture a resposta OBRIGATORIAMENTE no seguinte padrão Markdown:

# Relatório Executivo - Protocolo [NÚMERO]

- **Interessado / Origem:** [Nome do órgão ou pessoa que abriu o processo]
- **Assunto Principal:** [Síntese em 1 frase do que se trata a demanda original]
- **Histórico & Último Despacho:** [Descreva o último andamento, quem enviou, para quem enviou e o que foi solicitado expressamente]
- **Ação Requerida do Setor:** [O que o setor destinatário precisa fazer objetivamente]
- **Urgência / Prazos:** [Informar se há prazo expresso, prioridade legal ou caráter urgente]

Seja estritamente factual. Não invente dados ausentes no texto."""

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": prompt_sistema},
                {"role": "user", "content": f"Documento bruto extraído do protocolo {numero_protocolo}:\n\n{texto_documento}"}
            ],
            "stream": False,
            "options": {
                "temperature": 0.1,
                "num_ctx": 4096 
            }
        }

        url_chat = f"{self.base_url}/api/chat"
        dados_json = json.dumps(payload).encode("utf-8")

        # ProxyHandler vazio para garantir que o Windows não tente jogar o localhost no proxy SESP
        proxy_bypass = urllib.request.ProxyHandler({})
        opener = urllib.request.build_opener(proxy_bypass)

        requisicao = urllib.request.Request(
            url_chat,
            data=dados_json,
            headers={"Content-Type": "application/json"}
        )

        try:
            with opener.open(requisicao, timeout=300) as resposta:
                resposta_bytes = resposta.read()
                resposta_json = json.loads(resposta_bytes.decode("utf-8"))
                conteudo_resumo = resposta_json.get("message", {}).get("content", "")

                logger.info("[OK] Análise da IA concluída com sucesso.")
                
                # Salva o relatório em arquivo físico para consulta do usuário
                caminho_relatorio = os.path.join(self.pasta_relatorios, f"resumo_{numero_protocolo.replace('.', '').replace('-', '')}.md")
                with open(caminho_relatorio, "w", encoding="utf-8") as f:
                    f.write(conteudo_resumo)
                
                logger.info(f"[OK] Documento de resumo salvo em: {caminho_relatorio}")
                return conteudo_resumo

        except urllib.error.URLError as e:
            logger.error(f"Não foi possível conectar ao Ollama em {self.base_url}. Certifique-se de que o aplicativo Ollama está em execução. Detalhe: {e}")
            return ""
        except Exception as e:
            logger.error(f"Erro inesperado durante a inferência do Ollama: {e}")
            return ""