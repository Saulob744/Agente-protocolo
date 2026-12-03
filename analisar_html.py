import re

with open('gran_cursos_pagina.html', 'r', encoding='utf-8') as f:
    html = f.read()

# Procurar onde estão os botões de rádio (as alternativas A, B, C, D)
radios = [m.start() for m in re.finditer(r'type="radio"', html)]
print(f'Encontrados {len(radios)} radio buttons')

for i, r in enumerate(radios[:5]):
    print(f'\n--- Alternativa {i} ---')
    print(html[max(0, r-150):min(len(html), r+300)])

# Procurar botões (Responder, Avançar)
buttons = [m.start() for m in re.finditer(r'<button', html)]
print(f'\nEncontrados {len(buttons)} botoes')
for i, b in enumerate(buttons): 
    # Imprime o texto do botão para identificarmos qual é qual
    snippet = html[b:min(len(html), b+150)]
    print(f'Botao {i}: {snippet}')
