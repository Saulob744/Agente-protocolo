import os
import re
import time
from typing import Dict, List, Optional
import pdfplumber
from config.settings import settings
from src.utils.logger import get_logger, salvar_evidencia_debug

logger = get_logger(__name__)


# Script JavaScript enxuto que roda dentro do Chrome para ler qualquer tabela
# de protocolos (#div_pendencias ou #div_protocolos) mapeando colunas pelo cabeçalho.
JS_EXTRAIR_TABELA_PROTOCOLOS = """
({ seletorContainer, seletorTabela, exigirSemResponsavel, verificarAssinatura }) => {
    const container = document.querySelector(seletorContainer);
    if (!container) return [];

    // Importante: no e-Protocolo existe uma <table id="barra_paginacao"> antes da tabela real!
    // Por isso buscamos pelo ID específico da tabela de dados ou ignoramos 'barra_paginacao'.
    let tabela = seletorTabela ? container.querySelector(seletorTabela) : null;
    if (!tabela) {
        tabela = Array.from(container.querySelectorAll("table")).find(
            t => t.id !== "barra_paginacao" && t.querySelectorAll("tr").length > 1
        );
    }
    if (!tabela) return [];

    // 1. Lê os nomes das colunas no cabeçalho (<th>)
    const cabecalhos = Array.from(tabela.querySelectorAll("thead th, tr:first-child th")).map(
        th => th.innerText.replace(/\\s+/g, " ").trim().toLowerCase()
    );

    // 2. Varre cada linha (<tr>) procurando números reais de protocolo (XX.XXX.XXX-X)
    const regexProtocolo = /\\b\\d{2}\\.\\d{3}\\.\\d{3}-\\d\\b/;
    const linhas = Array.from(tabela.querySelectorAll("tbody tr, tr"));
    const resultado = [];

    for (const tr of linhas) {
        if (tr.querySelector("th")) continue;

        // Regra da Guia 'Protocolos no Local': só interessam os processos SEM responsável (icon_capturar.svg)
        const iconeCapturar = tr.querySelector("img[src*='icon_capturar.svg']");
        if (exigirSemResponsavel && !iconeCapturar) continue;

        const textoLinha = tr.innerText || "";
        const matchProt = textoLinha.match(regexProtocolo);

        const iconeAcao = iconeCapturar || tr.querySelector("img[src*='icon_analisar.svg']");
        const titleIcone = iconeAcao ? (iconeAcao.getAttribute("title") || "") : "";
        const matchTitle = titleIcone.match(regexProtocolo);

        const protocoloFormatado = matchProt ? matchProt[0] : (matchTitle ? matchTitle[0] : null);
        if (!protocoloFormatado) continue;

        const celulas = Array.from(tr.querySelectorAll("td")).map(
            td => td.innerText.replace(/\\s+/g, " ").trim()
        );

        // Monta um dicionário pareando nome_da_coluna -> valor_da_celula
        const mapaColunas = {};
        cabecalhos.forEach((nomeCol, idx) => {
            if (nomeCol && idx < celulas.length) {
                mapaColunas[nomeCol] = celulas[idx];
            }
        });

        // Regra da Guia 'Minhas Pendências':
        // - Estado normal (icon_confirmar.svg presente e sem checkbox de assinar) -> GERAR_DESPACHO (resumo + pré-despacho)
        // - Diferente disso (checkbox de assinar ou ícone de pendência/?) -> ALERTA_ASSINATURA
        let tipoFluxo = "GERAR_DESPACHO";
        let statusAssinatura = "Normal (sem pendências de assinatura)";

        if (verificarAssinatura) {
            const iconeConfirmar = tr.querySelector("img[src*='icon_confirmar.svg']");
            const celulaAssinar = tr.querySelector("div[id$='_assinarFormatado']") || tr;
            const checkboxAssinar = celulaAssinar.querySelector("input[type='checkbox']:not([name='enclote'])");

            if (!iconeConfirmar || checkboxAssinar) {
                tipoFluxo = "ALERTA_ASSINATURA";
                if (checkboxAssinar) {
                    statusAssinatura = "Aguardando SUA assinatura em despacho";
                } else {
                    const outrosIcones = Array.from(tr.querySelectorAll("img")).filter(
                        img => !img.src.includes("icon_analisar") && !img.src.includes("icon_capturar") && !img.src.includes("icon_recusar")
                    );
                    const dicaIcone = outrosIcones
                        .map(img => img.getAttribute("data-bs-original-title") || img.getAttribute("aria-label") || img.getAttribute("alt") || img.getAttribute("title") || "")
                        .find(txt => txt.trim().length > 0);
                    statusAssinatura = dicaIcone || "Pendência de assinatura em aberto (ícone diferente de confirmado)";
                }
            }
        }

        resultado.push({
            protocolo: protocoloFormatado,
            protocolo_limpo: protocoloFormatado.replace(/\\D/g, ""),
            sem_responsavel: Boolean(iconeCapturar),
            tipo_fluxo: tipoFluxo,
            status_assinatura: statusAssinatura,
            interessado: mapaColunas["interessado"] || "",
            palavra_chave: mapaColunas["palavra-chave"] || "",
            local_atual: mapaColunas["local atual"] || mapaColunas["órgão de cadastro"] || "",
            data_envio: mapaColunas["data de envio"] || mapaColunas["enviado em"] || "",
            dias_no_local: mapaColunas["dias no local"] || "",
            prazo: mapaColunas["prazo"] || mapaColunas["prazo do processo"] || mapaColunas["prazo da pendência"] || "",
            finalidade: mapaColunas["finalidade"] || "",
            detalhamento: mapaColunas["detalhamento"] || mapaColunas["assunto"] || "",
        });
    }
    return resultado;
}
"""


class ProtocoloMonitor:
    def __init__(self, page):
        self.page = page
        self.pasta_pdfs = settings.PASTA_TEMP_PDFS
        os.makedirs(self.pasta_pdfs, exist_ok=True)
        logger.debug(f"[Init] ProtocoloMonitor inicializado (pasta_pdfs={self.pasta_pdfs}).")

    # =====================================================================
    # 1. OBSERVAÇÃO E LOGIN SEGURO (COFRE .ENV -> NAVEGADOR)
    # =====================================================================
    def observar_estado_pagina(self) -> str:
        """
        Inspeciona o HTML atual e devolve um Mapa Limpo dizendo em qual tela
        estamos (Login ou Painel Principal) e quais abas principais estão visíveis.
        """
        inicio = time.perf_counter()
        logger.debug(f"[Debug Entrada] observar_estado_pagina | URL inicial: {self.page.url}")
        try:
            url_atual = self.page.url
            if url_atual in ("about:blank", "") and not self.page.locator("body *").count():
                logger.debug(f"[Navegação] Página em branco detectada. Abrindo {settings.URL_PROTOCOLO}...")
                self.page.goto(settings.URL_PROTOCOLO, wait_until="domcontentloaded", timeout=60000)
                url_atual = self.page.url

            if settings.DEBUG_MODE:
                salvar_evidencia_debug(self.page, "observar_estado_pagina", salvar_html=False)

            if "centralautenticacao" in url_atual:
                logger.info("[Estado] Navegador na tela de Login (Central de Segurança PR).")
                return (
                    "TELA ATUAL: Central de Segurança PR (Deslogado).\n"
                    "Ação necessária: Acionar 'fazer_login_seguro' para autenticar."
                )

            resumo_abas = self.page.evaluate(
                """() => {
                    const pegarTextoAba = (seletor) => {
                        const el = document.querySelector(seletor);
                        if (!el) return "Não encontrada";
                        const ativa = el.classList.contains("active") ? " [ABA ATIVA]" : "";
                        return el.innerText.replace(/\\s+/g, " ").trim() + ativa;
                    };
                    return {
                        titulo: document.title,
                        aba_pendencias: pegarTextoAba("a[href='#div_pendencias'], a[data-bs-target='#div_pendencias']"),
                        aba_no_local: pegarTextoAba("a[href='#div_protocolos'], a[data-bs-target='#div_protocolos']")
                    };
                }"""
            )

            mapa = (
                f"TELA ATUAL: Painel Autenticado e-Protocolo ({resumo_abas.get('titulo')})\n"
                f"- Aba Minhas Pendências: {resumo_abas.get('aba_pendencias')}\n"
                f"- Aba Protocolos no Local: {resumo_abas.get('aba_no_local')}"
            )
            logger.debug(f"[Debug Saída] observar_estado_pagina concluído em {time.perf_counter() - inicio:.2f}s.")
            return mapa
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha em observar_estado_pagina: {e}")
            salvar_evidencia_debug(self.page, "erro_observar_pagina", salvar_html=True)
            raise

    def garantir_login(self) -> str:
        """
        Navega para a URL base e realiza a autenticação na Central de Segurança
        usando CPF e Senha do cofre (.env), sem nunca expor credenciais à IA.
        """
        inicio = time.perf_counter()
        logger.debug(f"[Debug Entrada] garantir_login | URL atual: {self.page.url}")
        try:
            if "spiweb" not in self.page.url and "centralautenticacao" not in self.page.url:
                logger.debug(f"[Login] Navegando para URL base: {settings.URL_PROTOCOLO}")
                self.page.goto(settings.URL_PROTOCOLO, wait_until="domcontentloaded", timeout=60000)

            if "identidadedigital.pr.gov.br/centralautenticacao" not in self.page.url:
                logger.info("[Login] Sessão já estava autenticada via cookies persistentes.")
                if settings.DEBUG_MODE:
                    salvar_evidencia_debug(self.page, "login_sessao_ativa", salvar_html=False)
                return "Sessão já estava autenticada no painel do e-Protocolo."

            if not settings.USUARIO_PROTOCOLO or not settings.SENHA_PROTOCOLO:
                raise ValueError("Credenciais USUARIO_PROTOCOLO ou SENHA_PROTOCOLO vazias no arquivo .env.")

            logger.info("[Login] Iniciando autenticação segura via Central de Segurança...")
            botao_central = self.page.locator("#btnCentral")
            if botao_central.is_visible():
                logger.debug("[Login] Clicando em #btnCentral...")
                botao_central.click()
            else:
                logger.debug("[Login] #btnCentral não visível diretamente; buscando seletor alternativo...")
                alternativo = self.page.locator("a, button, div[onclick]").filter(has_text="Central de Segurança").first
                alternativo.click()

            campo_cpf = self.page.locator("input[type='text'], input[id*='cpf']").first
            campo_senha = self.page.locator("input[type='password']").first
            campo_cpf.wait_for(state="visible", timeout=10000)

            if not campo_cpf.input_value():
                logger.debug("[Login] Preenchendo credenciais a partir do cofre seguro (.env)...")
                campo_cpf.fill(settings.USUARIO_PROTOCOLO)
                campo_senha.press_sequentially(settings.SENHA_PROTOCOLO, delay=50)
            else:
                logger.debug("[Login] Campos já estavam auto-preenchidos no perfil.")

            logger.debug("[Login] Clicando em #btn-central-acessar e aguardando redirecionamento p/ spiweb...")
            self.page.locator("#btn-central-acessar").click()
            self.page.wait_for_url("https://www.eprotocolo.pr.gov.br/spiweb**", timeout=25000)
            self.page.wait_for_timeout(1500)

            if settings.DEBUG_MODE:
                salvar_evidencia_debug(self.page, "pos_login_sucesso", salvar_html=False)

            logger.info(f"[Login] Painel autenticado carregado em {time.perf_counter() - inicio:.2f}s.")
            return "Login realizado com sucesso. Painel principal do e-Protocolo carregado."
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha crítica em garantir_login: {e}")
            salvar_evidencia_debug(self.page, "erro_login_falhou", salvar_html=True)
            raise

    # =====================================================================
    # 2. LEITURA DAS DUAS ABAS PRINCIPAIS (#div_pendencias e #div_protocolos)
    # =====================================================================
    def listar_minhas_pendencias(self) -> List[Dict[str, str]]:
        """
        Abre a aba 'Minhas Pendências' (#div_pendencias) e extrai todos os
        protocolos atribuídos diretamente ao usuário logado.
        """
        inicio = time.perf_counter()
        logger.debug(f"[Debug Entrada] listar_minhas_pendencias | URL: {self.page.url}")
        if "centralautenticacao" in self.page.url:
            raise RuntimeError("Sessão deslogada. Execute fazer_login_seguro antes de ler pendências.")

        try:
            logger.info("--- Lendo aba 'Minhas Pendências' (#div_pendencias) ---")
            aba_pendencias = self.page.locator("a[href='#div_pendencias'], a[data-bs-target='#div_pendencias']").first
            aba_pendencias.scroll_into_view_if_needed()
            aba_pendencias.click(force=True)
            self.page.wait_for_timeout(1500)

            if settings.DEBUG_MODE:
                salvar_evidencia_debug(self.page, "aba_minhas_pendencias", salvar_html=True)

            registros = self.page.evaluate(
                JS_EXTRAIR_TABELA_PROTOCOLOS,
                {
                    "seletorContainer": "#div_pendencias",
                    "seletorTabela": "#tabela_minhas_pendencias_protocolos",
                    "exigirSemResponsavel": False,
                    "verificarAssinatura": True,
                },
            )
            normais = sum(1 for r in registros if r.get("tipo_fluxo") == "GERAR_DESPACHO")
            alertas = len(registros) - normais
            logger.info(
                f"[Minhas Pendências] {len(registros)} protocolos ({normais} p/ despacho, {alertas} c/ alerta de assinatura) em {time.perf_counter() - inicio:.2f}s."
            )
            return registros
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha em listar_minhas_pendencias: {e}")
            salvar_evidencia_debug(self.page, "erro_aba_pendencias", salvar_html=True)
            raise

    def preparar_caixa_de_trabalho(self, setor_alvo: Optional[str] = None):
        """
        Abre a aba 'Protocolos no Local' (#div_protocolos), seleciona a subdivisão
        informada (ou SETOR_PROTOCOLO por padrão) em #codLocal e clica em Pesquisar (#botaoPesquisar).
        """
        inicio = time.perf_counter()
        alvo = (setor_alvo or settings.SETOR_PROTOCOLO).strip()
        logger.debug(f"[Debug Entrada] preparar_caixa_de_trabalho | Setor alvo: {alvo}")
        if "centralautenticacao" in self.page.url:
            raise RuntimeError("Sessão deslogada. Execute fazer_login_seguro antes de ler Protocolos no Local.")

        try:
            logger.info(f"--- Preparando aba 'Protocolos no Local' (#div_protocolos) para {alvo} ---")
            aba_local = self.page.locator("a[href='#div_protocolos'], a[data-bs-target='#div_protocolos']").first
            aba_local.scroll_into_view_if_needed()
            aba_local.click(force=True)
            self.page.wait_for_timeout(1000)

            select_local = self.page.locator("#codLocal")
            select_local.wait_for(state="attached", timeout=10000)

            valor_atual = select_local.input_value()
            opcoes_disponiveis = select_local.evaluate(
                "el => Array.from(el.options).map(o => ({value: o.value, text: o.text.trim()}))"
            )
            logger.debug(f"[Filtro Setor] Opções em #codLocal: {opcoes_disponiveis}")

            sigla_curta = alvo.split(" - ")[0].strip()

            opcao_escolhida = None
            for opt in opcoes_disponiveis:
                if opt["value"] == alvo or opt["text"] == alvo:
                    opcao_escolhida = opt["value"]
                    break
            if not opcao_escolhida:
                for opt in opcoes_disponiveis:
                    if sigla_curta and (sigla_curta in opt["text"] or sigla_curta in opt["value"]):
                        opcao_escolhida = opt["value"]
                        break

            if opcao_escolhida and valor_atual != opcao_escolhida:
                select_local.select_option(value=opcao_escolhida)
                logger.info(f"[Filtro Setor] Setor alterado em #codLocal para value='{opcao_escolhida}'.")
            elif opcao_escolhida:
                logger.debug(f"[Filtro Setor] Setor '{opcao_escolhida}' já estava selecionado.")
            else:
                logger.warning(
                    f"[Filtro Setor] Alvo '{alvo}' não encontrado em #codLocal. Mantendo valor atual '{valor_atual}'."
                )

            botao_pesquisar = self.page.locator("#botaoPesquisar")
            botao_pesquisar.wait_for(state="visible", timeout=10000)
            botao_pesquisar.click()

            self.page.wait_for_load_state("domcontentloaded")
            self.page.wait_for_timeout(2500)
            logger.debug(f"[Debug Saída] preparar_caixa_de_trabalho concluído em {time.perf_counter() - inicio:.2f}s.")
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha em preparar_caixa_de_trabalho: {e}")
            salvar_evidencia_debug(self.page, "erro_preparar_caixa_local", salvar_html=True)
            raise

    def listar_caixas_disponiveis(self) -> List[Dict[str, str]]:
        """
        Lê todas as caixas de setor disponíveis no seletor #codLocal da aba 'Protocolos no Local'.
        """
        logger.debug("[Debug Entrada] listar_caixas_disponiveis")
        aba_local = self.page.locator("a[href='#div_protocolos'], a[data-bs-target='#div_protocolos']").first
        aba_local.scroll_into_view_if_needed()
        aba_local.click(force=True)
        self.page.wait_for_timeout(1000)

        select_local = self.page.locator("#codLocal")
        select_local.wait_for(state="attached", timeout=10000)
        opcoes = select_local.evaluate(
            "el => Array.from(el.options).filter(o => o.value.trim() !== '').map(o => ({value: o.value.trim(), text: o.text.trim()}))"
        )
        logger.info(f"[Caixas Disponíveis] {len(opcoes)} caixas encontradas em #codLocal: {[o['value'] for o in opcoes]}")
        return opcoes

    def listar_todos_protocolos_caixa(self, setor_alvo: str) -> List[Dict[str, str]]:
        """
        Usado no Modo Aprendizado: seleciona a caixa informada e extrai TODOS os protocolos
        da tabela (com ou sem responsável), além da Palavra-Chave para deduplicação de assuntos.
        """
        inicio = time.perf_counter()
        logger.debug(f"[Debug Entrada] listar_todos_protocolos_caixa(setor={setor_alvo})")
        try:
            self.preparar_caixa_de_trabalho(setor_alvo=setor_alvo)
            if settings.DEBUG_MODE:
                salvar_evidencia_debug(self.page, f"aprendizado_caixa_{setor_alvo}", salvar_html=True)

            registros = self.page.evaluate(
                JS_EXTRAIR_TABELA_PROTOCOLOS,
                {
                    "seletorContainer": "#div_protocolos",
                    "seletorTabela": "#tabela_protocolos_local",
                    "exigirSemResponsavel": False,
                    "verificarAssinatura": False,
                },
            )
            # Anexa também a palavra-chave extraída se disponível no DOM
            for r in registros:
                r["caixa_setor"] = setor_alvo
            logger.info(
                f"[Aprendizado Caixa {setor_alvo}] {len(registros)} protocolos totais encontrados em {time.perf_counter() - inicio:.2f}s."
            )
            return registros
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha em listar_todos_protocolos_caixa({setor_alvo}): {e}")
            salvar_evidencia_debug(self.page, f"erro_aprendizado_{setor_alvo}", salvar_html=True)
            raise

    def listar_protocolos_no_local(self) -> List[Dict[str, str]]:
        """
        Filtra a caixa 'Protocolos no Local' pelo setor do usuário e extrai APENAS
        os protocolos sem responsável atribuído (que possuem o ícone icon_capturar.svg).
        """
        inicio = time.perf_counter()
        logger.debug("[Debug Entrada] listar_protocolos_no_local")
        try:
            self.preparar_caixa_de_trabalho()
            if settings.DEBUG_MODE:
                salvar_evidencia_debug(self.page, "aba_protocolos_no_local", salvar_html=True)

            registros = self.page.evaluate(
                JS_EXTRAIR_TABELA_PROTOCOLOS,
                {
                    "seletorContainer": "#div_protocolos",
                    "seletorTabela": "#tabela_protocolos_local",
                    "exigirSemResponsavel": True,
                    "verificarAssinatura": False,
                },
            )
            logger.info(
                f"[Protocolos no Local] {len(registros)} protocolos SEM responsável encontrados em {time.perf_counter() - inicio:.2f}s."
            )
            return registros
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha em listar_protocolos_no_local: {e}")
            salvar_evidencia_debug(self.page, "erro_aba_no_local", salvar_html=True)
            raise

    # =====================================================================
    # 3. DOWNLOAD EM ABA AUXILIAR + CORTE INTELIGENTE DO PDF (COMEÇO + FIM)
    # =====================================================================
    def analisar_protocolo_especifico(
        self,
        numero_protocolo: str,
        paginas_inicio: int = 2,
        paginas_fim: int = 4,
        apagar_pdf_apos: bool = False,
    ) -> Optional[str]:
        """
        Abre o protocolo em uma aba auxiliar temporária (preservando a tabela principal intacta),
        baixa o PDF completo via icon_download.svg e retorna o texto estratégico extraído.
        """
        inicio = time.perf_counter()
        numero_limpo = re.sub(r"\D", "", numero_protocolo)
        logger.debug(
            f"[Debug Entrada] analisar_protocolo_especifico(numero={numero_limpo}, apagar_apos={apagar_pdf_apos})"
        )

        url_direta = (
            "https://www.eprotocolo.pr.gov.br/spiweb/consultarProtocoloDigital.do"
            f"?action=pesquisar&origemChamada=abaProtocolo&numeroProtocolo={numero_limpo}"
        )

        aba_detalhe = self.page.context.new_page()
        caminho_arquivo = os.path.join(self.pasta_pdfs, f"protocolo_{numero_limpo}.pdf")

        try:
            logger.info(f"--- Abrindo Protocolo {numero_limpo} em aba auxiliar ---")
            aba_detalhe.goto(url_direta, wait_until="domcontentloaded", timeout=60000)
            aba_detalhe.wait_for_timeout(1500)

            botao_download = aba_detalhe.locator("img[src*='icon_download.svg']").first
            if not botao_download.is_visible():
                logger.error(f"[ERRO DEBUG] Ícone icon_download.svg não visível no protocolo {numero_limpo}.")
                salvar_evidencia_debug(aba_detalhe, f"erro_sem_download_{numero_limpo}", salvar_html=True)
                return None

            with aba_detalhe.expect_download(timeout=30000) as download_info:
                botao_download.click()

            download_info.value.save_as(caminho_arquivo)
            tamanho_kb = os.path.getsize(caminho_arquivo) / 1024
            logger.info(f"[OK] PDF baixado ({tamanho_kb:.1f} KB) em {time.perf_counter() - inicio:.2f}s -> {caminho_arquivo}")

        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha ao baixar PDF do protocolo {numero_limpo}: {e}")
            salvar_evidencia_debug(aba_detalhe, f"erro_download_{numero_limpo}", salvar_html=True)
            return None
        finally:
            aba_detalhe.close()
            logger.debug(f"[Aba Auxiliar] Fechada para o protocolo {numero_limpo}. Aba principal preservada.")

        texto = self.extrair_texto_pdf(
            caminho_arquivo,
            paginas_inicio=paginas_inicio,
            paginas_fim=paginas_fim,
        )
        if apagar_pdf_apos and os.path.exists(caminho_arquivo):
            try:
                os.remove(caminho_arquivo)
                logger.debug(f"[Limpeza] PDF temporário removido após leitura: {caminho_arquivo}")
            except Exception as e:
                logger.debug(f"[Limpeza] Não foi possível remover {caminho_arquivo}: {e}")
        return texto

    def extrair_texto_pdf(self, caminho_arquivo: str, paginas_inicio: int = 2, paginas_fim: int = 4) -> str:
        """
        Extrai o texto do PDF priorizando a abertura do processo (primeiras páginas)
        e os últimos despachos/encaminhamentos (últimas páginas) quando o documento é extenso.
        """
        inicio = time.perf_counter()
        logger.debug(f"[Debug Entrada] extrair_texto_pdf(arquivo={caminho_arquivo})")
        try:
            with pdfplumber.open(caminho_arquivo) as pdf:
                total = len(pdf.pages)
                if total == 0:
                    logger.warning(f"[PDF] Arquivo {caminho_arquivo} possui 0 páginas.")
                    return ""

                if total <= (paginas_inicio + paginas_fim):
                    partes = []
                    for idx, pagina in enumerate(pdf.pages, start=1):
                        txt = pagina.extract_text() or ""
                        if txt.strip():
                            partes.append(f"--- [Página {idx}/{total}] ---\n{txt}")
                    texto_final = "\n\n".join(partes)
                else:
                    partes = [f"[PROCESSO EXTENSO: {total} páginas totais. Exibindo abertura e últimos despachos]"]
                    for idx in range(paginas_inicio):
                        txt = pdf.pages[idx].extract_text() or ""
                        if txt.strip():
                            partes.append(f"--- [Abertura - Página {idx + 1}/{total}] ---\n{txt}")

                    partes.append(f"\n... [Páginas intermediárias {paginas_inicio + 1} a {total - paginas_fim} omitidas] ...\n")

                    for idx in range(total - paginas_fim, total):
                        txt = pdf.pages[idx].extract_text() or ""
                        if txt.strip():
                            partes.append(f"--- [Últimos Andamentos - Página {idx + 1}/{total}] ---\n{txt}")
                    texto_final = "\n\n".join(partes)

                if not texto_final.strip():
                    logger.warning(
                        f"[PDF Escaneado/Imagem] PDF {caminho_arquivo} ({total} págs) retornou texto vazio."
                    )

                logger.info(
                    f"[OK] Extração PDF concluída em {time.perf_counter() - inicio:.2f}s ({total} págs -> {len(texto_final)} chars)."
                )
                return texto_final
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha ao extrair texto do PDF {caminho_arquivo}: {e}")
            return ""
