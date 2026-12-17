import json
import os
import re
import sys
import time
import urllib.error
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from config.settings import settings
from src.ai.response_template import _limpar_ruido, buscar_modelos_usuario
from src.utils.doc_generator import gerar_despacho_docx
from src.utils.logger import get_logger
from src.utils.ollama_client import chamar_ollama_chat, extrair_json_seguro

logger = get_logger(__name__)


def _obter_setores_ativos() -> List[str]:
    if settings.SETORES_USUARIO:
        return [s.strip() for s in settings.SETORES_USUARIO if s and s.strip()]
    if settings.SETOR_PROTOCOLO and settings.SETOR_PROTOCOLO.strip():
        return [settings.SETOR_PROTOCOLO.strip()]
    return []


def _autoencaminhamento_detectado(dados_ia: Dict[str, object], setores_usuario: List[str]) -> bool:
    if not isinstance(dados_ia, dict) or not setores_usuario:
        return False

    termos_genericos = {
        "sesp", "ctic", "dgsp", "subdivisao", "subdivisão", "coordenacao", "coordenação",
        "divisao", "divisão", "setor", "area", "área", "gestao", "gestão", "dados",
        "tecnologia", "informacao", "informação", "comunicacao", "comunicação",
        "para", "com", "dos", "das", "geral", "analise", "análise",
    }

    # Bloqueia destinos vagos que apontam para o órgão-pai sem subdivisão específica
    destinos_vagos_proibidos = {
        "secretaria da seguranca publica",
        "secretaria da segurança pública",
        "secretaria de estado da seguranca publica",
        "secretaria de estado da segurança pública",
        "secretaria de seguranca publica do estado do parana",
        "secretaria de segurança pública do estado do paraná",
        "sesp",
        "ctic",
        "centro de tecnologia da informacao e comunicacao",
        "centro de tecnologia da informação e comunicação",
        "centro de tecnologia da informacao e comunicacao da sesp",
        "centro de tecnologia da informação e comunicação da sesp",
        "centro de tecnologia da informacao e comunicacoes da sesp",
        "centro de tecnologia da informação e comunicações da sesp",
    }

    alvos_proprios = set()
    for setor_usuario in setores_usuario:
        codigo = setor_usuario.split(" - ")[0].strip().lower()
        sigla_final = codigo.split("/")[-1].strip() if "/" in codigo else codigo
        nome_desc = setor_usuario.split(" - ", 1)[1].strip().lower() if " - " in setor_usuario else ""

        for termo in (codigo, sigla_final, nome_desc):
            if len(termo) >= 3 and termo not in termos_genericos:
                alvos_proprios.add(termo)

        for palavra in re.findall(r"[a-zà-ú]{4,}", nome_desc):
            if palavra not in termos_genericos:
                alvos_proprios.add(palavra)

        if "governança" in setor_usuario.lower() or "governanca" in setor_usuario.lower() or "sgd" in codigo:
            alvos_proprios.update({
                "governança",
                "governanca",
                "coordenação-geral de governança",
                "coordenacao-geral de governanca",
                "coordenação de governança",
                "coordenacao de governanca",
                "subdivisão de governança de dados",
            })

    destino = str(dados_ia.get("destino_sugerido") or "").lower()
    destino_limpo = re.sub(r"[^a-zà-ú0-9/\s-]", "", destino).strip()
    if destino_limpo in destinos_vagos_proibidos:
        return True

    if any(re.search(rf"\b{re.escape(alvo)}\b", destino) or (len(alvo) >= 6 and alvo in destino) for alvo in alvos_proprios):
        return True

    resp = dados_ia.get("resposta_passos") or dados_ia.get("corpo_resposta") or ""
    resp_txt = " ".join(str(x) for x in resp).lower() if isinstance(resp, list) else str(resp).lower()

    verbos_envio = (
        "encaminhe-se", "encaminha-se", "encaminhado", "encaminhar",
        "remeta-se", "remetido", "remeter", "envie-se", "enviado",
    )
    if any(v in resp_txt for v in verbos_envio):
        if any(re.search(rf"\b{re.escape(alvo)}\b", resp_txt) or (len(alvo) >= 6 and alvo in resp_txt) for alvo in alvos_proprios):
            return True
        if any(re.search(rf"(?:à|ao|para\s+a?)\s*{re.escape(vago)}(?!\s*/)\b", resp_txt) for vago in destinos_vagos_proibidos):
            return True

    return False


def buscar_exemplo_semelhante(
    texto_protocolo: str,
    setores_ativos: str,
    assunto_tabela: str = "",
) -> str:
    """
    Busca na base limpa o caso real mais parecido com o protocolo atual
    usando palavras-chave + bônus se pertencer a uma das caixas ativas.
    """
    if getattr(sys, "frozen", False):
        base_dir = Path(getattr(sys, "_MEIPASS", None) or Path(sys.executable).resolve().parent)
    else:
        base_dir = Path(__file__).resolve().parent.parent.parent

    candidatos_base = [
        Path(settings.PASTA_RELATORIOS) / "base_conhecimento_limpa.json",
        base_dir / "templates" / "base_conhecimento_limpa.json",
        Path(sys.executable).resolve().parent / "templates" / "base_conhecimento_limpa.json",
    ]
    existentes = [p for p in candidatos_base if p.exists()]
    if not existentes:
        return ""
    existentes.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    caminho_base = existentes[0]

    try:
        with open(caminho_base, "r", encoding="utf-8") as f:
            dados = json.load(f)
    except Exception:
        return ""

    texto_busca = f"{assunto_tabela} {texto_protocolo}".lower()
    melhor_caso = None
    melhor_pontuacao = 0

    for caso in dados.get("casos", []):
        if not caso.get("tem_texto_real") or not caso.get("exemplo_despacho_real"):
            continue

        palavras = caso.get("palavras_chave", [])
        matches = sum(1 for p in palavras if p in texto_busca)

        if matches < 2:
            continue

        pontuacao = matches * 2
        if caso.get("validado_usuario"):
            pontuacao += 4
        caixa_caso = caso.get("caixa_setor", "").strip()
        if caixa_caso and caixa_caso in setores_ativos:
            pontuacao += 1

        if pontuacao > melhor_pontuacao:
            melhor_pontuacao = pontuacao
            melhor_caso = caso

    if not melhor_caso:
        return ""

    return (
        "\n\nPRECEDENTE REAL DO SETOR PARA CASO SEMELHANTE (ESPELHE ESTE ESTILO):\n"
        f"- Tema semelhante: {melhor_caso.get('tema')}\n"
        f"- Pedido original: {melhor_caso.get('gatilho_pedido')}\n"
        f"- Como o setor respondeu na prática: \"{melhor_caso.get('exemplo_despacho_real')}\"\n"
        "Imite a estrutura formal, o tom impessoal e o vocabulário acima ao redigir a resposta "
        "(adaptando apenas os fatos para o protocolo atual)."
    )


def _formatar_bloco_modelos(modelos_usuario: List[object]) -> str:
    if not modelos_usuario:
        return ""

    partes = ["\n\nMODELOS PADRÃO DO USUÁRIO:"]
    for idx, mod in enumerate(modelos_usuario, start=1):
        if isinstance(mod, dict):
            nome = mod.get("nome") or mod.get("titulo") or f"Modelo {idx}"
            conteudo = mod.get("conteudo") or mod.get("texto") or str(mod)
            partes.append(f"- [{nome}]: {conteudo}")
        else:
            partes.append(f"- [Modelo {idx}]: {str(mod).strip()}")
    return "\n".join(partes)


class ProtocoloAIAnalyzer:
    def __init__(self, pasta_relatorios: Optional[str] = None, caminho_modelo_docx: Optional[str] = None):
        self.base_url = settings.OLLAMA_BASE_URL.rstrip("/")
        self.model = settings.OLLAMA_MODEL
        self.pasta_relatorios = pasta_relatorios or settings.PASTA_RELATORIOS
        self.caminho_modelo_docx = caminho_modelo_docx
        os.makedirs(self.pasta_relatorios, exist_ok=True)
        self.caminho_indice = os.path.join(self.pasta_relatorios, "indice_analisados.json")
        self.resultados_sessao = []
        self.pendencias_usuario = []
        self.pendencias_verificadas = False
        logger.debug(
            f"[Init] ProtocoloAIAnalyzer pronto | modelo={self.model} | threads={settings.OLLAMA_NUM_THREAD} | url={self.base_url}"
        )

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

        if data_envio and registro.get("data_envio") and registro.get("data_envio") != data_envio:
            logger.debug(f"[Memória] Protocolo {numero_limpo} teve nova movimentação ({data_envio}).")
            return False

        caminho_md = registro.get("arquivo_md") or registro.get("arquivo", "")
        if not (caminho_md and os.path.exists(caminho_md)):
            return False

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

    def analisar_protocolo(
        self,
        numero_protocolo: str,
        texto_documento: str,
        modo: str = "GERAR_DESPACHO",
        metadados: Optional[Dict[str, str]] = None,
        gerar_docx: bool = True,
        modelo_override: Optional[str] = None,
    ) -> str:
        inicio = time.perf_counter()
        numero_limpo = re.sub(r"\D", "", numero_protocolo)
        metadados = metadados or {}
        protocolo_formatado = metadados.get("protocolo", numero_protocolo)
        modo = (modo or "GERAR_DESPACHO").upper().strip()
        setores_ativos = _obter_setores_ativos()
        setores_txt = ", ".join(setores_ativos) or settings.SETOR_PROTOCOLO

        logger.debug(
            f"[Debug Entrada] analisar_protocolo | num={numero_limpo} | modo={modo} | chars_pdf={len(texto_documento)}"
        )

        texto_limpo = _limpar_ruido(texto_documento)
        eh_extenso = len(texto_limpo) > 6000
        if len(texto_limpo) > 9500:
            trecho_seguro = (
                texto_limpo[:3000]
                + "\n\n... [trecho intermediário omitido] ...\n\n"
                + texto_limpo[-6500:]
            )
        else:
            trecho_seguro = texto_limpo
        local_atual = (
            metadados.get("local_atual")
            or metadados.get("caixa_origem")
            or setores_txt
        )
        contexto_tabela = (
            f" Protocolo formatado: {protocolo_formatado}\n"
            f" Onde o protocolo está AGORA (Local Atual): {local_atual}\n"
            f" Caixa(s) do usuário logado: {setores_txt}\n"
            f" Aba de origem: {metadados.get('origem_aba', 'N/I')}\n"
            f" Interessado na tabela: {metadados.get('interessado', 'N/I')}\n"
            f" Dias no local: {metadados.get('dias_no_local', 'N/I')} | Prazo: {metadados.get('prazo', 'Sem prazo')}\n"
            f" Status de assinatura: {metadados.get('status_assinatura', 'Normal')}\n"
        )

        if modo == "ALERTA_ASSINATURA":
            prompt_sistema = f"""Você é um analista sênior de triagem no sistema e-Protocolo do Estado do Paraná ({setores_txt}).
Este protocolo possui PENDÊNCIA DE ASSINATURA na caixa do usuário (NÃO cabe elaborar um novo despacho agora).

Sua missão é gerar APENAS um alerta rápido e claro no seguinte formato Markdown:

# ⚠️ Alerta de Assinatura - Protocolo {protocolo_formatado}

- **Situação Detectada na Caixa:** {metadados.get('status_assinatura', 'Pendência de assinatura em aberto')}
- **Interessado / Origem:** [Órgão ou pessoa interessada]
- **Do que se trata o documento (2 linhas):** [Explique objetivamente qual documento/despacho está aguardando assinatura e quem o elaborou]
- **Ação Recomendada ao Usuário:** Verificar o documento no e-Protocolo para assinar ou acompanhar a assinatura pendente. *(Nenhum pré-despacho gerado).*

Seja estritamente fiel aos fatos do documento."""
        else:
            atribuicao_efetiva = (
                settings.ATRIBUICAO_SETOR.strip()
                if getattr(settings, "ATRIBUICAO_SETOR", "") and settings.ATRIBUICAO_SETOR.strip()
                else "Análise técnica, governança de TIC e encaminhamento administrativo de demandas do setor."
            )

            if eh_extenso:
                regra_tamanho = (
                    "Processo extenso: produza 3 a 5 itens bem detalhados em 'resumo_passos' "
                    "(cada item com 2 a 4 linhas contendo órgãos envolvidos, datas, números de ofícios/contratos/folhas e fatos técnicos relevantes) "
                    "e 1 ou 2 itens em 'resposta_passos'."
                )
            else:
                regra_tamanho = (
                    "Processo curto: produza 2 ou 3 itens bem detalhados em 'resumo_passos' "
                    "(cada item com 2 a 4 linhas contendo órgãos envolvidos, datas, números de documentos/folhas e fatos relevantes) "
                    "e exatamente 1 item consolidado em 'resposta_passos'."
                )

            # CASCATA DE PRIORIDADE: 1º Modelos do Usuário -> 2º Base Aprendida (Default) -> 3º Padrão Geral
            modelos_usuario = buscar_modelos_usuario(
                pasta_modelos=settings.PASTA_MODELOS_RESPOSTA,
                texto_protocolo=trecho_seguro,
                assunto_tabela=metadados.get("detalhamento", ""),
                top_k=2,
            )

            bloco_modelos = ""
            bloco_precedente = ""

            if modelos_usuario:
                bloco_modelos = _formatar_bloco_modelos(modelos_usuario)
                bloco_precedente = buscar_exemplo_semelhante(
                    texto_protocolo=trecho_seguro,
                    setores_ativos=setores_txt,
                    assunto_tabela=metadados.get("detalhamento", ""),
                )
                regra_modelos = (
                    "2. SE FOR COMPETÊNCIA DO USUÁRIO (PRIORIDADE 1 — MODELO DO USUÁRIO):\n"
                    "   - Verifique primeiro se algum arquivo em MODELOS PADRÃO DO USUÁRIO abaixo trata do mesmo assunto deste protocolo.\n"
                    "   - Se houver modelo compatível, utilize-o como molde fiel, mantendo a redação oficial e adaptando APENAS os dados variáveis (nº do protocolo, interessado, datas, folhas/movimentação), e informe o nome exato do modelo em 'modelo_utilizado'.\n"
                    "   - Se NENHUM dos modelos do usuário bater com o assunto atual, NÃO force um modelo incompatível: use o PRECEDENTE REAL DO SETOR (se houver) ou redija no padrão formal do Estado do Paraná (informando 'APRENDIZADO_BASE' ou 'PADRAO_GERAL' em 'modelo_utilizado') e sinalize [PREENCHER DADO TÉCNICO] se faltar decisão humana."
                )
            else:
                bloco_precedente = buscar_exemplo_semelhante(
                    texto_protocolo=trecho_seguro,
                    setores_ativos=setores_txt,
                    assunto_tabela=metadados.get("detalhamento", ""),
                )
                if bloco_precedente:
                    regra_modelos = (
                        "2. SE FOR COMPETÊNCIA DO USUÁRIO (MODO DEFAULT — PRECEDENTE APRENDIDO):\n"
                        "   - Como não há modelo específico do usuário para este tema, espelhe a lógica de decisão, o tom formal e o encaminhamento do PRECEDENTE REAL DO SETOR abaixo.\n"
                        "   - Informe no campo 'modelo_utilizado' do JSON o valor 'APRENDIZADO_BASE'.\n"
                        "   - Se faltar dado técnico que só o servidor possui, sinalize como [PREENCHER DADO TÉCNICO]."
                    )
                else:
                    regra_modelos = (
                        "2. SE FOR COMPETÊNCIA DO USUÁRIO (ASSUNTO INÉDITO):\n"
                        "   - Redija a resposta objetiva em linguagem administrativa formal do Estado do Paraná (3ª pessoa impessoal), atendendo diretamente ao pedido.\n"
                        "   - Informe no campo 'modelo_utilizado' do JSON o valor 'PADRAO_GERAL'.\n"
                        "   - Se faltar dado técnico que só o servidor possui, sinalize como [PREENCHER DADO TÉCNICO]."
                    )

            prompt_sistema = f"""Você é um redator oficial de despachos administrativos no sistema e-Protocolo do Governo do Estado do Paraná.
QUEM ESTÁ RESPONDENDO AGORA:
- Onde o protocolo está neste momento: {local_atual}
- Caixa(s) ativa(s) do usuário: {setores_txt}
- Papel/Atribuição do setor: {atribuicao_efetiva}
- Seu objetivo é DAR ANDAMENTO efetivo ao processo a partir de '{local_atual}' (NUNCA devolva ou encaminhe para '{local_atual}' nem para '{setores_txt}').

FLUXO OBRIGATÓRIO DE DECISÃO:
1. TRIAGEM DE COMPETÊNCIA E FASE DO PROCESSO:
   - LEITURA DE FASE (IDA vs. VOLTA): Verifique o último andamento/manifestação nos autos. Se o órgão externo (ex.: PCPR, PMPR, CBMPR, Polícia Científica) JÁ RESPONDEU ao pedido original nas últimas folhas, NÃO solicite a mesma providência novamente! Nesse caso, dê CIÊNCIA da manifestação recebida e encaminhe para a unidade técnica interna executar ou para encerramento.
   - SE NÃO FOR COMPETÊNCIA DO USUÁRIO: NÃO resolva o mérito; redija um Despacho Intermediário dando ciência e encaminhando à subdivisão ou órgão competente.
{regra_modelos}{bloco_modelos}{bloco_precedente}

REGRA CRÍTICA ANTI-AUTOENCAMINHAMENTO E MAPA DE DESTINOS (OBRIGATÓRIA):
- O processo JÁ ESTÁ em {setores_txt}. É TERMINANTEMENTE PROIBIDO sugerir encaminhar de volta para {setores_txt}.
- NUNCA use o nome genérico do próprio órgão ("SECRETARIA DA SEGURANÇA PÚBLICA", "SESP" ou "CTIC" sozinhos) como destino.
- Escolha sempre um destinatário específico conforme a natureza da próxima ação:
  * SESP/CTIC/SIS (Subdivisão de Sistemas): execução técnica em bancos de dados (Greenplum), sistemas, scripts e saneamento/criação de acessos.
  * SESP/CTIC/SGTIC (Subdivisão de Gestão de TIC): infraestrutura, rede, VPN, servidores e suporte técnico.
  * SESP/CTIC/SCC (Subdivisão de Contratos e Convênios): contratos, licitações, termos de referência e faturamento.
  * SESP/DGSP/CTIC (Direção/Chefia do CTIC): ciência superior, aprovação gerencial ou assinatura da chefia.
  * Órgão externo específico (ex.: PCPR, PMPR, CBMPR, PCP) quando depender de manifestação externa ainda não prestada.
  * Arquivamento / Encerramento (se todas as providências já tiverem sido concluídas).

REGRAS DE LINGUAGEM OFICIAL E PROPORÇÃO (OBRIGATÓRIAS):
- Escreva SEMPRE na 3ª pessoa / voz impessoal, no estilo mais formal possível.
- NÃO force "Vistos, etc;" a menos que o modelo/precedente exija.
- NUNCA use termos informais como "nossa caixa", "para nós", "a gente", "chegou aqui". Use "este setor" ou a sigla oficial.
- {regra_tamanho}
- Não inclua cabeçalho ("Assunto:", "Protocolo:") nem assinatura/data ("Curitiba, datado...").
- REGRA DO ITEM DE DECISÃO/ENCAMINHAMENTO (OBRIGATÓRIO em "resposta_passos"):
  NUNCA redija um encaminhamento seco do tipo "encaminhe-se a X, conforme fls. Y".
  O último item de "resposta_passos" deve ser completo, formal e bem fundamentado (3 a 5 linhas), contendo obrigatoriamente os 3 elementos abaixo:
  1) Posicionamento/providência deste setor (ciência da manifestação recebida ou análise técnica realizada com base nos autos);
  2) Destino específico e finalidade objetiva (para qual subdivisão/órgão o processo segue e exatamente qual providência se espera dele: execução técnica, validação, ciência superior ou saneamento);
  3) Fluxo posterior (se os autos devem ser restituídos a esta unidade após o cumprimento para consolidação/encerramento, ou se seguem para arquivamento).

Responda OBRIGATORIAMENTE com um único objeto JSON válido contendo exatamente estas chaves (NUNCA deixe colchetes de exemplo como [Órgão] ou 'fls. XX' — preencha apenas com dados reais do documento):
{{
  "competencia": "PROPRIA ou INTERMEDIARIO",
  "modelo_utilizado": "Nome do modelo do usuário usado, ou APRENDIZADO_BASE, ou PADRAO_GERAL",
  "grau_atencao": "URGENTE ou AÇÃO TÉCNICA ou APENAS CIÊNCIA",
  "interessado": "Nome oficial do órgão ou servidor solicitante",
  "assunto": "SÍNTESE DO ASSUNTO PRINCIPAL EM POUCAS PALAVRAS (sem prefixo 'Assunto:')",
  "resumo_passos": [
    "Trata-se do eProtocolo nº {protocolo_formatado}, instaurado por órgão solicitante real com o objetivo de atender demanda específica.",
    "Em despacho/movimentação recente, o setor ou órgão manifestou-se informando os fatos observados nos autos."
  ],
  "resposta_passos": [
    "Diante do exposto, toma-se ciência da manifestação constante nos autos e encaminha-se o presente expediente à subdivisão ou órgão competente para ciência e adoção das providências técnicas cabíveis, solicitando a posterior restituição a esta Subdivisão para consolidação e encerramento."
  ],
  "destino_sugerido": "Sigla específica da subdivisão/órgão (ex: SESP/CTIC/SIS) ou Arquivamento"
}}

Seja estritamente factual e nunca invente informações ausentes no documento."""

        andamentos_txt = str(metadados.get("andamentos_completo") or "").strip()
        bloco_andamentos = (
            f"\n\nHistórico de andamentos (#tabelaAndamentos):\n{andamentos_txt[:1500]}"
            if andamentos_txt
            else ""
        )

        modelo_em_uso = modelo_override or self.model
        mensagens = [
            {"role": "system", "content": prompt_sistema},
            {
                "role": "user",
                "content": f"Metadados da caixa:\n{contexto_tabela}{bloco_andamentos}\n\nTexto extraído do PDF:\n{trecho_seguro}",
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
                    setores_bloqueados = list(dict.fromkeys([*setores_ativos, local_atual]))
                    if _autoencaminhamento_detectado(dados_ia, setores_bloqueados):
                        logger.warning(
                            f"[Anti-Autoencaminhamento] IA sugeriu destino inválido/próprio ('{dados_ia.get('destino_sugerido')}') "
                            f"para {numero_limpo}. Solicitando correção automática..."
                        )
                        mensagens_correcao = mensagens + [
                            {"role": "assistant", "content": conteudo_bruto},
                            {
                                "role": "user",
                                "content": (
                                    f"CORREÇÃO OBRIGATÓRIA: Você indicou '{dados_ia.get('destino_sugerido')}', que é o próprio setor ({setores_txt}) "
                                    "ou o nome genérico da Secretaria/Centro! "
                                    "Reescreva o JSON mantendo o resumo e corrigindo 'resposta_passos' e 'destino_sugerido' "
                                    "para apontar exclusivamente a uma subdivisão específica (ex.: SESP/CTIC/SIS, SESP/CTIC/SGTIC, SESP/CTIC/SCC, SESP/DGSP/CTIC), "
                                    "ao órgão externo específico ou para Arquivamento."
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
                        f"[IA Fallback] Modelo '{modelo_em_uso}' não retornou JSON válido para {numero_limpo}."
                    )
                    dados_ia = {
                        "competencia": "PROPRIA",
                        "modelo_utilizado": "FALLBACK",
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

                competencia = str(dados_ia.get("competencia") or "PROPRIA").strip()
                modelo_utilizado = str(dados_ia.get("modelo_utilizado") or "APRENDIZADO_BASE").strip()
                assunto = str(dados_ia.get("assunto") or "Assunto não identificado").strip()
                grau_atencao = str(dados_ia.get("grau_atencao") or "AÇÃO TÉCNICA").strip()
                interessado = str(dados_ia.get("interessado") or metadados.get("interessado", "N/I")).strip()
                destino = str(dados_ia.get("destino_sugerido") or "N/I").strip()

                passos_brutos = dados_ia.get("resumo_passos") or []
                if isinstance(passos_brutos, str):
                    passos_brutos = [p for p in passos_brutos.splitlines() if p.strip()]

                max_resumo = 5 if eh_extenso else 3
                passos_limpos = []
                for passo in passos_brutos[:max_resumo]:
                    texto_limpo = re.sub(r"^\s*(?:\d+[\.\)\-]\s*|[\-\*•]\s*)", "", str(passo).strip())
                    if texto_limpo:
                        passos_limpos.append(texto_limpo)

                if not passos_limpos and dados_ia.get("resumo_breve"):
                    texto_fb = re.sub(r"^\s*(?:\d+[\.\)\-]\s*|[\-\*•]\s*)", "", str(dados_ia.get("resumo_breve")).strip())
                    if texto_fb:
                        passos_limpos.append(texto_fb)

                itens_resumo = [f"{idx_r} - {texto_r}" for idx_r, texto_r in enumerate(passos_limpos, start=1)]
                resumo_breve = "\n\n".join(itens_resumo)

                proximo_numero = len(itens_resumo) + 1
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

                conteudo_resumo = (
                    f"# 📋 Relatório e Pré-Despacho - Protocolo {protocolo_formatado}\n\n"
                    f"- **Documento Word Gerado:** `{caminho_docx}`\n"
                    f"- **Competência / Origem da Resposta:** {competencia} (`{modelo_utilizado}`)\n"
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
        return self.analisar_protocolo(numero_protocolo, texto_documento, modo="GERAR_DESPACHO")

    def consolidar_painel_sessao(self) -> str:
        caminho_painel = os.path.join(self.pasta_relatorios, "painel_triagem_dia.md")
        agora = datetime.now().strftime("%d/%m/%Y %H:%M")
        setores_txt = ", ".join(_obter_setores_ativos()) or settings.SETOR_PROTOCOLO

        linhas = [
            f"# Painel Consolidado de Triagem — e-Protocolo ({agora})",
            f"**Caixa(s):** `{setores_txt}` | **Em Minhas Pendências:** {len(self.pendencias_usuario)} | **Processados nesta execução:** {len(self.resultados_sessao)}\n",
            "---\n",
            "## 📥 Panorama da Caixa 'Minhas Pendências'\n",
        ]

        if not self.pendencias_verificadas:
            linhas.append("*Aba 'Minhas Pendências' não foi consultada nesta execução.*\n")
        elif not self.pendencias_usuario:
            linhas.append("*Nenhum protocolo encontrado na caixa 'Minhas Pendências' neste momento.*\n")
        else:
            linhas.append("| Protocolo | Interessado | Local Atual | Dias | Situação / Assinatura | Detalhamento | Triagem |")
            linhas.append("|---|---|---|---:|---|---|---|")
            for p in self.pendencias_usuario:
                prot = p.get("protocolo", "")
                inter = (p.get("interessado", "") or "").replace("|", "/")[:45]
                loc = (p.get("local_atual", "") or "").replace("|", "/")
                dias = p.get("dias_no_local", "") or "-"
                sit = (p.get("situacao_detalhada") or p.get("status_assinatura") or "").replace("|", "/")[:70]
                det = (p.get("detalhamento") or p.get("finalidade_titulo") or "").replace("|", "/")[:55]
                st = p.get("triagem_status", "")
                linhas.append(f"| `{prot}` | {inter} | {loc} | {dias} | {sit} | {det} | {st} |")
            linhas.append("")

        linhas.append("---\n")

        if not self.resultados_sessao:
            linhas.append("*Nenhum protocolo novo ou movimentado exigiu geração de novo despacho nesta rodada.*\n")
        else:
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