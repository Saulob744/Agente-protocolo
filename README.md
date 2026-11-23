# Agente de Triagem e Análise — e-Protocolo PR

Sistema modular em Python para automação segura de leitura, extração documental (PDF) e geração assistida de resumos executivos e minutas de despacho no sistema **e-Protocolo** do Estado do Paraná, utilizando processamento de Inteligência Artificial **100% local** via **Ollama**.

---

## 1. Por que o Projeto é Dividido em Vários Arquivos?

Em engenharia de software, aplica-se o princípio de **Separação de Responsabilidades**: cada pasta cuida de apenas um trabalho específico. Assim, se o layout do site do Governo mudar amanhã, altera-se apenas a camada `scraper/`, sem tocar no cérebro da IA (`agent/` ou `ai/`) nem nas configurações (`config/`).

```text
Agente-protocolo/
├── main.py                      # Ponto de entrada principal da aplicação
├── requirements.txt             # Lista de bibliotecas Python necessárias
├── config/
│   └── settings.py              # Leitura centralizada e segura das variáveis do .env
├── src/
│   ├── browser/
│   │   └── session.py           # Abre, configura e fecha o navegador Chromium (Playwright)
│   ├── scraper/
│   │   └── monitor.py           # Navega nas telas do e-Protocolo, baixa PDFs e extrai texto
│   ├── ai/
│   │   └── analyzer.py          # Analisa o texto bruto de um PDF no Ollama e salva o resumo
│   ├── agent/
│   │   ├── brain.py             # Motor autônomo (Loop de decisão + tradutor de Tools p/ Ollama)
│   │   ├── system_prompt.md     # Identidade, regras de segurança e limites do Agente
│   │   └── tools.py             # Ferramentas (ações) que o Cérebro pode acionar
│   └── utils/
│       └── logger.py            # Padronização de mensagens de log no terminal com data/hora
├── browser_profile/             # (Gerada automaticamente) Perfil persistente e cookies do navegador
├── temp_pdfs/                   # (Gerada automaticamente) PDFs baixados temporariamente para leitura
└── relatorios/                  # (Gerada automaticamente) Relatórios Markdown gerados pela IA
```

---

## 2. O Que Faz Cada Arquivo Detalhadamente

### Raiz e Configuração
* **`config/settings.py`**
  * **Função:** Lê automaticamente o arquivo local `.env` (via `pydantic-settings`) e disponibiliza o objeto `settings` para todo o projeto (`URL_PROTOCOLO`, `USUARIO_PROTOCOLO`, `SENHA_PROTOCOLO`, `SETOR_PROTOCOLO`, `HEADLESS`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_NUM_CTX`).
  * **Por que existe:** Evita espalhar senhas, URLs ou nomes de modelos fixos dentro do código-fonte.
* **`src/utils/logger.py`**
  * **Função:** Cria um registrador de eventos (`get_logger`) que imprime no terminal o horário exato, qual arquivo está falando e o nível da mensagem (`INFO`, `WARNING`, `ERROR`).

### Camada do Navegador e Extração Web
* **`src/browser/session.py`**
  * **Função:** Contém `get_browser_session()`, um gerenciador (`with ... as context:`) que abre o Chromium via Playwright salvando a sessão na pasta `browser_profile/` e aplicando flags anti-bloqueio (`--disable-blink-features=AutomationControlled`). Ao terminar (mesmo se der erro), garante o fechamento limpo do navegador no bloco `finally`.
* **`src/scraper/monitor.py`**
  * **Função:** Contém a classe `ProtocoloMonitor`, que recebe uma aba aberta (`page`) do navegador e sabe operar o HTML do e-Protocolo:
    1. `preparar_caixa_de_trabalho()`: Clica na aba *Protocolos no Local*, seleciona o setor (`#codLocal`) e clica em *Pesquisar* (`#botaoPesquisar`).
    2. `analisar_protocolo_especifico(numero_protocolo)`: Acessa a página de detalhes do protocolo, intercepta o clique no ícone de download (`icon_download.svg`) e salva o arquivo em `temp_pdfs/`.
    3. `extrair_texto_pdf(caminho_arquivo)`: Abre o PDF salvo com `pdfplumber` e extrai o texto de todas as páginas.

### Camada de Inteligência Artificial (Análise Documental)
* **`src/ai/analyzer.py`**
  * **Função:** Contém a classe `ProtocoloAIAnalyzer` com o método `gerar_resumo(numero_protocolo, texto_documento)`.
  * **Como opera:** Monta um prompt especializado em administração pública, envia o texto do PDF via HTTP `POST` para `http://localhost:11434/api/chat` (ignorando proxies externos via `ProxyHandler({})` para tráfego estritamente local) e grava o relatório final em `relatorios/resumo_<numero>.md`.

### Camada do Agente Autônomo (Tomada de Decisão)
* **`src/agent/system_prompt.md`**
  * **Função:** Arquivo de texto com as regras permanentes de conduta do agente (observar antes de agir, nunca inventar dados, acionar ferramentas nativas e respeitar privacidade).
* **`src/agent/brain.py`**
  * **Função:** Motor de orquestração autônoma em Python puro, dividido em 3 núcleos:
    1. `converter_funcao_em_tool(funcao)`: Usa `inspect` para transformar o nome, parâmetros e `docstring` de qualquer função Python em um esquema JSON compreensível pelo Ollama (sem expor o código interno da função).
    2. `consultar_ollama(historico, cardapio_tools)`: Envia o histórico da execução atual e as ferramentas disponíveis para o modelo local (`llama3.1-8b`) e recebe a decisão (`tool_calls` ou resposta final).
    3. `executar_loop_agente(...)` e `compactar_mapas_antigos(...)`: Executa o ciclo contínuo (*Observar → Decidir → Agir*), descartando mapas antigos da tela para manter o consumo de memória RAM baixo.
* **`src/agent/tools.py`**
  * **Função:** Define as funções de alto nível expostas como ferramentas para o cérebro (`listar_protocolos_pendentes`, `ler_conteudo_do_protocolo`). *(Em fase de evolução para conexão direta com sessão contínua e mapa limpo do HTML).*

### Orquestrador Principal
* **`main.py`**
  * **Função:** Ponto de partida atual do fluxo sequencial (`run_agent`): abre a sessão do navegador (`session.py`), autentica na Central de Segurança do PR caso a sessão tenha expirado (usando credenciais de `settings.py`), aciona `ProtocoloMonitor` (`monitor.py`) para extrair o PDF e entrega o texto ao `ProtocoloAIAnalyzer` (`analyzer.py`).

---

## 3. Como os Arquivos Conversam Entre Si (Mapa de Ligações)

```mermaid
flowchart TD
    ENV[".env (Credenciais e Configs)"] --> SET["config/settings.py"]
    
    subgraph Fluxo_Sequencial_Atual ["1. Fluxo Sequencial Funcional (main.py)"]
        MAIN["main.py"] --> SESS["src/browser/session.py (Abre Chromium)"]
        MAIN --> MON["src/scraper/monitor.py (Navega + Baixa PDF)"]
        MON --> PDF["pdfplumber (Extrai Texto do PDF)"]
        PDF --> ANA["src/ai/analyzer.py (Envia p/ Ollama)"]
        ANA --> REL["relatorios/resumo_X.md"]
    end

    subgraph Motor_Autonomo ["2. Motor Agêntico (src/agent/)"]
        PROMPT["src/agent/system_prompt.md"] --> BRAIN["src/agent/brain.py (Loop de Decisão)"]
        BRAIN <-->|"HTTP localhost:11434 (JSON tool_calls)"| OLLAMA["Ollama Local (llama3.1-8b)"]
        BRAIN -->|"Executa função escolhida"| TOOLS["src/agent/tools.py"]
        TOOLS -.->|"Próxima etapa de integração"| MON
    end

    SET --> MAIN
    SET --> SESS
    SET --> MON
    SET --> ANA
    SET --> BRAIN
```

### Status Atual da Integração
1. **Fluxo Sequencial (`main.py` → `session.py` → `monitor.py` → `analyzer.py`):** Já funcional de ponta a ponta para um protocolo específico.
2. **Motor Autônomo (`brain.py` + `system_prompt.md`):** Já funcional e validado com `llama3.1-8b` local usando chamadas nativas de ferramentas (`tool_calls`).
3. **Próxima Ponte a Conectar:** Unificar `tools.py` + `monitor.py` mantendo uma única sessão aberta do navegador e extraindo o mapa limpo da página para substituir o fluxo fixo do `main.py`.

---

## 4. Segurança e Privacidade da Arquitetura

* **Isolamento de Credenciais:** CPF e senha residem exclusivamente no arquivo local `.env` (ignorado pelo Git) e são lidos apenas pelo Python em `settings.py` no instante do preenchimento do formulário oficial (`identidadedigital.pr.gov.br`). As credenciais nunca são enviadas ao prompt do LLM.
* **Processamento 100% Local:** Toda inferência de IA ocorre em `http://localhost:11434` (Ollama na própria máquina), com bypass explícito de proxy (`ProxyHandler({})`), garantindo que documentos internos não trafeguem para servidores externos.

---

## 5. Como Executar o Projeto

### Pré-requisitos
1. **Ollama** em execução com o modelo `llama3.1-8b` disponível:
   ```powershell
   ollama list
   # Caso o servidor não esteja ativo em segundo plano:
   ollama serve
   ```
2. **Arquivo `.env`** configurado na raiz do projeto com as variáveis:
   ```ini
   URL_PROTOCOLO=https://www.eprotocolo.pr.gov.br/spiweb
   HEADLESS=False
   USUARIO_PROTOCOLO=seu_cpf
   SENHA_PROTOCOLO=sua_senha
   SETOR_PROTOCOLO=SESP/CTIC/SGD
   OLLAMA_BASE_URL=http://localhost:11434
   OLLAMA_MODEL=llama3.1-8b
   ```
3. **Ambiente Virtual Python** ativado com as dependências de `requirements.txt` (`playwright`, `pydantic-settings`, `python-dotenv`, `requests`, `pdfplumber`).

### Comandos de Execução

* **Testar apenas o Cérebro Autônomo e Ciclo de Decisão (Simulação rápida sem abrir navegador):**
  ```powershell
  python -m src.agent.brain
  ```

* **Executar o Fluxo Real no Navegador e-Protocolo (`main.py`):**
  ```powershell
  python main.py
  ```
