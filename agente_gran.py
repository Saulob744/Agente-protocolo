import asyncio
from playwright.async_api import async_playwright

async def conectar_e_ler():
    async with async_playwright() as p:
        print("🔌 Conectando ao Chrome aberto na porta 9222...")
        try:
            browser = await p.chromium.connect_over_cdp("http://localhost:9222")
            context = browser.contexts[0]
            
            print(f"🔍 Foram encontradas {len(context.pages)} abas/janelas abertas.")
            
            aba_correta = None
            
            # Varre todas as abas abertas procurando pela questão
            for page in context.pages:
                titulo = await page.title()
                print(f"👀 Verificando aba: {titulo}")
                try:
                    # Tenta achar o elemento da pergunta nesta aba (espera no máximo 3 segundos por aba)
                    await page.wait_for_selector(".question__body__description", timeout=3000)
                    aba_correta = page
                    print("✅ Achei a aba com a questão!\n")
                    break # Interrompe a busca, já achamos!
                except:
                    print("   -> A questão não está nesta aba.")
                    continue
            
            if not aba_correta:
                print("\n❌ Não foi possível encontrar a questão em NENHUMA das abas.")
                print("Por favor, certifique-se de que a questão já está 100% carregada e visível na tela.")
                await browser.close()
                return

            # Extrai os dados da aba correta
            print("🎯 Extraindo texto...\n")
            
            pergunta = await aba_correta.locator(".question__body__description").inner_text()
            print("================ PERGUNTA ================")
            print(pergunta)
            print("==========================================\n")

            print("================ ALTERNATIVAS ================")
            opcoes = await aba_correta.locator(".question__body__options__option").all()
            for i, opcao in enumerate(opcoes):
                texto_opcao = await opcao.locator(".question__body__options__option--item-text").inner_text()
                print(f"Opção {i + 1}: {texto_opcao}")
            print("==========================================\n")

            await browser.close()
            
        except Exception as e:
            print(f"❌ Erro ao conectar ou ler a página: {e}")

if __name__ == "__main__":
    asyncio.run(conectar_e_ler())
