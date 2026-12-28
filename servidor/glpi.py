"""Leitura dos chamados resolvidos e da base de conhecimento direto no MySQL do GLPI (somente leitura)."""
import logging
import re
from collections import defaultdict

import pymysql

from limpeza import cortar, limpar, remover_ruido, tem_conteudo

log = logging.getLogger(__name__)

# status do chamado no GLPI: 5 = solucionado, 6 = fechado
STATUS_RESOLVIDOS = (5, 6)
# status da solução: 4 = recusada (não serve como referência)
SOLUCAO_RECUSADA = 4


def conectar(cfg):
    m = cfg["mysql"]
    return pymysql.connect(
        host=m["host"],
        port=m.getint("porta", 3306),
        user=m["usuario"],
        password=m["senha"],
        database=m["banco"],
        charset="utf8mb4",
        cursorclass=pymysql.cursors.DictCursor,
        connect_timeout=10,
        read_timeout=600,
    )


def _filtro(cfg):
    data_inicial = cfg["glpi"].get("data_inicial", "").strip()
    if data_inicial:
        return " AND t.date >= %s", [data_inicial]
    return "", []


def buscar_chamados(conn, cfg) -> list[dict]:
    """Retorna os chamados resolvidos/fechados, já limpos e anonimizados."""
    filtro, params = _filtro(cfg)
    status = ",".join(str(s) for s in STATUS_RESOLVIDOS)
    base = f"FROM glpi_tickets t WHERE t.is_deleted = 0 AND t.status IN ({status}){filtro}"
    incluir_privados = cfg["glpi"].getboolean("incluir_privados", False)

    with conn.cursor() as cur:
        cur.execute(
            f"""SELECT t.id, t.name, t.content, t.date, t.solvedate, t.closedate,
                       c.completename AS categoria
                FROM glpi_tickets t
                LEFT JOIN glpi_itilcategories c ON c.id = t.itilcategories_id
                WHERE t.is_deleted = 0 AND t.status IN ({status}){filtro}
                ORDER BY t.id""",
            params,
        )
        chamados = cur.fetchall()

        cur.execute(
            f"""SELECT s.items_id, s.content, s.status
                FROM glpi_itilsolutions s
                WHERE s.itemtype = 'Ticket' AND s.items_id IN (SELECT t.id {base})
                ORDER BY s.date_creation, s.id""",
            params,
        )
        solucoes = defaultdict(list)
        for s in cur.fetchall():
            if s["status"] != SOLUCAO_RECUSADA:
                solucoes[s["items_id"]].append(s["content"])

        privado = "" if incluir_privados else " AND f.is_private = 0"
        cur.execute(
            f"""SELECT f.items_id, f.content
                FROM glpi_itilfollowups f
                WHERE f.itemtype = 'Ticket'{privado} AND f.items_id IN (SELECT t.id {base})
                ORDER BY f.date, f.id""",
            params,
        )
        acompanhamentos = defaultdict(list)
        for f in cur.fetchall():
            acompanhamentos[f["items_id"]].append(f["content"])

    docs = []
    for t in chamados:
        descricao = remover_ruido(limpar(t["content"]))
        solucao = "\n\n".join(x for x in (remover_ruido(limpar(c)) for c in solucoes.get(t["id"], [])) if x)
        if not tem_conteudo(solucao):
            solucao = ""  # "resolvido", "ok", "feito"...
        acomp = [x for x in (remover_ruido(limpar(c)) for c in acompanhamentos.get(t["id"], [])) if tem_conteudo(x, 15)]
        if not solucao and not tem_conteudo(" ".join(acomp), 40):
            continue  # nada a aprender com esse chamado
        data = t["solvedate"] or t["closedate"] or t["date"]
        docs.append({
            "chave": f"ticket:{t['id']}",
            "tipo": "chamado",
            "glpi_id": t["id"],
            "titulo": limpar(t["name"]) or f"Chamado {t['id']}",
            "categoria": t["categoria"] or "",
            "data": data.strftime("%Y-%m-%d") if data else "",
            "descricao": cortar(descricao, 4000),
            "solucao": cortar(solucao, 4000),
            "acompanhamentos": cortar("\n\n---\n\n".join(acomp[-5:]), 4000),
        })
    return docs


def buscar_base_conhecimento(conn) -> list[dict]:
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, name, answer, date_mod FROM glpi_knowbaseitems ORDER BY id")
            itens = cur.fetchall()
    except pymysql.MySQLError as e:
        log.warning("Base de conhecimento ignorada: %s", e)
        return []
    docs = []
    for k in itens:
        resposta = limpar(k["answer"])
        if not resposta:
            continue
        docs.append({
            "chave": f"kb:{k['id']}",
            "tipo": "base",
            "glpi_id": k["id"],
            "titulo": limpar(k["name"]) or f"Artigo {k['id']}",
            "categoria": "Base de conhecimento",
            "data": k["date_mod"].strftime("%Y-%m-%d") if k["date_mod"] else "",
            "descricao": "",
            "solucao": cortar(resposta, 4000),
            "acompanhamentos": "",
        })
    return docs


STATUS_NOME = {1: "Novo", 2: "Em atendimento (atribuído)", 3: "Em atendimento (planejado)", 4: "Pendente",
               5: "Solucionado", 6: "Fechado"}


def ler_chamado(conn, chamado_id: int) -> dict | None:
    """Um chamado com descrição e acompanhamentos (inclusive privados: quem pede é um técnico que já
    tem acesso ao chamado no GLPI), para a sugestão e para o chat aberto dentro do chamado."""
    with conn.cursor() as cur:
        cur.execute("""SELECT t.id, t.name, t.content, t.status, t.date, c.completename AS categoria
                       FROM glpi_tickets t LEFT JOIN glpi_itilcategories c ON c.id = t.itilcategories_id
                       WHERE t.id = %s AND t.is_deleted = 0""", [chamado_id])
        t = cur.fetchone()
        if not t:
            return None
        cur.execute("""SELECT f.content, f.date, f.is_private FROM glpi_itilfollowups f
                       WHERE f.itemtype = 'Ticket' AND f.items_id = %s ORDER BY f.date, f.id""", [chamado_id])
        acomp = [remover_ruido(limpar(f["content"])) for f in cur.fetchall()]
        cur.execute("""SELECT s.content FROM glpi_itilsolutions s WHERE s.itemtype = 'Ticket' AND s.items_id = %s
                       AND s.status <> %s ORDER BY s.date_creation, s.id""", [chamado_id, SOLUCAO_RECUSADA])
        solucoes = [remover_ruido(limpar(s["content"])) for s in cur.fetchall()]
    return {
        "id": t["id"],
        "titulo": limpar(t["name"]) or f"Chamado {t['id']}",
        "categoria": t["categoria"] or "",
        "status": STATUS_NOME.get(t["status"], str(t["status"])),
        "aberto_em": t["date"].strftime("%d/%m/%Y %H:%M") if t["date"] else "",
        "descricao": cortar(remover_ruido(limpar(t["content"])), 3000),
        "acompanhamentos": [cortar(a, 800) for a in acomp if a][-8:],
        "solucao": cortar("\n\n".join(s for s in solucoes if s), 1500),
    }


def chamado_em_texto(c: dict) -> str:
    linhas = [f"Chamado #{c['id']}: {c['titulo']}",
              f"Status: {c['status']} | Categoria: {c['categoria'] or 'sem categoria'} | Aberto em: {c['aberto_em']}",
              "Descrição: " + (c["descricao"] or "(vazia)")]
    if c["acompanhamentos"]:
        linhas.append("Acompanhamentos (do mais antigo ao mais recente):")
        linhas += [f"- {a}" for a in c["acompanhamentos"]]
    if c["solucao"]:
        linhas.append("Solução registrada: " + c["solucao"])
    return "\n".join(linhas)


_ITEM_FORMULARIO = re.compile(r"^\s*\d{1,2}\)\s*(?P<pergunta>[^:\n]{2,150}?)\s*:(?:\s*:)?\s*(?P<resposta>.*)$")
# perguntas cuja resposta é o problema escrito pela pessoa
_PERGUNTA_PROBLEMA = re.compile(r"^(descrev|descri|informe o problema|detalh|explique|outros|o que (aconteceu|ocorreu))",
                                re.IGNORECASE)
# respostas que não dizem nada sobre o problema (e dados pessoais, que não ajudam a achar chamados parecidos)
_PERGUNTA_IGNORAR = re.compile(r"anydesk|patrim|e-?mail|nome|telefone|ramal|celular|gestor|autoriza|data|anex|cpf|"
                               r"respons|período|periodo|vaga", re.IGNORECASE)
_RESPOSTA_VAZIA = {"", "nenhum documento anexado", "documento anexado", "sim", "não", "nao"}


def resumir_formulario(descricao: str) -> tuple[str, str] | None:
    """Chamados abertos por formulário têm muito texto fixo ("1) Selecione a empresa onde ocorre o
    incidente: : Empresa X ...") e o problema de verdade numa frase no fim. Para a busca por significado
    isso fazia todos os chamados do mesmo formulário parecerem iguais. Devolve (problema, contexto)
    só com as respostas, ou None se a descrição não for de formulário."""
    itens: list[list[str]] = []
    for linha in descricao.splitlines():
        m = _ITEM_FORMULARIO.match(linha)
        if m:
            itens.append([m["pergunta"], m["resposta"].strip()])
        elif itens and linha.strip():
            anterior = itens[-1]
            if linha.strip() not in anterior[1]:  # "Erro em Processo e Impeditivo" + "Processo e Impeditivo"
                anterior[1] = f"{anterior[1]}\n{linha.strip()}".strip()
    if len(itens) < 2:
        return None
    problema, contexto = [], []
    for pergunta, resposta in itens:
        if resposta.lower().strip(" .") in _RESPOSTA_VAZIA:
            continue
        if _PERGUNTA_PROBLEMA.search(pergunta) and len(resposta) > 25:
            problema.append(resposta)
        elif not _PERGUNTA_IGNORAR.search(pergunta):
            contexto.append(resposta.replace("\n", ", "))
    return "\n".join(problema), "; ".join(dict.fromkeys(contexto))


def texto_para_busca(doc: dict) -> str:
    """Texto que vira vetor: foca no PROBLEMA, que é o que a pergunta descreve.
    As palavras da solução continuam encontráveis pela busca por palavras-chave."""
    partes = [doc["titulo"]]
    if doc["categoria"]:
        partes.append(f"Categoria: {doc['categoria']}")
    problema = doc["descricao"]
    formulario = resumir_formulario(doc["descricao"]) if doc["tipo"] == "chamado" else None
    if formulario:
        problema, contexto = formulario
        partes.append(cortar(problema, 2000))
        if contexto:
            partes.append(cortar(f"Contexto: {contexto}", 300))
    elif doc["descricao"]:
        partes.append(cortar(doc["descricao"], 2000))
    if doc["tipo"] == "base" or len(problema) < 80:
        # artigo da base, ou descrição curta demais: usa o conteúdo para dar contexto
        partes.append(cortar(doc["solucao"] or doc["acompanhamentos"], 1200))
    return "\n".join(p for p in partes if p)
