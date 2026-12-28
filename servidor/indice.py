"""Índice local (SQLite + vetores) e busca híbrida: significado (vetores) + palavras-chave (FTS5)."""
import hashlib
import logging
import re
import sqlite3
import threading
import unicodedata
from datetime import datetime

import numpy as np

from config import DADOS

log = logging.getLogger(__name__)

CAMINHO = DADOS / "indice.sqlite"
CAMPOS = ("chave", "tipo", "glpi_id", "titulo", "categoria", "data", "descricao", "solucao", "acompanhamentos",
          "arquivo")

# palavras que não ajudam a diferenciar chamados
PALAVRAS_VAZIAS = set("""
a o as os um uma uns umas de do da dos das no na nos nas em para pra pro por pelo pela pelos pelas com sem
e ou que se ao aos como qual quais quando onde porque pois mas mais menos muito muita ja nao sim esta estao
estou ser foi sao tem ter tenho temos isso isto esse essa este esta meu minha seu sua nosso nossa voce eu ele
ela eles elas me te lhe nos vos fazer faz feito preciso precisa consigo consegue conseguir ajuda ajudar favor
problema problemas resolver resolvido resolucao solucao solucionar erro erros questao duvida
""".split())

# bm25: peso por coluna (chave, titulo, categoria, descricao, solucao, acompanhamentos)
PESOS_BM25 = "0, 3.0, 1.0, 1.5, 1.2, 0.6"
RRF_K = 60          # suavização da fusão de rankings
CANDIDATOS = 50     # quantos resultados de cada busca entram na fusão
PESO_TIPO = {"validada": 1.25, "base": 1.1, "documento": 1.1, "com_solucao": 1.0, "sem_solucao": 0.8}
# São ~19 mil chamados contra ~1 mil trechos de documentos: num assunto comum (ex.: ativação do Windows)
# dezenas de chamados parecidos ocupavam todas as vagas e o documento do processo nem entrava na lista.
# Documentos, artigos e validadas concorrem também entre si, e os melhores têm vaga garantida.
CANDIDATOS_REFERENCIA = 10  # melhores documentos/artigos/validadas que entram na fusão por significado
VAGAS_REFERENCIA = 2        # quantos deles têm lugar garantido no resultado (se passarem do corte)
# Só ganham essa ajuda os que estão quase tão parecidos quanto o melhor chamado. Sem isso, documentos do
# mesmo assunto mas sem relação com a pergunta (integrações, manuais, pacotes do ERP) entravam sempre.
MARGEM_REFERENCIA = 0.05


def abrir() -> sqlite3.Connection:
    conn = sqlite3.connect(CAMINHO, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        PRAGMA journal_mode = WAL;
        CREATE TABLE IF NOT EXISTS documentos (
            chave TEXT PRIMARY KEY, tipo TEXT, glpi_id INTEGER, titulo TEXT, categoria TEXT,
            data TEXT, descricao TEXT, solucao TEXT, acompanhamentos TEXT,
            hash TEXT, vetor BLOB, atualizado_em TEXT);
        CREATE TABLE IF NOT EXISTS meta (chave TEXT PRIMARY KEY, valor TEXT);
    """)
    colunas = {r["name"] for r in conn.execute("PRAGMA table_info(documentos)")}
    if "arquivo" not in colunas:  # índice criado por versão anterior
        conn.execute("ALTER TABLE documentos ADD COLUMN arquivo TEXT DEFAULT ''")
        conn.commit()
    return conn


def ler_meta(conn, chave, padrao=None):
    row = conn.execute("SELECT valor FROM meta WHERE chave = ?", (chave,)).fetchone()
    return row["valor"] if row else padrao


def gravar_meta(conn, chave, valor):
    conn.execute("INSERT OR REPLACE INTO meta (chave, valor) VALUES (?, ?)", (chave, str(valor)))


def hashes(conn) -> dict[str, str]:
    return {r["chave"]: r["hash"] for r in conn.execute("SELECT chave, hash FROM documentos")}


def salvar(conn, doc: dict, hash_: str, vetor: np.ndarray):
    valores = [doc.get(c, "") for c in CAMPOS] + [hash_, vetor.astype(np.float32).tobytes(), datetime.now().isoformat()]
    conn.execute(
        f"INSERT OR REPLACE INTO documentos ({', '.join(CAMPOS)}, hash, vetor, atualizado_em) "
        f"VALUES ({', '.join('?' * (len(CAMPOS) + 3))})",
        valores,
    )


def remover(conn, chaves):
    conn.executemany("DELETE FROM documentos WHERE chave = ?", [(c,) for c in chaves])


def assinatura(modelo: str, texto: str, doc: dict) -> str:
    """Hash do que vira vetor: se não mudou, o indexador não recalcula."""
    return hashlib.sha256((modelo + "\n" + texto + "\n" + doc["solucao"] + doc["acompanhamentos"])
                          .encode("utf-8")).hexdigest()


def publicar(doc: dict, modelo: str, texto: str, vetor: np.ndarray):
    """Coloca (ou atualiza) um documento no índice na hora, sem esperar a próxima indexação.
    Usado pelas respostas validadas na página de avaliações."""
    conn = abrir()
    try:
        salvar(conn, doc, assinatura(modelo, texto, doc), vetor)
        _palavras_de(conn, doc["chave"], doc)
        gravar_meta(conn, "versao_validadas", datetime.now().isoformat())
        conn.commit()
    finally:
        conn.close()


def retirar(chave: str):
    conn = abrir()
    try:
        remover(conn, [chave])
        _palavras_de(conn, chave, None)
        gravar_meta(conn, "versao_validadas", datetime.now().isoformat())
        conn.commit()
    finally:
        conn.close()


def _palavras_de(conn, chave: str, doc: dict | None):
    try:
        conn.execute("DELETE FROM palavras WHERE chave = ?", (chave,))
        if doc:
            conn.execute("INSERT INTO palavras (chave, titulo, categoria, descricao, solucao, acompanhamentos) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (chave, doc["titulo"], doc["categoria"], doc["descricao"],
                                                       doc["solucao"], doc["acompanhamentos"]))
    except sqlite3.OperationalError:
        pass  # sem índice de palavras ainda: entra na próxima indexação


def reconstruir_palavras(conn) -> bool:
    """Recria o índice de palavras-chave a partir da tabela de documentos (poucos segundos)."""
    conn.commit()
    try:
        conn.execute("BEGIN")
        conn.execute("DROP TABLE IF EXISTS palavras")
        conn.execute("""CREATE VIRTUAL TABLE palavras USING fts5(
            chave UNINDEXED, titulo, categoria, descricao, solucao, acompanhamentos,
            tokenize = 'unicode61 remove_diacritics 2')""")
        conn.execute("""INSERT INTO palavras (chave, titulo, categoria, descricao, solucao, acompanhamentos)
                        SELECT chave, titulo, categoria, descricao, solucao, acompanhamentos FROM documentos""")
        conn.commit()
        return True
    except sqlite3.OperationalError as e:
        conn.rollback()
        log.warning("Busca por palavras-chave indisponível (SQLite sem FTS5?): %s", e)
        return False


def consulta_palavras(pergunta: str) -> str:
    """Transforma a pergunta numa consulta FTS5: termos relevantes, com prefixo para pegar variações
    (etiqueta/etiquetas/etiquetadora, impressão/impressora)."""
    texto = unicodedata.normalize("NFKD", pergunta.lower())
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    termos = []
    for t in re.findall(r"[a-z0-9]+", texto):
        if t in PALAVRAS_VAZIAS or len(t) < 3:
            continue
        if any(ch.isdigit() for ch in t):
            termos.append(f'"{t}"')       # códigos de erro, modelos, patrimônios: exato
        elif len(t) < 6:
            termos.append(f'"{t}"*')
        else:
            termos.append(f'"{t[:max(5, len(t) - 2)]}"*')
    return " OR ".join(dict.fromkeys(termos))


def _peso(doc) -> float:
    if doc["tipo"] in ("validada", "base", "documento"):
        return PESO_TIPO[doc["tipo"]]
    return PESO_TIPO["com_solucao"] if doc["solucao"] else PESO_TIPO["sem_solucao"]


class Busca:
    """Mantém os vetores em memória e recarrega quando o indexador grava uma nova versão."""

    def __init__(self):
        self._lock = threading.Lock()
        self._versao = None
        self._indexacao = None
        self.docs: list[dict] = []
        self.posicao: dict[str, int] = {}
        self.matriz = np.zeros((0, 1), dtype=np.float32)
        self.referencias = np.zeros(0, dtype=np.int64)  # posições dos documentos/artigos/validadas

    def _recarregar_se_preciso(self):
        conn = abrir()
        try:
            indexacao = ler_meta(conn, "ultima_indexacao")
            versao = f"{indexacao}|{ler_meta(conn, 'versao_validadas')}"
            if versao == self._versao:
                return
            linhas = conn.execute(f"SELECT {', '.join(CAMPOS)}, vetor FROM documentos").fetchall()
        finally:
            conn.close()
        docs = [{c: r[c] for c in CAMPOS} for r in linhas]
        matriz = (np.vstack([np.frombuffer(r["vetor"], dtype=np.float32) for r in linhas])
                  if linhas else np.zeros((0, 1), dtype=np.float32))
        self.docs, self.matriz, self._versao, self._indexacao = docs, matriz, versao, indexacao
        self.posicao = {d["chave"]: i for i, d in enumerate(docs)}
        self.referencias = np.array([i for i, d in enumerate(docs) if d["tipo"] != "chamado"], dtype=np.int64)

    def _por_palavras(self, pergunta: str) -> list[int]:
        consulta = consulta_palavras(pergunta)
        if not consulta:
            return []
        conn = abrir()
        try:
            linhas = conn.execute(
                f"SELECT chave FROM palavras WHERE palavras MATCH ? ORDER BY bm25(palavras, {PESOS_BM25}) LIMIT ?",
                (consulta, CANDIDATOS)).fetchall()
        except sqlite3.OperationalError as e:
            log.warning("Busca por palavras-chave falhou, usando só significado: %s", e)
            return []
        finally:
            conn.close()
        return [self.posicao[r["chave"]] for r in linhas if r["chave"] in self.posicao]

    def status(self) -> dict:
        with self._lock:
            self._recarregar_se_preciso()
            por_tipo = {"chamado": 0, "base": 0, "documento": 0, "validada": 0}
            for d in self.docs:
                por_tipo[d["tipo"]] = por_tipo.get(d["tipo"], 0) + 1
            return {"documentos": len(self.docs), "chamados": por_tipo["chamado"], "artigos": por_tipo["base"],
                    "trechos_documentos": por_tipo["documento"], "validadas": por_tipo["validada"],
                    "arquivos": len({d["arquivo"] for d in self.docs if d["tipo"] == "documento"}),
                    "ultima_indexacao": self._indexacao}

    def buscar(self, pergunta: str, vetor: np.ndarray, quantidade: int, minimo: float) -> list[dict]:
        with self._lock:
            self._recarregar_se_preciso()
            if not self.docs:
                return []
            notas = self.matriz @ vetor
            por_significado = list(np.argsort(-notas)[:CANDIDATOS])
            por_palavras = self._por_palavras(pergunta)

            # fusão dos dois rankings (Reciprocal Rank Fusion)
            pontos: dict[int, float] = {}
            for rank, i in enumerate(por_significado):
                pontos[i] = pontos.get(i, 0) + 1 / (RRF_K + rank)
            rank_palavra = {i: rank for rank, i in enumerate(por_palavras)}
            for i, rank in rank_palavra.items():
                pontos[i] = pontos.get(i, 0) + 1 / (RRF_K + rank)
            # documentos/artigos/validadas também concorrem só entre eles: o melhor documento ganha os
            # mesmos pontos que o melhor chamado, em vez de ficar atrás de dezenas de chamados repetidos
            melhores_ref = []
            if len(self.referencias):
                notas_ref = notas[self.referencias]
                chamados_top = [i for i in por_significado if self.docs[i]["tipo"] == "chamado"]
                piso = notas[chamados_top[0]] - MARGEM_REFERENCIA if chamados_top else -1.0
                melhores_ref = [int(self.referencias[j]) for j in np.argsort(-notas_ref)[:CANDIDATOS_REFERENCIA]
                                if notas_ref[j] >= piso]
                for rank, i in enumerate(melhores_ref):
                    pontos[i] = max(pontos.get(i, 0), 1 / (RRF_K + rank) + (1 / (RRF_K + rank_palavra[i])
                                                                          if i in rank_palavra else 0))

            resultados = []
            for i, p in pontos.items():
                # entra se for parecido no significado OU estiver entre os 10 melhores por palavra-chave
                if notas[i] < minimo and rank_palavra.get(i, 99) >= 10:
                    continue
                doc = self.docs[i]
                resultados.append({**doc, "similaridade": float(notas[i]),
                                   "palavras_chave": i in rank_palavra,
                                   "pontuacao": p * _peso(doc)})
            resultados.sort(key=lambda r: -r["pontuacao"])
            escolhidos = resultados[:quantidade]
            # vaga garantida: os melhores documentos/artigos/validadas que passaram do corte entram no lugar
            # dos últimos chamados, só até completar VAGAS_REFERENCIA (os que já estão na lista contam)
            vagas = min(VAGAS_REFERENCIA, quantidade) - sum(r["tipo"] != "chamado" for r in escolhidos)
            garantidos = [r for r in resultados if r["tipo"] != "chamado"
                          and self.posicao[r["chave"]] in melhores_ref][:min(VAGAS_REFERENCIA, quantidade)]
            faltando = [r for r in garantidos if r not in escolhidos][:max(vagas, 0)]
            if faltando:
                chamados = [r for r in escolhidos if r["tipo"] == "chamado"]
                for r in faltando:
                    if not chamados:
                        break
                    escolhidos.remove(chamados.pop())
                    escolhidos.append(r)
                escolhidos.sort(key=lambda r: -r["pontuacao"])
            return escolhidos
