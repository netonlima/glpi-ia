"""Confere se o MySQL do GLPI e o Ollama estão acessíveis antes de indexar."""
import time

import config
import documentos
import drive
import glpi
import inventario
from embeddings import Embedder
from ia import Redator

cfg = config.carregar()
ok = True

print("1) MySQL do GLPI...")
try:
    conn = glpi.conectar(cfg)
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) AS n FROM glpi_tickets WHERE is_deleted = 0")
        total = cur.fetchone()["n"]
        cur.execute("SELECT COUNT(*) AS n FROM glpi_tickets WHERE is_deleted = 0 AND status IN (5, 6)")
        resolvidos = cur.fetchone()["n"]
        cur.execute("SELECT COUNT(*) AS n FROM glpi_itilsolutions WHERE itemtype = 'Ticket'")
        solucoes = cur.fetchone()["n"]
        cur.execute("SELECT COUNT(*) AS n FROM glpi_knowbaseitems")
        artigos = cur.fetchone()["n"]
    conn.close()
    print(f"   OK: {total} chamados ({resolvidos} resolvidos/fechados), {solucoes} soluções, {artigos} artigos.")
except Exception as e:  # noqa: BLE001
    ok = False
    print(f"   FALHOU: {e}")

print("2) Ollama...")
emb = Embedder(cfg)
try:
    if not emb.modelo_instalado():
        ok = False
        print(f"   Ollama responde, mas o modelo '{emb.modelo}' não está instalado. Rode: ollama pull {emb.modelo}")
    else:
        v = emb.gerar(["teste de conexão"])
        print(f"   OK: modelo '{emb.modelo}' gerou um vetor de {v.shape[1]} dimensões.")
except Exception as e:  # noqa: BLE001
    ok = False
    print(f"   FALHOU: {e}  (o Ollama está instalado e aberto?)")

print("3) Modelo de texto (fase 2)...")
redator = Redator(cfg)
if not redator.ativada:
    print("   Desativado no config.ini ([ia] ativada = nao).")
else:
    try:
        if not redator.modelo_instalado():
            ok = False
            print(f"   O modelo '{redator.modelo}' não está instalado. Rode: ollama pull {redator.modelo}")
        else:
            inicio = time.time()
            resposta = redator.responder("Diga apenas: teste ok", [])
            print(f"   OK: '{redator.modelo}' respondeu em {time.time() - inicio:.0f} s: {resposta[:80]!r}")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"   FALHOU: {e}")

print("4) Pasta de documentos...")
raiz = documentos.pasta(cfg)
if not raiz.is_dir():
    print(f"   Pasta {raiz} não existe (opcional). Crie-a e coloque os documentos para que entrem na busca.")
else:
    arquivos = [p for p in raiz.rglob("*") if p.is_file() and not p.name.startswith(("~$", "."))]
    lidos = [p for p in arquivos if p.suffix.lower() in documentos.LEITORES]
    outros = [p for p in arquivos if p.suffix.lower() in documentos.NAO_SUPORTADOS]
    print(f"   {len(lidos)} arquivos serão lidos em {raiz}.")
    for p in outros:
        print(f"   Não suportado: {p.relative_to(raiz)} ({documentos.NAO_SUPORTADOS[p.suffix.lower()]})")

print("5) Google Drive...")
if not drive.ativado(cfg):
    print("   Desativado no config.ini ([drive] ativado = nao).")
else:
    email = drive.email_conta(cfg)
    try:
        servico = drive.conectar(cfg)
        print(f"   Conta de serviço: {email}")
        if not drive.pastas(cfg):
            ok = False
            print("   Nenhuma pasta em [drive] pastas.")
        for pasta_id in drive.pastas(cfg):
            try:
                nome, itens = drive.fonte(servico, pasta_id, set())
                lidos = [i for i, _ in itens if drive.extensao(i) in documentos.LEITORES]
                print(f"   OK: '{nome}': {len(itens)} arquivos, {len(lidos)} em formato que a IA lê.")
                for item, caminho in itens:
                    ext = drive.extensao(item)
                    if ext in documentos.NAO_SUPORTADOS:
                        print(f"      Não suportado: {'/'.join(caminho)}/{item['name']} ({documentos.NAO_SUPORTADOS[ext]})")
            except Exception as e:  # noqa: BLE001
                ok = False
                print(f"   FALHOU na pasta {pasta_id}: {drive._erro(e)}")
                print(f"      Compartilhe a pasta com {email or 'o e-mail da conta de serviço'} como Leitor.")
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"   FALHOU: {e}")

print("6) Inventário do GLPI...")
if not cfg.getboolean("inventario", "ativado", fallback=True):
    print("   Desativado no config.ini ([inventario] ativado = nao).")
else:
    try:
        inv = inventario.conectar(cfg)
        try:
            faltando = inventario.sem_permissao(inv.consultar)
            if faltando:
                ok = False
                print(f"   Sem permissão de leitura em: {', '.join(faltando)}")
                print("   Rode os comandos GRANT da seção 'Perguntas sobre o inventário' do docs/GUIA.md.")
            else:
                g = inv.contar_equipamentos("tipo_equipamento")
                n = inv.consultar("SELECT COUNT(*) AS n FROM glpi_users WHERE is_deleted = 0 AND is_active = 1", [])
                print("   OK: " + ", ".join(f"{x['quantidade']} {x['grupo']}" for x in g.get("grupos", []))
                      + f"; {n[0]['n']} usuários ativos.")
        finally:
            inv.fechar()
    except Exception as e:  # noqa: BLE001
        ok = False
        print(f"   FALHOU: {e}")

print("\nTudo certo." if ok else "\nCorrija os itens acima.")
