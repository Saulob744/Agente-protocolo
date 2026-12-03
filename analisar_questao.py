import re
from bs4 import BeautifulSoup

with open('questao.html', 'r', encoding='utf-8') as f:
    html = f.read()

try:
    soup = BeautifulSoup(html, 'html.parser')
    print("Tags mais comuns no HTML:")
    from collections import Counter
    tags = [tag.name for tag in soup.find_all()]
    print(Counter(tags).most_common(10))
    
    # Buscando possiveis classes de alternativas ou questoes
    print("\nProcurando por classes que parecem alternativas:")
    for tag in soup.find_all(class_=re.compile(r'alt|quest|opt|item|radio|btn|button', re.I)):
        classes = tag.get('class', [])
        print(f"Tag: {tag.name}, Classes: {classes}, Texto: {tag.get_text(strip=True)[:50]}")
except Exception as e:
    print("BeautifulSoup falhou, tentando regex.")
    
    # Procura por padroes como "(A)", "a)", etc
    for m in re.finditer(r'([A-E]\)|\([A-E]\))', html):
        idx = m.start()
        print(f'\n--- Encontrado padrao de alternativa ---')
        print(html[max(0, idx-50) : min(len(html), idx+150)])
