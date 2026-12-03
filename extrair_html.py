import asyncio
from playwright.async_api import async_playwright

async def main():
    async with async_playwright() as p:
        print("Iniciando navegador...")
        browser = await p.chromium.launch_persistent_context(
            user_data_dir="./browser_profile",
            headless=False
        )
        
        pages = browser.pages
        if len(pages) > 0:
            page = pages[0]
        else:
            page = await browser.new_page()
            
        await page.goto("https://www.grancursosonline.com.br/")
        
        print("\n" + "="*50)
        print("NAVEGADOR ABERTO!")
        print("1. Vá até a página onde está a AVALIAÇÃO/QUESTÃO.")
        print("2. (Se abrir em uma nova aba, não tem problema).")
        print("3. Quando a questão estiver 100% carregada na tela, volte aqui e aperte ENTER.")
        print("="*50 + "\n")
        
        input("Pressione ENTER aqui quando a questão estiver na tela...")
        
        print("Capturando HTML, aguarde...")
        await asyncio.sleep(2) # Espera a página acalmar
        
        # Pega a última aba que foi aberta (caso tenha aberto a prova numa nova aba)
        todas_as_abas = browser.pages
        aba_ativa = todas_as_abas[-1]
        
        try:
            # Tenta garantir que não há carregamento em andamento
            await aba_ativa.wait_for_load_state("domcontentloaded", timeout=3000)
        except:
            pass # Ignora se demorar e tenta pegar mesmo assim
            
        html_content = await aba_ativa.content()
        
        with open("gran_cursos_pagina.html", "w", encoding="utf-8") as f:
            f.write(html_content)
            
        print(f"HTML salvo com sucesso! (Salvamos o HTML da última aba aberta, total de abas: {len(todas_as_abas)})")
        
        await browser.close()

if __name__ == "__main__":
    asyncio.run(main())
