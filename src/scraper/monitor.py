import os
import re
import time
from typing import Dict, List, Optional
import pdfplumber
from config.settings import settings
from src.utils.logger import get_logger, salvar_evidencia_debug

logger = get_logger(__name__)

JS_EXTRAIR_TABELA_PROTOCOLOS = """
({ seletorContainer, seletorTabela, exigirSemResponsavel, verificarAssinatura }) => {
    const container = document.querySelector(seletorContainer);
    if (!container) return [];

    let tabela = seletorTabela ? container.querySelector(seletorTabela) : null;
    if (!tabela) {
        tabela = Array.from(container.querySelectorAll("table")).find(
            t => t.id !== "barra_paginacao" && t.querySelectorAll("tr").length > 1
        );
    }
    if (!tabela) return [];

    const cabecalhos = Array.from(tabela.querySelectorAll("thead th, tr:first-child th")).map(
        th => th.innerText.replace(/\\s+/g, " ").trim().toLowerCase()
    );

    const regexProtocolo = /\\b\\d{2}\\.\\d{3}\\.\\d{3}-\\d\\b/;
    const linhas = Array.from(tabela.querySelectorAll("tbody tr, tr"));
    const resultado = [];

    for (const tr of linhas) {
        if (tr.querySelector("th")) continue;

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

        const mapaColunas = {};
        cabecalhos.forEach((nomeCol, idx) => {
            if (nomeCol && idx < celulas.length) {
                mapaColunas[nomeCol] = celulas[idx];
            }
        });

        let tipoFluxo = "GERAR_DESPACHO";
        let statusAssinatura = "Normal (sem pendências de assinatura)";

        const celulaSituacao = tr.querySelector("div[id$='_situacaoFormatado']") || tr;
        const imgSituacao = celulaSituacao.querySelector("img");
        const situacaoDetalhada = imgSituacao
            ? (imgSituacao.getAttribute("data-bs-original-title") || imgSituacao.getAttribute("aria-label") || imgSituacao.getAttribute("alt") || imgSituacao.getAttribute("title") || "")
                .replace(/<br\\s*\\/?>/gi, " | ")
                .replace(/\\s+/g, " ")
                .trim()
            : "";

        const tdFinalidade = tr.querySelector("td[title]:not([title=''])");
        const finalidadeTitulo = tdFinalidade ? (tdFinalidade.getAttribute("title") || "").replace(/\\s+/g, " ").trim() : "";

        if (verificarAssinatura) {
            const iconeConfirmar = tr.querySelector("img[src*='icon_confirmar.svg']");
            const iconeAssinaturaOk = tr.querySelector("img[src*='icon_assinatura_realizada.svg']");
            const celulaAssinar = tr.querySelector("div[id$='_assinarFormatado']") || tr;
            const checkboxAssinar = celulaAssinar.querySelector("input[type='checkbox']:not([name='enclote'])");

            if (checkboxAssinar || (!iconeConfirmar && !iconeAssinaturaOk)) {
                tipoFluxo = "ALERTA_ASSINATURA";
                if (checkboxAssinar) {
                    statusAssinatura = "Aguardando SUA assinatura em despacho";
                } else {
                    statusAssinatura = situacaoDetalhada || "Pendência de assinatura em aberto (ícone diferente de confirmado)";
                }
            } else if (iconeAssinaturaOk) {
                statusAssinatura = situacaoDetalhada || "Assinatura realizada";
            } else if (situacaoDetalhada) {
                statusAssinatura = situacaoDetalhada;
            }
        }

        resultado.push({
            protocolo: protocoloFormatado,
            protocolo_limpo: protocoloFormatado.replace(/\\D/g, ""),
            sem_responsavel: Boolean(iconeCapturar),
            tipo_fluxo: tipoFluxo,
            status_assinatura: statusAssinatura,
            situacao_detalhada: situacaoDetalhada,
            finalidade_titulo: finalidadeTitulo,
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


def _normalizar_texto_setor(txt: str) -> str:
    return re.sub(r"[\s\-_/]+", " ", (txt or "").upper()).strip()


class ProtocoloMonitor:
    def __init__(self, page):
        self.page = page
        self.pasta_pdfs = settings.PASTA_TEMP_PDFS
        self.ultimo_andamentos_extraido = ""
        os.makedirs(self.pasta_pdfs, exist_ok=True)
        logger.debug(f"[Init] ProtocoloMonitor inicializado (pasta_pdfs={self.pasta_pdfs}).")

    def observar_estado_pagina(self) -> str:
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
                botao_central.click()
            else:
                alternativo = self.page.locator("a, button, div[onclick]").filter(has_text="Central de Segurança").first
                alternativo.click()

            campo_cpf = self.page.locator("input[type='text'], input[id*='cpf']").first
            campo_senha = self.page.locator("input[type='password']").first
            campo_cpf.wait_for(state="visible", timeout=10000)

            if not campo_cpf.input_value():
                campo_cpf.fill(settings.USUARIO_PROTOCOLO)
                campo_senha.press_sequentially(settings.SENHA_PROTOCOLO, delay=50)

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

    def listar_minhas_pendencias(self) -> List[Dict[str, str]]:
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

    def _selecionar_opcao_local(self, select_local, opcoes_disponiveis: List[Dict[str, str]], alvo: str) -> Optional[str]:
        """Localiza a opção mais compatível em #codLocal e força a atualização do select + widget visual (Select2/Bootstrap)."""
        alvo_norm = _normalizar_texto_setor(alvo)
        sigla_curta_norm = _normalizar_texto_setor(alvo.split(" - ")[0].strip())

        opcao_escolhida = None
        # 1. Match exato (value ou text)
        for opt in opcoes_disponiveis:
            if opt["value"].strip().upper() == alvo.upper() or opt["text"].strip().upper() == alvo.upper():
                opcao_escolhida = opt["value"]
                break

        # 2. Match normalizado exato (ex: "CTIC/DADOS" vs "CTIC - DADOS")
        if not opcao_escolhida:
            for opt in opcoes_disponiveis:
                if _normalizar_texto_setor(opt["text"]) == alvo_norm or _normalizar_texto_setor(opt["value"]) == alvo_norm:
                    opcao_escolhida = opt["value"]
                    break

        # 3. Match por sufixo/contenção (ex: "CTIC/DADOS" dentro de "SESP/CTIC/DADOS - Divisão de Dados")
        if not opcao_escolhida and sigla_curta_norm:
            for opt in opcoes_disponiveis:
                txt_norm = _normalizar_texto_setor(opt["text"])
                val_norm = _normalizar_texto_setor(opt["value"])
                if sigla_curta_norm in txt_norm or sigla_curta_norm in val_norm:
                    opcao_escolhida = opt["value"]
                    break

        if not opcao_escolhida:
            return None

        # Seleciona no <select> nativo (mesmo se oculto por Select2/Bootstrap-Select) e dispara eventos JS/jQuery
        select_local.select_option(value=opcao_escolhida, force=True)
        self.page.evaluate(
            """(val) => {
                const sel = document.querySelector("#codLocal");
                if (!sel) return;
                sel.value = val;
                sel.dispatchEvent(new Event("change", { bubbles: true }));
                sel.dispatchEvent(new Event("input", { bubbles: true }));
                if (window.jQuery) {
                    window.jQuery(sel).val(val).trigger("change");
                }
            }""",
            opcao_escolhida,
        )
        return opcao_escolhida

    def _aguardar_atualizacao_tabela_local(self, html_anterior: str):
        """Aguarda a requisição AJAX de #botaoPesquisar concluir e atualizar #tabela_protocolos_local."""
        self.page.wait_for_timeout(600)
        try:
            # Aguarda eventuais indicadores de carregamento (DataTables / BlockUI / Spinner) sumirem
            self.page.wait_for_function(
                """() => {
                    const proc = document.querySelector("#tabela_protocolos_local_processing, .dataTables_processing");
                    if (proc && getComputedStyle(proc).display !== "none" && getComputedStyle(proc).visibility !== "hidden") {
                        return false;
                    }
                    const block = document.querySelector(".blockUI, .loading-overlay, #loading");
                    if (block && getComputedStyle(block).display !== "none") {
                        return false;
                    }
                    return true;
                }""",
                timeout=12000,
            )
        except Exception:
            pass

        # Aguarda o corpo da tabela mudar em relação à consulta da caixa anterior (até 5s)
        if html_anterior:
            try:
                self.page.wait_for_function(
                    """(prev) => {
                        const tb = document.querySelector("#tabela_protocolos_local tbody");
                        return tb && tb.innerHTML !== prev;
                    }""",
                    arg=html_anterior,
                    timeout=5000,
                )
            except Exception:
                # Se a nova caixa tiver exatamente o mesmo conteúdo vazio, prossegue após timeout curto
                pass

        self.page.wait_for_timeout(1200)

    def preparar_caixa_de_trabalho(self, setor_alvo: Optional[str] = None):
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

            opcoes_disponiveis = select_local.evaluate(
                "el => Array.from(el.options).map(o => ({value: o.value, text: o.text.trim()}))"
            )
            logger.debug(f"[Filtro Setor] Opções em #codLocal: {opcoes_disponiveis}")

            html_tabela_antes = self.page.evaluate(
                "() => { const tb = document.querySelector('#tabela_protocolos_local tbody'); return tb ? tb.innerHTML : ''; }"
            )

            opcao_escolhida = self._selecionar_opcao_local(select_local, opcoes_disponiveis, alvo)

            if opcao_escolhida:
                valor_pos = select_local.input_value()
                logger.info(f"[Filtro Setor] Setor selecionado em #codLocal: value='{opcao_escolhida}' (confirmado='{valor_pos}').")
            else:
                valor_atual = select_local.input_value()
                logger.warning(
                    f"[Filtro Setor] Alvo '{alvo}' não encontrado em #codLocal ({[o['text'] for o in opcoes_disponiveis]}). Mantendo '{valor_atual}'."
                )

            botao_pesquisar = self.page.locator("#botaoPesquisar")
            botao_pesquisar.wait_for(state="visible", timeout=10000)
            botao_pesquisar.scroll_into_view_if_needed()
            botao_pesquisar.click()

            self._aguardar_atualizacao_tabela_local(html_tabela_antes)
            logger.debug(f"[Debug Saída] preparar_caixa_de_trabalho({alvo}) concluído em {time.perf_counter() - inicio:.2f}s.")
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha em preparar_caixa_de_trabalho({alvo}): {e}")
            salvar_evidencia_debug(self.page, "erro_preparar_caixa_local", salvar_html=True)
            raise

    def listar_caixas_disponiveis(self) -> List[Dict[str, str]]:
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

    def listar_protocolos_no_local(self, setor_alvo: Optional[str] = None) -> List[Dict[str, str]]:
        inicio = time.perf_counter()
        alvo_log = setor_alvo or settings.SETOR_PROTOCOLO
        logger.debug(f"[Debug Entrada] listar_protocolos_no_local(setor_alvo={alvo_log})")
        try:
            self.preparar_caixa_de_trabalho(setor_alvo=setor_alvo)
            if settings.DEBUG_MODE:
                nome_ev = re.sub(r"[^A-Za-z0-9_-]", "_", str(alvo_log))
                salvar_evidencia_debug(self.page, f"aba_protocolos_no_local_{nome_ev}", salvar_html=True)

            registros = self.page.evaluate(
                JS_EXTRAIR_TABELA_PROTOCOLOS,
                {
                    "seletorContainer": "#div_protocolos",
                    "seletorTabela": "#tabela_protocolos_local",
                    "exigirSemResponsavel": True,
                    "verificarAssinatura": False,
                },
            )
            for r in registros:
                r["caixa_origem"] = alvo_log
            logger.info(
                f"[Protocolos no Local - {alvo_log}] {len(registros)} protocolos SEM responsável encontrados em {time.perf_counter() - inicio:.2f}s."
            )
            return registros
        except Exception as e:
            logger.exception(f"[ERRO DEBUG] Falha em listar_protocolos_no_local({alvo_log}): {e}")
            salvar_evidencia_debug(self.page, "erro_aba_no_local", salvar_html=True)
            raise

    def _extrair_andamentos_aba(self, aba_detalhe) -> str:
        try:
            tabela = aba_detalhe.locator("#tabelaAndamentos")
            if not tabela.is_visible():
                gatilho = aba_detalhe.locator("h2:has(label:text-is('Andamentos')), label:text-is('Andamentos')").first
                gatilho.wait_for(state="visible", timeout=3000)
                gatilho.scroll_into_view_if_needed()
                gatilho.click()
                tabela.wait_for(state="visible", timeout=5000)

            linhas = aba_detalhe.evaluate(
                """() => {
                    const tabela = document.querySelector("#tabelaAndamentos");
                    if (!tabela) return [];

                    const pegar = (tr, sufixo) => {
                        const el = tr.querySelector(`div[id$='${sufixo}']`);
                        return el ? el.innerText.replace(/\\s+/g, " ").trim() : "";
                    };

                    return Array.from(tabela.querySelectorAll("tr"))
                        .filter(tr => !tr.querySelector("th"))
                        .map(tr => {
                            const seq = pegar(tr, "_sequencia");
                            const data = pegar(tr, "_dataHoraFormatada");
                            const de = pegar(tr, "_localDe");
                            const para = pegar(tr, "_localPara");
                            const motivo = pegar(tr, "_motivo");
                            const por = pegar(tr, "_atualizadoPorDescricao");
                            if (!de && !para) return "";
                            return `#${seq} [${data}] ${de} -> ${para} | ${motivo}${por ? " | " + por : ""}`;
                        })
                        .filter(Boolean);
                }"""
            )
            if not linhas:
                return ""

            completo = "\n".join(linhas)[:4000]
            logger.debug(f"[Andamentos] {len(linhas)} movimentações extraídas de #tabelaAndamentos ({len(completo)} chars).")
            return completo
        except Exception as e:
            logger.debug(f"[Andamentos] Não foi possível extrair #tabelaAndamentos: {e}")
            return ""

    def analisar_protocolo_especifico(
        self,
        numero_protocolo: str,
        paginas_inicio: int = 3,
        paginas_fim: int = 7,
        apagar_pdf_apos: bool = False,
    ) -> Optional[str]:
        inicio = time.perf_counter()
        numero_limpo = re.sub(r"\D", "", numero_protocolo)
        self.ultimo_andamentos_extraido = ""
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
            self.ultimo_andamentos_extraido = self._extrair_andamentos_aba(aba_detalhe)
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

    def extrair_texto_pdf(self, caminho_arquivo: str, paginas_inicio: int = 3, paginas_fim: int = 7) -> str:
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