import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Dict, Optional
from config.settings import settings
from src.utils.doc_generator import gerar_despacho_docx
from src.utils.logger import get_logger

logger = get_logger(__name__)


class ProtocoloAIAnalyzer:
    def __init__(self, pasta_relatorios: Optional[str] = None, caminho_modelo_docx: Optional[str] = None):
        self.base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        self.model = settings.OLLAMA_MODEL
        self.pasta_relatorios = pasta_relatorios or settings.PASTA_RELATORIOS
        self.caminho_modelo_docx = caminho_modelo_docx
        os.makedirs(self.pasta_relatorios, exist_ok=True)
        self.caminho_indice = os.path.join(self.pasta_relatorios, "indice_analisados.json")
        self.resultados_sessao = []
        logger.debug(
            f"[Init] ProtocoloAIAnalyzer pronto | modelo={self.model} | threads={settings.OLLAMA_NUM_THREAD} | url={self.base_url}"
        )

    # =====================================================================
    # MEMÓRIA DE LONGO PRAZO (EVITA REPROCESSAR O QUE NÃO TEVE MOVIMENTO)
    # =====================================================================
    def carregar_indice(self) -> Dict[str, Dict[str, str]]:
        if not os.path.exists(self.caminho_indice):
            return {}
        try:
            with open(self.caminho_indice, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"[Memória] Falha ao ler {self.caminho_indice}, recriando: {e}")
            return {}

    def ja_foi_analisado(self, numero_protocolo: str, data_envio: str = "") -> bool:
        numero_limpo = re.sub(r"\D", "", numero_protocolo)
        indice = self.carregar_indice()
        registro = indice.get(numero_limpo)
        if not registro:
            return False
        # Se a data de envio na tabela mudou, significa que houve novo despacho -> reanalisar!
        if data_envio and registro.get("data_envio") and registro.get("data_envio") != data_envio:
            logger.debug(f"[Memória] Protocolo {numero_limpo} teve nova movimentação ({data_envio}).")
            return False
        caminho_salvo = registro.get("arquivo", "")
        return bool(caminho_salvo and os.path.exists(caminho_salvo))

    def salvar_no_indice(self, numero_limpo: str, modo: str, data_envio: str, caminho_arquivo: str) -> None:
        indice = self.carregar_indice()
        indice[numero_limpo] = {
            "modo": modo,
            "data_envio": data_envio,
            "analisado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "arquivo": caminho_arquivo,
        }
        with open(self.caminho_indice, "w", encoding="utf-8") as f:
            json.dump(indice, f, ensure_ascii=False, indent=2)
        logger.debug(f"[Memória] Protocolo {numero_limpo} gravado no índice permanente.")

    # =====================================================================
    # SALA SEPARADA DE ANÁLISE (GERAR_DESPACHO vs ALERTA_ASSINATURA)
    # =====================================================================
    def analisar_protocolo(
        self,
        numero_protocolo: str,
        texto_documento: str,
        modo: str = "GERAR_DESPACHO",
        metadados: Optional[Dict[str, str]] = None,
        gerar_docx: bool = True,
        modelo_override: Optional[str] = None,
    ) -> str:
        """
        Analisa o PDF em chamada isolada ao Ollama (sem poluir a memória de navegação):
        - GERAR_DESPACHO: Recebe JSON estruturado, gera o .docx oficial (templates/despacho_modelo.docx)
          e salva também o resumo .md para o painel consolidado.
        - ALERTA_ASSINATURA: Produz Alerta curto de 2-3 linhas em Markdown (sem gerar .docx).
        """
        inicio = time.perf_counter()
        numero_limpo = re.sub(r"\D", "", numero_protocolo)
        metadados = metadados or {}
        protocolo_formatado = metadados.get("protocolo", numero_protocolo)
        modo = (modo or "GERAR_DESPACHO").upper().strip()

        logger.debug(
            f"[Debug Entrada] analisar_protocolo | num={numero_limpo} | modo={modo} | chars_pdf={len(texto_documento)}"
        )

        # Limita o tamanho bruto por segurança para nunca estourar num_ctx em textos densos
        trecho_seguro = texto_documento[:18000]
        contexto_tabela = (
            f" Protocolo formatado: {protocolo_formatado}\n"
            f" Aba de origem: {metadados.get('origem_aba', 'N/I')}\n"
            f" Interessado na tabela: {metadados.get('interessado', 'N/I')}\n"
            f" Dias no local: {metadados.get('dias_no_local', 'N/I')} | Prazo: {metadados.get('prazo', 'Sem prazo')}\n"
            f" Status de assinatura: {metadados.get('status_assinatura', 'Normal')}\n"
        )

        if modo == "ALERTA_ASSINATURA":
            prompt_sistema = f"""Você é um analista sênior de triagem no sistema e-Protocolo do Estado do Paraná ({settings.SETOR_PROTOCOLO}).
Este protocolo possui PENDÊNCIA DE ASSINATURA na caixa do usuário (NÃO cabe elaborar um novo despacho agora).

Sua missão é gerar APENAS um alerta rápido e claro no seguinte formato Markdown:

# ⚠️ Alerta de Assinatura - Protocolo {protocolo_formatado}

- **Situação Detectada na Caixa:** {metadados.get('status_assinatura', 'Pendência de assinatura em aberto')}
- **Interessado / Origem:** [Órgão ou pessoa interessada]
- **Do que se trata o documento (2 linhas):** [Explique objetivamente qual documento/despacho está aguardando assinatura e quem o elaborou]
- **Ação Recomendada ao Usuário:** Verificar o documento no e-Protocolo para assinar ou acompanhar a assinatura pendente. *(Nenhum pré-despacho gerado).*

Seja estritamente fiel aos fatos do documento."""
        else:
            prompt_sistema = f"""Você é um analista sênior de administração pública no sistema e-Protocolo do Estado do Paraná, atuando no setor {settings.SETOR_PROTOCOLO}.
Analise o texto extraído do protocolo com foco em duas coisas:
1) Reconstruir rapidamente a linha do tempo (apenas os 3 a 5 fatos mais relevantes).
2) Identificar exatamente o que foi solicitado no ÚLTIMO despacho/encaminhamento que enviou o protocolo para a nossa caixa ({settings.SETOR_PROTOCOLO}) e redigir a resposta direta a esse pedido.

Responda OBRIGATORIAMENTE com um único objeto JSON válido contendo exatamente estas chaves:
{{
  "grau_atencao": "URGENTE ou AÇÃO TÉCNICA ou APENAS CIÊNCIA",
  "interessado": "Nome do órgão ou servidor solicitante",
  "assunto": "Síntese objetiva do assunto principal em 1 frase curta (sem prefixo 'Assunto:')",
  "resumo_passos": [
    "Primeiro acontecimento relevante (como o protocolo surgiu e quem solicitou, em 1 ou 2 frases curtas).",
    "Segundo acontecimento relevante (principais encaminhamentos ou despachos intermediários).",
    "Último acontecimento (quem enviou o protocolo para nossa caixa e o que pediu especificamente)."
  ],
  "corpo_resposta": "Resposta formal e objetiva do setor {settings.SETOR_PROTOCOLO} atendendo diretamente ao que foi solicitado no ÚLTIMO despacho/movimentação. Use linguagem administrativa padrão do Estado do Paraná. NÃO inclua cabeçalho, número de protocolo, 'Respeitosamente' nem assinaturas. Se faltar algum dado técnico que só o servidor possui, sinalize como [PREENCHER DADO TÉCNICO].",
  "destino_sugerido": "Órgão/setor para onde o processo deve seguir ou arquivamento/ciência"
}}

Regras rígidas:
- Em "resumo_passos", escreva no mínimo 2 e no máximo 4 itens curtos e diretos ao ponto (não coloque números na frente do texto, pois o sistema numera automaticamente).- Seja estritamente factual e nunca invente informações que não constem no documento."""
        opcoes_ollama = {
            "temperature": 0.1,
            "num_ctx": settings.OLLAMA_NUM_CTX,
        }
        if settings.OLLAMA_NUM_THREAD > 0:
            opcoes_ollama["num_thread"] = settings.OLLAMA_NUM_THREAD

        modelo_em_uso = modelo_override or self.model
        payload = {
            "model": modelo_em_uso,
            "messages": [
                {"role": "system", "content": prompt_sistema},
                {
                    "role": "user",
                    "content": f"Metadados da caixa:\n{contexto_tabela}\n\nTexto extraído do PDF:\n{trecho_seguro}",
                },
            ],
            "stream": False,
            "options": opcoes_ollama,
        }

        # Ativa JSON garantido apenas no modo GERAR_DESPACHO
        if modo != "ALERTA_ASSINATURA":
            payload["format"] = "json"

        url_chat = f"{self.base_url}/api/chat"
        dados_json = json.dumps(payload).encode("utf-8")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        requisicao = urllib.request.Request(
            url_chat,
            data=dados_json,
            headers={"Content-Type": "application/json"},
        )

        try:
            logger.info(
                f"[IA Sala Separada] Enviando protocolo {numero_limpo} ({modo}) ao Ollama ({self.model})..."
            )
            with opener.open(requisicao, timeout=600) as resposta:
                status_http = resposta.status
                resposta_json = json.loads(resposta.read().decode("utf-8"))
                conteudo_bruto = resposta_json.get("message", {}).get("content", "").strip()

            caminho_docx = ""
            if modo == "ALERTA_ASSINATURA":
                conteudo_resumo = conteudo_bruto
            else:
                dados_ia = json.loads(conteudo_bruto)
                assunto = str(dados_ia.get("assunto") or "Assunto não identificado").strip()
                grau_atencao = str(dados_ia.get("grau_atencao") or "AÇÃO TÉCNICA").strip()
                interessado = str(dados_ia.get("interessado") or metadados.get("interessado", "N/I")).strip()
                destino = str(dados_ia.get("destino_sugerido") or "N/I").strip()

                # Limpa e numera os passos do histórico (máximo 4)
                passos_brutos = dados_ia.get("resumo_passos") or []
                if isinstance(passos_brutos, str):
                    passos_brutos = [p for p in passos_brutos.splitlines() if p.strip()]

                passos_limpos = []
                for passo in passos_brutos[:4]:
                    texto_limpo = re.sub(r"^\s*(?:\d+[\.\)\-]\s*|[\-\*•]\s*)", "", str(passo).strip())
                    if texto_limpo:
                        passos_limpos.append(texto_limpo)

                if passos_limpos:
                    resumo_breve = "\n\n".join(
                        f"{i}. {texto}" for i, texto in enumerate(passos_limpos, start=1)
                    )
                    proximo_numero = len(passos_limpos) + 1
                else:
                    resumo_breve = str(dados_ia.get("resumo_breve") or "").strip()
                    proximo_numero = 2 if resumo_breve else 1

                # Limpa eventual número na resposta e coloca o último número da sequência
                resposta_limpa = re.sub(
                    r"^\s*(?:\d+[\.\)\-]\s*|[\-\*•]\s*)",
                    "",
                    str(dados_ia.get("corpo_resposta") or "").strip(),
                )
                corpo_resposta = f"{proximo_numero}. {resposta_limpa}" if resposta_limpa else ""

                if gerar_docx:
                    try:
                        caminho_docx = gerar_despacho_docx(
                            numero_protocolo=protocolo_formatado,
                            assunto=assunto,
                            resumo_breve=resumo_breve,
                            corpo_resposta=corpo_resposta,
                            caminho_modelo=self.caminho_modelo_docx,
                            pasta_saida=self.pasta_relatorios,
                        )
                    except FileNotFoundError as e:
                        logger.warning(f"[DOCX] Modelo Word não encontrado, seguindo apenas com .md: {e}")

                # Monta o Markdown para o painel consolidado do dia
                conteudo_resumo = (
                    f"# 📋 Relatório e Pré-Despacho - Protocolo {protocolo_formatado}\n\n"
                    f"- **Documento Word Gerado:** `{caminho_docx}`\n"
                    f"- **Grau de Atenção:** {grau_atencao}\n"
                    f"- **Interessado / Origem:** {interessado}\n"
                    f"- **Assunto Principal:** {assunto}\n"
                    f"- **Destino Sugerido Pós-Análise:** {destino}\n\n"
                    f"## 📝 Resumo Breve\n{resumo_breve}\n\n"
                    f"## ✍️ Corpo do Despacho\n{corpo_resposta}\n"
                )

            prefixo = "alerta" if modo == "ALERTA_ASSINATURA" else "resumo"
            caminho_relatorio = os.path.join(self.pasta_relatorios, f"{prefixo}_{numero_limpo}.md")
            with open(caminho_relatorio, "w", encoding="utf-8") as f:
                f.write(conteudo_resumo)

            self.salvar_no_indice(
                numero_limpo=numero_limpo,
                modo=modo,
                data_envio=metadados.get("data_envio", ""),
                caminho_arquivo=caminho_docx or caminho_relatorio,
            )
            self.resultados_sessao.append(
                {
                    "numero": protocolo_formatado,
                    "modo": modo,
                    "arquivo": caminho_docx or caminho_relatorio,
                    "conteudo": conteudo_resumo,
                }
            )

            logger.info(
                f"[OK] Análise ({modo}) concluída (HTTP {status_http}) em {time.perf_counter() - inicio:.2f}s -> {caminho_docx or caminho_relatorio}"
            )
            return caminho_docx or caminho_relatorio

        except urllib.error.HTTPError as e:
            detalhe_ollama = ""
            try:
                detalhe_ollama = e.read().decode("utf-8", errors="replace")
            except Exception:
                pass
            logger.exception(
                f"[ERRO DEBUG] Ollama retornou HTTP {e.code} no protocolo {numero_limpo} | Detalhe interno: {detalhe_ollama}"
            )
            return ""
        except urllib.error.URLError as e:
            logger.exception(
                f"[ERRO DEBUG] Falha de conexão com Ollama em {self.base_url} no protocolo {numero_limpo}: {e}"
            )
            return ""
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Erro inesperado em analisar_protocolo({numero_limpo}): {e}")
            return ""

    def gerar_resumo(self, numero_protocolo: str, texto_documento: str) -> str:
        """Mantido por compatibilidade direta."""
        return self.analisar_protocolo(numero_protocolo, texto_documento, modo="GERAR_DESPACHO")

    def consolidar_painel_sessao(self) -> str:
        """
        Reúne todos os alertas de assinatura e pré-despachos gerados nesta execução
        em um único arquivo consolidado fácil de ler pelo servidor.
        """
        caminho_painel = os.path.join(self.pasta_relatorios, "painel_triagem_dia.md")
        agora = datetime.now().strftime("%d/%m/%Y %H:%M")

        linhas = [
            f"# Painel Consolidado de Triagem — e-Protocolo ({agora})",
            f"**Setor:** `{settings.SETOR_PROTOCOLO}` | **Total processado nesta execução:** {len(self.resultados_sessao)}\n",
            "---\n",
        ]

        if not self.resultados_sessao:
            linhas.append("*Nenhum protocolo novo ou movimentado exigiu processamento nesta rodada.*\n")
        else:
            # Exibe primeiro os alertas rápidos de assinatura e em seguida os relatórios com pré-despacho
            alertas = [r for r in self.resultados_sessao if r["modo"] == "ALERTA_ASSINATURA"]
            despachos = [r for r in self.resultados_sessao if r["modo"] != "ALERTA_ASSINATURA"]

            if alertas:
                linhas.append("## 1. Alertas de Pendência de Assinatura\n")
                for item in alertas:
                    linhas.append(item["conteudo"] + "\n\n---\n")

            if despachos:
                linhas.append("## 2. Protocolos Analisados com Sugestão de Pré-Despacho\n")
                for item in despachos:
                    linhas.append(item["conteudo"] + "\n\n---\n")

        with open(caminho_painel, "w", encoding="utf-8") as f:
            f.write("\n".join(linhas))

        logger.info(f"[Painel Consolidado] Salvo em: {caminho_painel}")
        return caminho_painel