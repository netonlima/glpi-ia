"""Lê os chamados resolvidos do GLPI e atualiza o índice local.

Uso:  python indexar.py            (incremental: só processa o que mudou)
      python indexar.py --tudo     (refaz o índice inteiro)
"""
import logging
import sys
import time
from datetime import datetime

import avaliacoes
import config
import documentos
import drive
import glpi
import indice
from embeddings import Embedder

LOTE = 16


def configurar_log():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(config.LOGS / "indexar.log", encoding="utf-8")],
    )


def main():
    configurar_log()
    log = logging.getLogger("indexar")
    cfg = config.carregar()
    emb = Embedder(cfg)
    inicio = time.time()

    log.info("Lendo chamados do GLPI...")
    conn_glpi = glpi.conectar(cfg)
    try:
        docs = glpi.buscar_chamados(conn_glpi, cfg) + glpi.buscar_base_conhecimento(conn_glpi)
    finally:
        conn_glpi.close()
    log.info("%d chamados e artigos aproveitáveis encontrados.", len(docs))
    docs += documentos.ler_pasta(cfg)
    docs += drive.ler(cfg)
    validadas = avaliacoes.validadas()
    if validadas:
        log.info("%d respostas validadas pela equipe.", len(validadas))
    docs += validadas

    conn = indice.abrir()
    try:
        if "--tudo" in sys.argv or indice.ler_meta(conn, "modelo") != emb.modelo:
            log.info("Recriando o índice do zero (modelo: %s).", emb.modelo)
            conn.execute("DELETE FROM documentos")
            indice.gravar_meta(conn, "modelo", emb.modelo)
            conn.commit()

        existentes = indice.hashes(conn)
        pendentes = []
        for d in docs:
            texto = glpi.texto_para_busca(d)
            h = indice.assinatura(emb.modelo, texto, d)
            if existentes.get(d["chave"]) != h:
                pendentes.append((d, texto, h))

        sumiram = set(existentes) - {d["chave"] for d in docs}
        if sumiram:
            indice.remover(conn, sumiram)
            log.info("%d documentos removidos (reabertos, excluídos ou fora do filtro).", len(sumiram))

        log.info("%d documentos novos ou alterados para processar.", len(pendentes))
        for i in range(0, len(pendentes), LOTE):
            lote = pendentes[i:i + LOTE]
            vetores = emb.gerar([t for _, t, _ in lote])
            for (d, _, h), v in zip(lote, vetores):
                indice.salvar(conn, d, h, v)
            conn.commit()
            feitos = min(i + LOTE, len(pendentes))
            if feitos % (LOTE * 10) == 0 or feitos == len(pendentes):
                log.info("  %d/%d processados", feitos, len(pendentes))

        if indice.reconstruir_palavras(conn):
            log.info("Índice de palavras-chave atualizado.")
        indice.gravar_meta(conn, "ultima_indexacao", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        conn.commit()
        total = conn.execute("SELECT COUNT(*) FROM documentos").fetchone()[0]
    finally:
        conn.close()
    log.info("Concluído: %d documentos no índice, em %.0f s.", total, time.time() - inicio)


if __name__ == "__main__":
    main()
