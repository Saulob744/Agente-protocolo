import json
import re

ARQUIVO_ENTRADA = r"C:\Users\saulo.borges\Downloads\Agente-protocolo\templates\base_conhecimento.json"
ARQUIVO_SAIDA = r"C:\Users\saulo.borges\Downloads\Agente-protocolo\templates\base_conhecimento_limpa.json"

def anonimizar_texto(texto: str) -> str:
    if not texto:
        return ""
    # Mascara CPF (000.000.000-00), RG e e-mails
    texto = re.sub(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b", "[CPF]", texto)
    texto = re.sub(r"\b\d{1,2}\.\d{3}\.\d{3}-[\dXx]\b", "[RG]", texto)
    texto = re.sub(r"[\w\.-]+@[\w\.-]+\.\w+", "[EMAIL]", texto)
    return texto

def extrair_palavras_chave(tema: str, chave_antiga: str) -> list:
    # Junta tema + chave antiga e pega só palavras inteiras relevantes (ignora cortes curtos)
    texto = f"{tema} {chave_antiga}".lower()
    palavras = re.findall(r"[a-záàâãéèêíïóôõöúç]{4,}", texto)
    stopwords = {"para", "com", "pelo", "pela", "sobre", "referente", "solicitacao", "solicitação", "dados"}
    return sorted(list({p for p in palavras if p not in stopwords}))

with open(ARQUIVO_ENTRADA, "r", encoding="utf-8") as f:
    dados = json.load(f)

casos_limpos = []
for caso in dados.get("casos", []):
    padrao = anonimizar_texto(caso.get("padrao_resposta", ""))
    
    # Detecta se é meta-descrição ("3ª pessoa impessoal...") ou texto real de despacho
    eh_meta_descricao = any(
        termo in padrao.lower()
        for termo in ["3ª pessoa", "terceira pessoa", "o padrão de resposta", "pontos de resumo"]
    )

    casos_limpos.append({
        "protocolo_limpo": caso.get("protocolo_limpo", ""),
        "caixa_setor": caso.get("caixa_setor", ""),
        "tema": caso.get("tema", ""),
        "palavras_chave": extrair_palavras_chave(caso.get("tema", ""), caso.get("chave_assunto", "")),
        "gatilho_pedido": anonimizar_texto(caso.get("gatilho_pedido", "")),
        "tipo_decisao": caso.get("tipo_decisao", ""),
        "tem_texto_real": not eh_meta_descricao,
        "exemplo_despacho_real": "" if eh_meta_descricao else padrao,
    })

saida = {
    "atualizado_em": dados.get("atualizado_em", ""),
    "casos": casos_limpos,
}

with open(ARQUIVO_SAIDA, "w", encoding="utf-8") as f:
    json.dump(saida, f, ensure_ascii=False, indent=2)

reais = sum(1 for c in casos_limpos if c["tem_texto_real"])
print(f"Limpeza concluída! Total: {len(casos_limpos)} | Com texto real aproveitável: {reais}")