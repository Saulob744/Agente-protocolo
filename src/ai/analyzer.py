import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime
from typing import Dict, Optional
from config.settings import settings
from src.ai.learner import buscar_exemplos_parecidos
from src.utils.doc_generator import gerar_despacho_docx
from src.utils.logger import get_logger
from src.utils.ollama_client import chamar_ollama_chat, extrair_json_seguro

logger = get_logger(__name__)


def _autoencaminhamento_detectado(dados_ia: Dict[str, object], setor_usuario: str) -> bool:
    """Detecta se a IA sugeriu encaminhar o processo de volta para o próprio setor do usuário."""
    if not isinstance(dados_ia, dict) or not setor_usuario:
        return False

    codigo = setor_usuario.split(" - ")[0].strip().lower()
    sigla_final = codigo.split("/")[-1].strip() if "/" in codigo else codigo
    nome_desc = setor_usuario.split(" - ", 1)[1].strip().lower() if " - " in setor_usuario else ""

    alvos_proprios = {a for a in (codigo, sigla_final, nome_desc) if len(a) >= 3}
    if "governança" in setor_usuario.lower() or "sgd" in codigo:
        alvos_proprios.update({"coordenação-geral de governança", "subdivisão de governança de dados", "à governança"})

    destino = str(dados_ia.get("destino_sugerido") or "").lower()
    if any(alvo in destino for alvo in alvos_proprios):
        return True

    resp = dados_ia.get("resposta_passos") or dados_ia.get("corpo_resposta") or ""
    if isinstance(resp, list):
        resp_txt = " ".join(str(x) for x in resp).lower()
    else:
        resp_txt = str(resp).lower()

    if any(v in resp_txt for v in ("encaminhe-se", "encaminha-se", "remeta-se", "envie-se")):
        if any(alvo in resp_txt for alvo in alvos_proprios):
            return True
    return False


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

    def ja_foi_analisado(
        self,
        numero_protocolo: str,
        data_envio: str = "",
        exigir_docx: bool = False,
    ) -> bool:
        numero_limpo = re.sub(r"\D", "", numero_protocolo)
        indice = self.carregar_indice()
        registro = indice.get(numero_limpo)
        if not registro:
            return False

        # Se a data de envio na tabela mudou, significa que houve novo despacho -> reanalisar tudo!
        if data_envio and registro.get("data_envio") and registro.get("data_envio") != data_envio:
            logger.debug(f"[Memória] Protocolo {numero_limpo} teve nova movimentação ({data_envio}).")
            return False

        caminho_md = registro.get("arquivo_md") or registro.get("arquivo", "")
        if not (caminho_md and os.path.exists(caminho_md)):
            return False

        # Se o usuário pediu Análise Completa + Despacho (.docx), só considera concluído se o .docx já existir
        if exigir_docx and registro.get("modo") != "ALERTA_ASSINATURA":
            caminho_docx = registro.get("arquivo_docx", "")
            if not caminho_docx and str(registro.get("arquivo", "")).lower().endswith(".docx"):
                caminho_docx = registro.get("arquivo", "")
            if not (caminho_docx and os.path.exists(caminho_docx)):
                logger.debug(f"[Memória] Protocolo {numero_limpo} já tem resumo, mas ainda falta gerar o .docx.")
                return False

        return True

    def salvar_no_indice(
        self,
        numero_limpo: str,
        modo: str,
        data_envio: str,
        caminho_md: str,
        caminho_docx: str = "",
        dados_estruturados: Optional[Dict[str, str]] = None,
    ) -> None:
        indice = self.carregar_indice()
        registro: Dict[str, object] = {
            "modo": modo,
            "data_envio": data_envio,
            "analisado_em": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "arquivo": caminho_docx or caminho_md,
            "arquivo_md": caminho_md,
            "arquivo_docx": caminho_docx,
        }
        if dados_estruturados:
            registro["dados_estruturados"] = dados_estruturados
        indice[numero_limpo] = registro
        with open(self.caminho_indice, "w", encoding="utf-8") as f:
            json.dump(indice, f, ensure_ascii=False, indent=2)
        logger.debug(f"[Memória] Protocolo {numero_limpo} gravado no índice permanente (docx={bool(caminho_docx)}).")

    def _extrair_campos_de_markdown(self, caminho_md: str) -> Optional[Dict[str, str]]:
        """Lê assunto, resumo_breve e corpo_resposta de um resumo_*.md já salvo."""
        if not os.path.exists(caminho_md):
            return None
        try:
            with open(caminho_md, "r", encoding="utf-8") as f:
                texto = f.read()

            m_assunto = re.search(r"-\s*\*\*Assunto Principal:\*\*\s*(.+)", texto)
            m_resumo = re.search(
                r"##\s*📝\s*Resumo Breve\s*\r?\n([\s\S]*?)(?=\r?\n##\s*✍️\s*Corpo do Despacho)",
                texto,
            )
            m_corpo = re.search(r"##\s*✍️\s*Corpo do Despacho\s*\r?\n([\s\S]*)$", texto)

            assunto = m_assunto.group(1).strip() if m_assunto else ""
            resumo_breve = m_resumo.group(1).strip() if m_resumo else ""
            corpo_resposta = m_corpo.group(1).strip() if m_corpo else ""

            if not (assunto and resumo_breve and corpo_resposta):
                return None
            return {
                "assunto": assunto,
                "resumo_breve": resumo_breve,
                "corpo_resposta": corpo_resposta,
            }
        except Exception as e:
            logger.debug(f"[Memória] Falha ao extrair campos de {caminho_md}: {e}")
            return None

    def gerar_docx_de_resumo_existente(
        self,
        numero_protocolo: str,
        metadados: Optional[Dict[str, str]] = None,
    ) -> str:
        """
        Se o protocolo já foi resumido anteriormente (e não teve nova movimentação),
        aproveita os dados já extraídos para gerar o .docx em segundos sem rebaixar PDF nem chamar a IA.
        """
        numero_limpo = re.sub(r"\D", "", numero_protocolo)
        metadados = metadados or {}
        protocolo_formatado = metadados.get("protocolo", numero_protocolo)
        data_envio = metadados.get("data_envio", "")

        indice = self.carregar_indice()
        registro = indice.get(numero_limpo)
        if not registro or registro.get("modo") == "ALERTA_ASSINATURA":
            return ""
        if data_envio and registro.get("data_envio") and registro.get("data_envio") != data_envio:
            return ""

        caminho_md = registro.get("arquivo_md") or os.path.join(self.pasta_relatorios, f"resumo_{numero_limpo}.md")
        dados = registro.get("dados_estruturados") or self._extrair_campos_de_markdown(caminho_md)
        if not dados:
            return ""

        try:
            caminho_docx = gerar_despacho_docx(
                numero_protocolo=protocolo_formatado,
                assunto=dados["assunto"],
                resumo_breve=dados["resumo_breve"],
                corpo_resposta=dados["corpo_resposta"],
                caminho_modelo=self.caminho_modelo_docx,
                pasta_saida=self.pasta_relatorios,
            )
        except FileNotFoundError as e:
            logger.warning(f"[DOCX] Modelo Word não encontrado ao aproveitar resumo: {e}")
            return ""

        # Atualiza a linha do arquivo .md apontando o .docx recém-criado
        if os.path.exists(caminho_md):
            with open(caminho_md, "r", encoding="utf-8") as f:
                conteudo_md = f.read()
            conteudo_atualizado = re.sub(
                r"(-\s*\*\*Documento Word Gerado:\*\*\s*)`[^`]*`",
                lambda m: f"{m.group(1)}`{caminho_docx}`",
                conteudo_md,
            )
            with open(caminho_md, "w", encoding="utf-8") as f:
                f.write(conteudo_atualizado)
        else:
            conteudo_atualizado = ""

        self.salvar_no_indice(
            numero_limpo=numero_limpo,
            modo=registro.get("modo", "GERAR_DESPACHO"),
            data_envio=data_envio or registro.get("data_envio", ""),
            caminho_md=caminho_md,
            caminho_docx=caminho_docx,
            dados_estruturados=dados,
        )
        self.resultados_sessao.append(
            {
                "numero": protocolo_formatado,
                "modo": registro.get("modo", "GERAR_DESPACHO"),
                "arquivo": caminho_docx,
                "conteudo": conteudo_atualizado,
            }
        )
        logger.info(f"[Aproveitamento Rápido] Despacho .docx gerado sem rechamar IA -> {caminho_docx}")
        return caminho_docx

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
            # Busca até 2 precedentes aprendidos do setor para guiar decisão e estilo da resposta
            precedentes = buscar_exemplos_parecidos(
                texto_protocolo=trecho_seguro,
                assunto_tabela=metadados.get("detalhamento", ""),
                top_k=2,
                setor_usuario=settings.SETOR_PROTOCOLO,
            )
            bloco_precedentes = ""
            if precedentes:
                partes_prec = ["\n\n=== PRECEDENTES REAIS APRENDIDOS DO SETOR (USE COMO REFERÊNCIA) ==="]
                for idx_p, p in enumerate(precedentes, start=1):
                    partes_prec.append(
                        f"[Precedente {idx_p} - {p.get('tema', '')} ({p.get('tipo_decisao', '')})]\n"
                        f"- Pedido/Gatilho: {p.get('gatilho_pedido', '')}\n"
                        f"- Condição: {p.get('condicao_decisao', '')}\n"
                        f"- Padrão de Resposta: {p.get('padrao_resposta', '')}"
                    )
                bloco_precedentes = "\n\n".join(partes_prec)
                logger.info(
                    f"[RAG] {len(precedentes)} precedente(s) injetado(s) no prompt de {numero_limpo}: "
                    f"{[p.get('tema') for p in precedentes]}"
                )

            eh_extenso = len(trecho_seguro) >= 6000
            regra_tamanho = (
                "Este protocolo é EXTENSO (múltiplas páginas/movimentações): use até 3 itens em \"resumo_passos\" "
                "(apontando os 3 fatos mais importantes) e 1 ou 2 itens em \"resposta_passos\"."
                if eh_extenso
                else "Este protocolo é CURTO/OBJETIVO: use apenas 1 ou 2 itens curtos em \"resumo_passos\" e 1 item curto em \"resposta_passos\"."
            )

            atribuicao_efetiva = (
                settings.ATRIBUICAO_SETOR.strip()
                or f"Analisar tecnicamente a demanda no âmbito de '{settings.SETOR_PROTOCOLO}', responder/decidir ou restituir à origem"
            )

            prompt_sistema = f"""Você é um redator oficial de despachos administrativos no sistema e-Protocolo do Governo do Estado do Paraná.
QUEM ESTÁ RESPONDENDO AGORA:
- Setor/Caixa ativa do usuário: {settings.SETOR_PROTOCOLO}
- Papel/Atribuição deste setor: {atribuicao_efetiva}

Analise o texto extraído do protocolo {protocolo_formatado}, identifique o que o último despacho solicita ao setor acima e redija um pré-despacho oficial na linguagem mais formal, objetiva e impessoal possível.{bloco_precedentes}

REGRA CRÍTICA ANTI-AUTOENCAMINHAMENTO (OBRIGATÓRIA):
- O processo JÁ ESTÁ no setor '{settings.SETOR_PROTOCOLO}'.
- É TERMINANTEMENTE PROIBIDO sugerir encaminhar o processo de volta para o próprio setor, para a própria subdivisão ou para sinônimos dela.
  - ❌ ERRADO: "encaminhe-se à {settings.SETOR_PROTOCOLO} para manifestação" ou "encaminhe-se à Governança" (o processo JÁ está aqui!).
  - ✅ CERTO: "Em atenção ao solicitado, [PREENCHER PARECER/ORIENTAÇÃO TÉCNICA DO SETOR sobre o tema]. Diante do exposto, restituam-se os autos ao órgão de origem para ciência e providências." (ou encaminhe exclusivamente para OUTRO órgão/setor executor distinto).

REGRAS DE LINGUAGEM OFICIAL E PROPORÇÃO (OBRIGATÓRIAS):
- Escreva SEMPRE na 3ª pessoa / voz impessoal, adotando o estilo mais formal observado nos precedentes aprendidos (ex.: "Trata-se do eProtocolo nº {protocolo_formatado}...", "Informa-se que...", "Diante do exposto, encaminhe-se...", "Restituam-se os autos à origem...").
- NÃO force expressões pessoais ou fixas como "Vistos, etc;" a menos que o padrão formal do precedente realmente exija.
- NUNCA use linguagem informal ou pessoal como "nossa caixa", "foi enviado para nós", "a gente", "chegou aqui", "nosso setor". Use "este setor" ou a sigla oficial (ex.: "este CTIC/SESP").
- {regra_tamanho}
- Não inclua cabeçalho ("Assunto:", "Protocolo:") nem assinatura/data ("Curitiba, datado..."), pois o modelo Word já possui esses blocos.
- Se faltar dado técnico que só o servidor possui, sinalize como [PREENCHER DADO TÉCNICO].

Responda OBRIGATORIAMENTE com um único objeto JSON válido contendo exatamente estas chaves:
{{
  "grau_atencao": "URGENTE ou AÇÃO TÉCNICA ou APENAS CIÊNCIA",
  "interessado": "Nome oficial do órgão ou servidor solicitante",
  "assunto": "SÍNTESE DO ASSUNTO PRINCIPAL EM POUCAS PALAVRAS (sem prefixo 'Assunto:')",
  "resumo_passos": [
    "Item 1: Trata-se do eProtocolo nº {protocolo_formatado}, que versa sobre ...",
    "Item 2 (se necessário): Informa-se que ...",
    "Item 3 (apenas se processo extenso): ..."
  ],
  "resposta_passos": [
    "Item de decisão/encaminhamento: Diante do exposto, ...",
    "Item opcional de retorno (apenas se necessário): Concluídas as providências, retornem os autos ..."
  ],
  "destino_sugerido": "Órgão/setor para onde o processo deve seguir ou arquivamento/ciência"
}}

Regras adicionais:
- Se houver precedentes aprendidos acima, espelhe a lógica de decisão (inclusive devolvendo caso falte informação), a estrutura formal e o encaminhamento deles.
- Seja estritamente factual e nunca invente informações ausentes no documento."""
        modelo_em_uso = modelo_override or self.model
        mensagens = [
            {"role": "system", "content": prompt_sistema},
            {
                "role": "user",
                "content": f"Metadados da caixa:\n{contexto_tabela}\n\nTexto extraído do PDF:\n{trecho_seguro}",
            },
        ]

        try:
            logger.info(
                f"[IA Sala Separada] Enviando protocolo {numero_limpo} ({modo}) ao Ollama ({modelo_em_uso})..."
            )
            conteudo_bruto = chamar_ollama_chat(
                base_url=self.base_url,
                modelo=modelo_em_uso,
                messages=mensagens,
                num_ctx=settings.OLLAMA_NUM_CTX,
                num_thread=settings.OLLAMA_NUM_THREAD,
                exigir_json=(modo != "ALERTA_ASSINATURA"),
                timeout=600,
            )

            dados_estruturados = None
            caminho_docx = ""
            if modo == "ALERTA_ASSINATURA":
                conteudo_resumo = conteudo_bruto
            else:
                try:
                    dados_ia = extrair_json_seguro(conteudo_bruto)
                    if _autoencaminhamento_detectado(dados_ia, settings.SETOR_PROTOCOLO):
                        logger.warning(
                            f"[Anti-Autoencaminhamento] IA sugeriu encaminhar {numero_limpo} para o próprio setor "
                            f"('{settings.SETOR_PROTOCOLO}'). Solicitando correção automática..."
                        )
                        mensagens_correcao = mensagens + [
                            {"role": "assistant", "content": conteudo_bruto},
                            {
                                "role": "user",
                                "content": (
                                    f"CORREÇÃO OBRIGATÓRIA: Você encaminhou o processo para '{dados_ia.get('destino_sugerido')}', "
                                    f"mas ESTE SETOR ({settings.SETOR_PROTOCOLO}) já é quem está com o protocolo para responder! "
                                    "Reescreva o JSON mantendo o resumo e corrigindo 'resposta_passos' e 'destino_sugerido' "
                                    "para que ESTE SETOR responda à demanda (usando [PREENCHER PARECER TÉCNICO DO SETOR] se "
                                    "houver decisão pendente) e restitua os autos ao órgão solicitante de origem ou encaminhe a outro setor distinto."
                                ),
                            },
                        ]
                        conteudo_corrigido = chamar_ollama_chat(
                            base_url=self.base_url,
                            modelo=modelo_em_uso,
                            messages=mensagens_correcao,
                            num_ctx=settings.OLLAMA_NUM_CTX,
                            num_thread=settings.OLLAMA_NUM_THREAD,
                            exigir_json=True,
                            timeout=600,
                        )
                        dados_ia = extrair_json_seguro(conteudo_corrigido)
                except json.JSONDecodeError:
                    logger.warning(
                        f"[IA Fallback] Modelo '{modelo_em_uso}' não retornou JSON válido para {numero_limpo}; "
                        "aproveitando texto bruto da resposta."
                    )
                    dados_ia = {
                        "grau_atencao": "AÇÃO TÉCNICA",
                        "interessado": metadados.get("interessado", "N/I"),
                        "assunto": metadados.get("detalhamento") or f"Análise do Protocolo {protocolo_formatado}",
                        "resumo_passos": [
                            f"Protocolo {protocolo_formatado} encaminhado por {metadados.get('interessado', 'origem não informada')}.",
                            f"Assunto registrado na caixa: {metadados.get('detalhamento') or 'Ver corpo abaixo'}.",
                        ],
                        "corpo_resposta": conteudo_bruto or "Análise concluída sem texto estruturado.",
                        "destino_sugerido": "Verificar encaminhamento",
                    }
                assunto = str(dados_ia.get("assunto") or "Assunto não identificado").strip()
                grau_atencao = str(dados_ia.get("grau_atencao") or "AÇÃO TÉCNICA").strip()
                interessado = str(dados_ia.get("interessado") or metadados.get("interessado", "N/I")).strip()
                destino = str(dados_ia.get("destino_sugerido") or "N/I").strip()

                # Monta o padrão numerado proporcional (1 a 3 itens de resumo + 1 a 2 itens de resposta),
                # sem forçar "Vistos, etc;" fixo para respeitar o estilo formal aprendido.
                passos_brutos = dados_ia.get("resumo_passos") or []
                if isinstance(passos_brutos, str):
                    passos_brutos = [p for p in passos_brutos.splitlines() if p.strip()]

                max_resumo = 3 if eh_extenso else 2
                passos_limpos = []
                for passo in passos_brutos[:max_resumo]:
                    texto_limpo = re.sub(r"^\s*(?:\d+[\.\)\-]\s*|[\-\*•]\s*)", "", str(passo).strip())
                    if texto_limpo:
                        passos_limpos.append(texto_limpo)

                if not passos_limpos and dados_ia.get("resumo_breve"):
                    texto_fb = re.sub(r"^\s*(?:\d+[\.\)\-]\s*|[\-\*•]\s*)", "", str(dados_ia.get("resumo_breve")).strip())
                    if texto_fb:
                        passos_limpos.append(texto_fb)

                itens_resumo = [
                    f"{idx_r} - {texto_r}" for idx_r, texto_r in enumerate(passos_limpos, start=1)
                ]
                resumo_breve = "\n\n".join(itens_resumo)

                proximo_numero = len(itens_resumo) + 1

                # Monta 1 (curto) ou até 2 (extenso) itens finais de resposta/encaminhamento oficial
                max_resp = 2 if eh_extenso else 1
                resp_brutos = dados_ia.get("resposta_passos") or []
                if isinstance(resp_brutos, str):
                    resp_brutos = [p for p in resp_brutos.splitlines() if p.strip()]
                if not resp_brutos and dados_ia.get("corpo_resposta"):
                    resp_brutos = [str(dados_ia.get("corpo_resposta"))]

                itens_resposta = []
                for idx_resp, item_resp in enumerate(resp_brutos[:max_resp], start=proximo_numero):
                    resp_limpo = re.sub(r"^\s*(?:\d+[\.\)\-]\s*|[\-\*•]\s*)", "", str(item_resp).strip())
                    if resp_limpo:
                        itens_resposta.append(f"{idx_resp} - {resp_limpo}")
                corpo_resposta = "\n\n".join(itens_resposta)
                dados_estruturados = {
                    "assunto": assunto,
                    "resumo_breve": resumo_breve,
                    "corpo_resposta": corpo_resposta,
                }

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
                caminho_md=caminho_relatorio,
                caminho_docx=caminho_docx,
                dados_estruturados=dados_estruturados,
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
                f"[OK] Análise ({modo}) concluída em {time.perf_counter() - inicio:.2f}s -> {caminho_docx or caminho_relatorio}"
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