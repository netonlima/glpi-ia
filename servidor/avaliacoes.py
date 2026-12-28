"""Avaliações (👍/👎) das respostas da IA, correções dos técnicos e respostas validadas pela equipe.

Fica num SQLite separado (dados/avaliacoes.sqlite), na própria máquina da IA. As respostas aprovadas
na página de avaliações entram no índice de busca como referências do tipo "validada"."""
import json
import sqlite3
from datetime import datetime, timedelta

from config import DADOS

CAMINHO = DADOS / "avaliacoes.sqlite"
LIMITE_TEXTO = 8000

# situação: pendente (👎 ainda não revisado) | ok (👍) | aprovada (virou resposta validada) | arquivada
FILTROS = {
    "revisar": ("A revisar", "situacao = 'pendente'"),
    "correcoes": ("Com correção", "correcao <> '' AND situacao IN ('pendente', 'ok')"),
    "positivas": ("👍", "nota = 1 AND situacao = 'ok'"),
    "validadas": ("Validadas", "situacao = 'aprovada'"),
    "arquivadas": ("Arquivadas", "situacao = 'arquivada'"),
    "todas": ("Todas", "1 = 1"),
}


def abrir() -> sqlite3.Connection:
    conn = sqlite3.connect(CAMINHO, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        PRAGMA journal_mode = WAL;
        CREATE TABLE IF NOT EXISTS avaliacoes (
            id INTEGER PRIMARY KEY AUTOINCREMENT, criado_em TEXT, atualizado_em TEXT, nota INTEGER,
            modo TEXT, pergunta TEXT, resposta TEXT, conversa TEXT, fontes TEXT, correcao TEXT DEFAULT '',
            situacao TEXT, titulo_validado TEXT DEFAULT '', texto_validado TEXT DEFAULT '', revisado_em TEXT,
            origem TEXT);
        CREATE INDEX IF NOT EXISTS ix_avaliacoes_situacao ON avaliacoes (situacao);
    """)
    return conn


def _agora() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _texto(valor, limite=LIMITE_TEXTO) -> str:
    return str(valor or "").strip()[:limite]


def registrar(nota: int, conversa: list[dict], fontes: list[dict], modo: str, correcao: str = "",
              origem: str = "") -> int:
    """Grava a avaliação da última resposta da conversa. `conversa` termina com a resposta da IA."""
    if nota not in (1, -1):
        raise ValueError("nota deve ser 1 (👍) ou -1 (👎)")
    if not conversa or conversa[-1].get("role") != "assistant":
        raise ValueError("a conversa precisa terminar com a resposta avaliada")
    pergunta = next((m["content"] for m in reversed(conversa) if m.get("role") == "user"), "")
    resumo_fontes = [{k: _texto(f.get(k), 300) for k in ("referencia", "tipo", "titulo", "link")}
                     for f in (fontes or [])[:30] if isinstance(f, dict)]
    conn = abrir()
    try:
        cur = conn.execute(
            "INSERT INTO avaliacoes (criado_em, atualizado_em, nota, modo, pergunta, resposta, conversa, fontes, "
            "correcao, situacao, origem) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (_agora(), _agora(), nota, "inventario" if modo == "inventario" else "chamados", _texto(pergunta),
             _texto(conversa[-1]["content"]), json.dumps(conversa[-12:], ensure_ascii=False),
             json.dumps(resumo_fontes, ensure_ascii=False), _texto(correcao),
             "ok" if nota == 1 else "pendente", _texto(origem, 60)))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def atualizar(id_: int, nota: int | None = None, correcao: str | None = None) -> bool:
    """Troca o voto ou acrescenta a correção (só enquanto a avaliação não foi revisada)."""
    conn = abrir()
    try:
        linha = conn.execute("SELECT situacao, nota FROM avaliacoes WHERE id = ?", (id_,)).fetchone()
        if not linha or linha["situacao"] not in ("pendente", "ok"):
            return False
        nota = linha["nota"] if nota not in (1, -1) else nota
        campos = {"nota": nota, "situacao": "ok" if nota == 1 else "pendente", "atualizado_em": _agora()}
        if correcao is not None:
            campos["correcao"] = _texto(correcao)
        conn.execute(f"UPDATE avaliacoes SET {', '.join(k + ' = ?' for k in campos)} WHERE id = ?",
                     [*campos.values(), id_])
        conn.commit()
        return True
    finally:
        conn.close()


def _linha(r) -> dict:
    d = dict(r)
    d["conversa"] = json.loads(d["conversa"] or "[]")
    d["fontes"] = json.loads(d["fontes"] or "[]")
    return d


def obter(id_: int) -> dict | None:
    conn = abrir()
    try:
        r = conn.execute("SELECT * FROM avaliacoes WHERE id = ?", (id_,)).fetchone()
        return _linha(r) if r else None
    finally:
        conn.close()


def listar(filtro: str = "revisar", limite: int = 200) -> list[dict]:
    condicao = FILTROS.get(filtro, FILTROS["revisar"])[1]
    conn = abrir()
    try:
        return [_linha(r) for r in conn.execute(
            f"SELECT * FROM avaliacoes WHERE {condicao} ORDER BY id DESC LIMIT ?", (limite,))]
    finally:
        conn.close()


def contagens() -> dict:
    conn = abrir()
    try:
        por_filtro = {k: conn.execute(f"SELECT COUNT(*) FROM avaliacoes WHERE {c}").fetchone()[0]
                      for k, (_, c) in FILTROS.items()}
        desde = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
        mes = conn.execute("SELECT SUM(nota = 1), SUM(nota = -1) FROM avaliacoes WHERE criado_em >= ?",
                           (desde,)).fetchone()
        inicio = (datetime.now() - timedelta(weeks=8)).strftime("%Y-%m-%d")
        semanas = []
        for r in conn.execute(
                "SELECT date(criado_em, '-6 days', 'weekday 1') AS semana, SUM(nota = 1) AS positivas, "
                "SUM(nota = -1) AS negativas FROM avaliacoes WHERE criado_em >= ? GROUP BY semana ORDER BY semana",
                (inicio,)):
            total = r["positivas"] + r["negativas"]
            semanas.append({"semana": r["semana"], "positivas": r["positivas"], "negativas": r["negativas"],
                            "acerto": round(100 * r["positivas"] / total) if total else None})
        positivas, negativas = mes[0] or 0, mes[1] or 0
        return {"por_filtro": por_filtro, "positivas_30d": positivas, "negativas_30d": negativas,
                "acerto_30d": round(100 * positivas / (positivas + negativas)) if positivas + negativas else None,
                "semanas": semanas}
    finally:
        conn.close()


def aprovar(id_: int, titulo: str, texto: str) -> dict:
    """Marca como resposta validada (ou edita uma já validada). Devolve o documento para o índice."""
    titulo, texto = _texto(titulo, 300), _texto(texto)
    if len(titulo) < 5 or len(texto) < 10:
        raise ValueError("Preencha a pergunta (título) e a resposta validada")
    conn = abrir()
    try:
        linha = conn.execute("SELECT modo FROM avaliacoes WHERE id = ?", (id_,)).fetchone()
        if not linha:
            raise ValueError("Avaliação não encontrada")
        if linha["modo"] == "inventario":
            raise ValueError("Respostas de inventário e números de chamados não viram referência: os dados mudam")
        conn.execute("UPDATE avaliacoes SET situacao = 'aprovada', titulo_validado = ?, texto_validado = ?, "
                     "revisado_em = ? WHERE id = ?", (titulo, texto, _agora(), id_))
        conn.commit()
    finally:
        conn.close()
    return documento(obter(id_))


def arquivar(id_: int) -> bool:
    """Revisada sem virar referência. Se estava validada, sai da busca."""
    conn = abrir()
    try:
        cur = conn.execute("UPDATE avaliacoes SET situacao = 'arquivada', revisado_em = ? WHERE id = ?",
                           (_agora(), id_))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def chave(id_: int) -> str:
    return f"validada:{id_}"


def documento(a: dict) -> dict:
    """Resposta validada no formato dos documentos do índice."""
    return {"chave": chave(a["id"]), "tipo": "validada", "glpi_id": a["id"], "titulo": a["titulo_validado"],
            "categoria": "Resposta validada pela equipe", "data": (a.get("revisado_em") or "")[:10],
            "descricao": a["titulo_validado"], "solucao": a["texto_validado"], "acompanhamentos": "",
            "arquivo": ""}


def validadas() -> list[dict]:
    """Todas as respostas validadas, para o indexar.py manter no índice."""
    if not CAMINHO.exists():
        return []
    return [documento(a) for a in listar("validadas", limite=100000)]
