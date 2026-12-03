import asyncio
import requests
import json
import re
import os
from playwright.async_api import async_playwright

MODELO_OLLAMA = "llama3.1-8b" 

def perguntar_ao_ollama(pergunta, alternativas):
    print(f"🧠 Consultando o Ollama (modelo: {MODELO_OLLAMA})... (Isso pode demorar um pouco enquanto ele pensa)")
    
    prompt = f"""Você é um professor universitário e especialista em provas de concurso de TI (nível de Pós-Graduação).
Você precisa resolver a seguinte questão com precisão.

PERGUNTA:
{pergunta}

ALTERNATIVAS:
{alternativas}

INSTRUÇÕES:
1. Respire fundo e pense passo a passo.
2. Analise a pergunta e explique o conceito técnico envolvido.
3. Avalie brevemente as alternativas mostrando por que estão certas ou erradas.
4. Ao final do seu raciocínio, você DEVE pular uma linha e escrever EXATAMENTE no seguinte formato:
RESPOSTA FINAL: X
(Substitua X apenas pelo número da opção correta, ex: 1, 2, 3, 4 ou 5)
"""

    url = "http://localhost:11434/api/generate"
    payload = {
        "model": MODELO_OLLAMA,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": 0.2
        }
    }

    try:
        resposta = requests.post(url, json=payload, timeout=300)
        
        if resposta.status_code != 200:
            print(f"❌ Erro na API do Ollama (Status {resposta.status_code}): {resposta.text}")
            return None
            
        dados = resposta.json()
        texto_resposta = dados.get("response", "").strip()
        
        print(f"\n================ RACIOCÍNIO DA IA ================\n{texto_resposta}\n==================================================\n")
        
        match = re.search(r'RESPOSTA FINAL:\s*(\d)', texto_resposta, re.IGNORECASE)
        if match:
            numero_escolhido = int(match.group(1))
            print(f"✅ O Ollama escolheu a Opção {numero_escolhido}")
            return numero_escolhido
        else:
            print("⚠️ A IA não usou o formato 'RESPOSTA FINAL'. Tentando deduzir...")
            numeros = re.findall(r'\d+', texto_resposta)
            if numeros:
                num = int(numeros[-1])
                print(f"✅ A dedução escolheu a Opção {num}")
                return num
            else:
                print("❌ O Ollama não retornou um número válido.")
                return None
            
    except requests.exceptions.Timeout:
        print("❌ A IA demorou muito para responder (Timeout).")
        return None
    except Exception as e:
        print(f"❌ Erro ao comunicar com o Ollama: {e}")
        return None


async def rodar_agente():
    # Cria a pasta de auditoria se ela não existir
    pasta_auditoria = "auditoria_provas"
    os.makedirs(pasta_auditoria, exist_ok=True)
    numero_questao = 1

    async with async_playwright() as p:
        print("🔌 Conectando ao Chrome aberto na porta 9222...")
        try:
            browser = await p.chromium.connect_over_cdp("http://localhost:9222")
            context = browser.contexts[0]
            
            aba_correta = None
            for page in context.pages:
                try:
                    await page.wait_for_selector(".question__body__description", state="attached", timeout=3000)
                    aba_correta = page
                    break
                except:
                    continue
            
            if not aba_correta:
                print("❌ Não foi possível encontrar a questão em NENHUMA das abas.")
                await browser.close()
                return

            print(f"✅ Conectado à aba da prova: {await aba_correta.title()}")
            print("💡 DICA: DEIXE A JANELA EM SEGUNDO PLANO (Atrás de outras), MAS NÃO CLIQUE EM MINIMIZAR (-).")
            print("🛑 DICA 2: Para abortar a qualquer momento, aperte [Ctrl + C] neste terminal.\n")

            try:
                while True:
                    print(f"================ QUESTÃO {numero_questao} ================")
                    await aba_correta.wait_for_selector(".question__body__description", state="attached", timeout=15000)
                    pergunta = await aba_correta.locator(".question__body__description").inner_text()
                    print(f"📖 Lendo questão...")

                    opcoes = await aba_correta.locator(".question__body__options__option").all()
                    texto_alternativas = ""
                    for i, opcao in enumerate(opcoes):
                        texto = await opcao.locator(".question__body__options__option--item-text").inner_text()
                        texto_alternativas += f"Opção {i + 1}: {texto}\n"

                    opcao_escolhida = perguntar_ao_ollama(pergunta, texto_alternativas)

                    if opcao_escolhida and 1 <= opcao_escolhida <= len(opcoes):
                        print(f"🖱️ Clicando na Opção {opcao_escolhida}...")
                        
                        # O clique forçado (mouse virtual)
                        await opcoes[opcao_escolhida - 1].click(force=True)
                        
                        # Pausa para o site registrar o visual da bolinha marcada
                        await asyncio.sleep(1.5)
                        
                        # 📸 TIRA O PRINT DA TELA AQUI
                        caminho_print = f"{pasta_auditoria}/questao_{numero_questao}.png"
                        await aba_correta.screenshot(path=caminho_print)
                        print(f"📸 Print de auditoria salvo em: {caminho_print}")
                        
                        numero_questao += 1
                    else:
                        print("⚠️ O agente parou porque a IA falhou. Resolva ou altere o modelo.")
                        break

                    botao_proxima = aba_correta.locator(".btn-control-page", has_text="Próxima")
                    
                    if await botao_proxima.count() > 0 and not await botao_proxima.is_disabled():
                        print("⏩ Clicando em 'Próxima'...")
                        await botao_proxima.click(force=True)
                        print("⏳ Aguardando próxima questão carregar...")
                        await asyncio.sleep(3)
                    else:
                        print("🏁 Última questão alcançada (botão 'Próxima' está desabilitado).")
                        print("🔎 Procurando o botão 'Concluir'...")
                        
                        botao_concluir = aba_correta.locator("button", has_text=re.compile(r"Concluir|Finalizar", re.IGNORECASE)).first
                        
                        if await botao_concluir.count() > 0:
                            print("✅ Botão de Concluir encontrado! Clicando...")
                            await botao_concluir.click(force=True)
                            await asyncio.sleep(3)
                        else:
                            print("⚠️ Botão de Concluir não encontrado. Finalize manualmente.")
                        
                        break
            
            except KeyboardInterrupt:
                print("\n🛑 PARADA DE EMERGÊNCIA ACIONADA!")
                print("O usuário apertou Ctrl+C. Abortando a missão com segurança...")
                await browser.close()
                return

            await browser.close()
            print("👋 Agente finalizado com sucesso!")
            
        except Exception as e:
            print(f"❌ Erro fatal: {e}")

if __name__ == "__main__":
    asyncio.run(rodar_agente())
