from langchain_community.llms import Ollama
from langchain.memory import ConversationBufferMemory
from langchain.prompts import (
    ChatPromptTemplate,
    MessagesPlaceholder,
    SystemMessagePromptTemplate,
    HumanMessagePromptTemplate,
)
from langchain.chains import LLMChain
from config.settings import settings
import os

def load_system_prompt() -> str:
    """Carrega o prompt do sistema a partir do arquivo markdown."""
    prompt_path = os.path.join(os.path.dirname(__file__), "system_prompt.md")
    with open(prompt_path, "r", encoding="utf-8") as f:
        return f.read()

def create_agent_brain():
    """
    Inicializa o cérebro do agente: LLM (Ollama), Memória de Curto Prazo e o System Prompt.
    """
    # 1. Instanciar o LLM (Ollama)
    # Aqui nos conectamos ao modelo local definido nas configurações
    llm = Ollama(
        base_url=settings.OLLAMA_BASE_URL,
        model=settings.OLLAMA_MODEL
    )

    # 2. Configurar a Memória de Curto Prazo
    # O ConversationBufferMemory armazena o histórico da conversa (os passos que o agente deu).
    # return_messages=True é importante para modelos de chat.
    memory = ConversationBufferMemory(memory_key="chat_history", return_messages=True)

    # 3. Construir o Prompt com a Identidade do Agente
    system_prompt_text = load_system_prompt()
    
    prompt = ChatPromptTemplate.from_messages([
        SystemMessagePromptTemplate.from_template(system_prompt_text),
        MessagesPlaceholder(variable_name="chat_history"), # Aqui entra a memória
        HumanMessagePromptTemplate.from_template("{input}") # Aqui entra a nova observação/comando
    ])

    # 4. Criar a Chain (Corrente) unindo LLM, Prompt e Memória
    # No futuro, usaremos um AgentExecutor em vez de um LLMChain simples para que ele use ferramentas.
    # Mas este é o alicerce fundamental.
    brain_chain = LLMChain(
        llm=llm,
        prompt=prompt,
        memory=memory,
        verbose=True # Para vermos o raciocínio no terminal
    )
    
    return brain_chain

if __name__ == "__main__":
    # Teste rápido do Cérebro
    print("Inicializando o Cérebro do Agente...")
    cerebro = create_agent_brain()
    
    print("\n[Usuário]: Inicie seu trabalho.")
    resposta_1 = cerebro.predict(input="Inicie seu trabalho. Qual o seu primeiro passo?")
    print(f"\n[Agente]: {resposta_1}")
    
    print("\n[Usuário]: O que você acabou de me dizer?")
    resposta_2 = cerebro.predict(input="O que você acabou de me dizer?")
    print(f"\n[Agente]: {resposta_2}")
