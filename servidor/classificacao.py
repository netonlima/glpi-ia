"""Sugestão de categoria e tipo (incidente/requisição) para um chamado, pela votação entre os chamados
parecidos já resolvidos pela equipe. Só lê o GLPI: quem aplica a sugestão é o plugin, com o login do técnico.

Como foi medido (teste com 182 chamados de um GLPI real): tipo certo em 86%; categoria exata em 70%, e 85%
quando a confiança é "alta". Com confiança baixa (7% de acerto) não sugere nada.
"""
from collections import defaultdict

VIZINHOS = 6                 # chamados parecidos que votam
PESO_TIPO_DIFERENTE = 0.5    # categoria que não vale para o tipo votado conta metade
TIPOS = {1: "Incidente", 2: "Requisição"}


def _categorias(conn) -> dict[int, dict]:
    with conn.cursor() as cur:
        cur.execute("SELECT id, completename, is_incident, is_request FROM glpi_itilcategories")
        return {c["id"]: c for c in cur.fetchall()}


def _dados_chamados(conn, ids: list[int]) -> dict[int, dict]:
    """Tipo e categoria (id) dos chamados. Só números: nada de texto."""
    if not ids:
        return {}
    marcas = ",".join(["%s"] * len(ids))
    with conn.cursor() as cur:
        cur.execute(f"SELECT id, type, itilcategories_id FROM glpi_tickets WHERE id IN ({marcas})", ids)
        return {c["id"]: c for c in cur.fetchall()}


def vale(categoria: dict, tipo: int) -> bool:
    return bool(categoria["is_incident"] if tipo == 1 else categoria["is_request"])


def ativa(categoria: dict) -> bool:
    return bool(categoria["is_incident"] or categoria["is_request"])


def confianca(concordancia: float, similaridade_media: float) -> str:
    if concordancia >= 0.7 and similaridade_media >= 0.6:
        return "alta"
    return "média" if concordancia >= 0.45 else "baixa"


def votar(vizinhos: list[tuple[int, float]], dados: dict[int, dict], categorias: dict[int, dict]) -> dict | None:
    """vizinhos: [(id do chamado, similaridade)], do mais para o menos parecido.
    Devolve {"categoria_id", "tipo", "confianca", "concordancia", "votos"} ou None."""
    votos_tipo = defaultdict(float)
    validos = []
    for cid, sim in vizinhos:
        d = dados.get(cid)
        if not d:
            continue
        if d["type"] in TIPOS:
            votos_tipo[d["type"]] += sim
        cat = categorias.get(d["itilcategories_id"] or 0)
        if cat and ativa(cat):
            validos.append((cat, sim))
    if not validos:
        return None
    tipo_votado = max(votos_tipo.items(), key=lambda kv: kv[1])[0] if votos_tipo else 1

    votos = defaultdict(float)
    for cat, sim in validos:
        votos[cat["id"]] += sim * (1.0 if vale(cat, tipo_votado) else PESO_TIPO_DIFERENTE)
    cat_id, peso = max(votos.items(), key=lambda kv: kv[1])
    cat = categorias[cat_id]
    # a categoria escolhida manda no tipo quando só vale para um deles
    if vale(cat, 1) and not vale(cat, 2):
        tipo = 1
    elif vale(cat, 2) and not vale(cat, 1):
        tipo = 2
    else:
        tipo = tipo_votado
    concordancia = peso / sum(votos.values())
    sim_media = sum(s for _, s in validos) / len(validos)
    ordem = sorted(votos.items(), key=lambda kv: -kv[1])[:3]
    return {"categoria_id": cat_id, "tipo": tipo, "confianca": confianca(concordancia, sim_media),
            "concordancia": round(concordancia, 3),
            "votos": [{"categoria": categorias[c]["completename"], "peso": round(p, 3)} for c, p in ordem]}


def sugerir(conn, chamado_id: int, resultados: list[dict]) -> dict:
    """resultados: saída da busca (já sem o próprio chamado). Devolve o que o plugin mostra."""
    vizinhos = [(r["glpi_id"], r["similaridade"]) for r in resultados if r["tipo"] == "chamado"][:VIZINHOS]
    dados = _dados_chamados(conn, [cid for cid, _ in vizinhos] + [chamado_id])
    categorias = _categorias(conn)
    voto = votar(vizinhos, dados, categorias)
    atual = dados.get(chamado_id) or {}
    resposta = {"sugerir": False,
                "atual": {"categoria_id": atual.get("itilcategories_id") or 0, "tipo": atual.get("type") or 0}}
    if not voto or voto["confianca"] == "baixa":
        resposta["motivo"] = "os chamados parecidos não concordam o bastante"
        return resposta
    resposta.update({
        "sugerir": True,
        "categoria": {"id": voto["categoria_id"], "nome": categorias[voto["categoria_id"]]["completename"]},
        "tipo": {"id": voto["tipo"], "nome": TIPOS[voto["tipo"]]},
        "confianca": voto["confianca"],
        "votos": voto["votos"],
        "igual": resposta["atual"]["categoria_id"] == voto["categoria_id"] and resposta["atual"]["tipo"] == voto["tipo"],
    })
    return resposta
