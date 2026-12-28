"""Mostra de quais pastas do Google Drive vêm os trechos indexados (lê só dados\\drive_cache.json).
Uso: .venv\\Scripts\\python.exe contar_drive.py [níveis de pasta, padrão 2]"""
import json
import sys
from collections import Counter
from pathlib import Path

niveis = int(sys.argv[1]) if len(sys.argv) > 1 else 2
cache = json.loads((Path(__file__).parent / "dados" / "drive_cache.json").read_text(encoding="utf-8-sig"))

por_pasta, arquivos_pasta, por_arquivo = Counter(), Counter(), Counter()
for entrada in cache.values():
    docs = entrada.get("docs", [])
    if not docs:
        continue
    partes = docs[0].get("categoria", "").split(" > ")[1:]  # tira o "Documento"
    pasta = " > ".join(partes[:niveis]) or "(raiz)"
    por_pasta[pasta] += len(docs)
    arquivos_pasta[pasta] += 1
    por_arquivo[f"{' > '.join(partes)} > {entrada.get('nome', '?')}"] += len(docs)

total = sum(por_pasta.values())
print(f"Total: {total} trechos de {sum(arquivos_pasta.values())} arquivos com texto\n")
print("TRECHOS  ARQUIVOS  PASTA")
for pasta, n in por_pasta.most_common(25):
    print(f"{n:8d}  {arquivos_pasta[pasta]:8d}  {pasta}")
print("\nOs 15 arquivos com mais trechos:")
for nome, n in por_arquivo.most_common(15):
    print(f"{n:8d}  {nome}")
