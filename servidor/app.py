"""Conversa com a IA sobre os chamados do GLPI (página interna) + API JSON para o bot do Google Chat."""
import hmac
import json
import logging
import secrets
import sys
import time
from datetime import timedelta
from urllib.parse import quote

from flask import (Flask, Response, g, jsonify, redirect, render_template, request, send_from_directory, session,
                   stream_with_context, url_for)

import avaliacoes
import classificacao
import config
import documentos
import glpi
import indice
import inventario
from embeddings import Embedder
from historico import Historico
from ia import Redator, referencia
from indice import Busca
from limpeza import cortar

cfg = config.carregar()
emb = Embedder(cfg)
busca = Busca()
redator = Redator(cfg)
registro_uso = Historico(cfg)
app = Flask(__name__)
log = logging.getLogger("app")

URL_GLPI = cfg["glpi"].get("url", "").rstrip("/")
QTD = cfg["busca"].getint("resultados", 5)
MINIMO = cfg["busca"].getfloat("similaridade_minima", 0.45)
# a IA recebe um corte mais baixo que a busca simples: ela mesma descarta o que não tiver relação
QTD_IA = cfg.getint("ia", "chamados_contexto", fallback=6)
MINIMO_IA = cfg.getfloat("ia", "similaridade_minima", fallback=0.35)

INVENTARIO = cfg.getboolean("inventario", "ativado", fallback=True)
MAX_INVENTARIO = cfg.getint("inventario", "itens_para_ia", fallback=30)

MAX_MENSAGENS = 40
MAX_CARACTERES = 4000

# senha da página de avaliações (aprovar respostas validadas). Vazia = qualquer um da rede pode revisar.
SENHA_REVISAO = cfg.get("avaliacoes", "senha_revisao", fallback="").strip()
# chave combinada com o plugin do GLPI (a mesma nos dois lados). Vazia = plugin desligado.
CHAVE_PLUGIN = cfg.get("plugin_glpi", "chave", fallback="").strip()
# sugestão de categoria e tipo no painel 💡 do plugin
SUGERIR_CATEGORIA = cfg.getboolean("plugin_glpi", "sugerir_categoria", fallback=True)


def _chave_sessao() -> str:
    arquivo = config.DADOS / "chave_sessao.txt"
    if not arquivo.exists():
        arquivo.write_text(secrets.token_hex(32), encoding="utf-8")
    return arquivo.read_text(encoding="utf-8").strip()


app.secret_key = _chave_sessao()
app.permanent_session_lifetime = timedelta(days=30)


def link(doc):
    if doc["tipo"] == "validada":
        return f"avaliacoes?f=validadas#a{doc['glpi_id']}"
    if doc["tipo"] == "documento":
        if doc["arquivo"].startswith("https://"):
            return doc["arquivo"]  # Google Drive: abre no Drive, com o login de quem clicou
        return "documentos/" + quote(doc["arquivo"])  # pasta local: servido por esta própria página
    pagina = "ticket" if doc["tipo"] == "chamado" else "knowbaseitem"
    return f"{URL_GLPI}/front/{pagina}.form.php?id={doc['glpi_id']}"


def pesquisar(texto: str, quantidade: int = QTD, minimo: float = MINIMO):
    vetor = emb.gerar([texto])[0]
    resultados = busca.buscar(texto, vetor, quantidade, minimo)
    for r in resultados:
        r["link"] = link(r)
    return resultados


def fontes(resultados):
    """Resumo dos chamados consultados, para mostrar abaixo da resposta."""
    return [{
        "referencia": referencia(r), "tipo": r["tipo"], "titulo": r["titulo"], "link": r["link"],
        "categoria": r["categoria"], "data": r["data"], "similaridade": round(r["similaridade"], 3),
        "palavras_chave": r["palavras_chave"], "sem_solucao": r["tipo"] == "chamado" and not r["solucao"],
        "problema": cortar(r["descricao"], 300), "solucao": cortar(r["solucao"] or r["acompanhamentos"], 700),
    } for r in resultados]


def consulta_da_conversa(historico: list[dict]) -> str:
    """O que buscar nos chamados: a mensagem atual + as 2 anteriores do técnico, para entender
    respostas curtas como "não resolveu" ou "e no Windows 11?"."""
    do_tecnico = [m["content"] for m in historico if m["role"] == "user"]
    return " ".join(reversed(do_tecnico[-3:]))[:600]


def sem_o_proprio(resultados, chamado_id, quantidade):
    return [r for r in resultados if not (r["tipo"] == "chamado" and r["glpi_id"] == chamado_id)][:quantidade]


def planejar(historico: list[dict], chamado: dict | None = None):
    """Decide de onde vem a resposta e devolve (modo, fontes, mensagens para a IA):
    - perguntas sobre o inventário (computadores, softwares, KBs, números de chamados) → consultas prontas
      ao GLPI (modo "inventario");
    - o resto → busca nos chamados, artigos, documentos e respostas validadas (modo "chamados").
    `chamado`: chamado aberto na tela do GLPI (chat do plugin), que entra como contexto."""
    if INVENTARIO and redator.ativada and inventario.parece_inventario(consulta_da_conversa(historico)):
        try:
            perguntas = [m["content"] for m in historico if m["role"] == "user"]
            chamadas = redator.escolher_ferramentas(historico, inventario.ferramentas_para(perguntas))
            chamadas = [(n, inventario.ajustar_argumentos(n, a, perguntas[-1] if perguntas else ""))
                        for n, a in chamadas]
        except Exception:  # noqa: BLE001 - se falhar, responde pelos chamados
            log.exception("Falha ao decidir se é pergunta de inventário")
            chamadas = []
        g.consultas = chamadas  # vai na resposta de /api/conversar/json (ajuda a testar)
        if chamadas:
            log.info("Inventário: %s", chamadas)
            inv = inventario.conectar(cfg)
            try:
                resultados = [(nome, args, inv.executar(nome, args)) for nome, args in chamadas]
            finally:
                inv.fechar()
            consultas = [(n, a, inventario.para_modelo(r, MAX_INVENTARIO, n, a)) for n, a, r in resultados]
            return ("inventario", inventario.fontes([r for _, _, r in resultados], URL_GLPI),
                    redator.mensagens_inventario(historico, consultas))
    if chamado:
        consulta = f"{chamado['titulo']} {consulta_da_conversa(historico)}"[:600]
        resultados = sem_o_proprio(pesquisar(consulta, QTD_IA + 1, MINIMO_IA), chamado["id"], QTD_IA)
        return "chamados", fontes(resultados), redator.mensagens_chamados(historico, resultados,
                                                                         glpi.chamado_em_texto(chamado))
    resultados = pesquisar(consulta_da_conversa(historico), QTD_IA, MINIMO_IA)
    return "chamados", fontes(resultados), redator.mensagens_chamados(historico, resultados)


# ---------- integração com o plugin do GLPI ----------
# O plugin repassa as chamadas do navegador do técnico, já conferindo no GLPI quem está logado e se ele
# pode ver o chamado. Pedidos que leem um chamado específico só são aceitos com a chave do plugin.

def do_plugin() -> bool:
    enviada = request.headers.get("X-IA-Chave", "")
    return bool(CHAVE_PLUGIN) and hmac.compare_digest(enviada.encode(), CHAVE_PLUGIN.encode())


def usuario_do_plugin() -> str:
    return request.headers.get("X-IA-Usuario", "")[:60] if do_plugin() else ""


def chamado_pedido(dados) -> dict | None:
    """Lê o chamado pedido pelo plugin. ValueError se o pedido não puder ler chamados."""
    valor = dados.get("chamado")
    if valor in (None, "", 0):
        return None
    if not do_plugin():
        raise PermissionError("Só o plugin do GLPI pode pedir dados de um chamado")
    try:
        chamado_id = int(valor)
    except (TypeError, ValueError):
        raise ValueError("'chamado' deve ser o número do chamado") from None
    conn = glpi.conectar(cfg)
    try:
        chamado = glpi.ler_chamado(conn, chamado_id)
    finally:
        conn.close()
    if not chamado:
        raise ValueError(f"Chamado {chamado_id} não encontrado")
    return chamado


# ---------- histórico de uso (logs\uso\uso-AAAA-MM.csv) ----------

@app.before_request
def _marcar_inicio():
    g.inicio = time.monotonic()


def quem_perguntou(api: bool = False) -> tuple[str, str]:
    """(origem, usuário): pelo plugin, o login do GLPI; senão, o IP de quem abriu a página."""
    login = usuario_do_plugin()
    if login:
        return "GLPI", login
    return ("API" if api else "Página"), request.remote_addr or ""


def registrar_uso(acao: str, pergunta: str, chamado=None, modo: str = "", fontes_=None, resposta: str = "",
                  erro: str = "", api: bool = False) -> None:
    origem, usuario = quem_perguntou(api)
    registro_uso.registrar(origem=origem, usuario=usuario, acao=acao, pergunta=pergunta, chamado=chamado, modo=modo,
                        fontes=fontes_, segundos=time.monotonic() - g.get("inicio", time.monotonic()),
                        resposta=resposta, erro=erro)


def ultima_pergunta(historico_conversa) -> str:
    if isinstance(historico_conversa, list):
        for m in reversed(historico_conversa):
            if isinstance(m, dict) and m.get("role") == "user":
                return str(m.get("content", ""))[:MAX_CARACTERES]
    return ""


def resposta_em_partes(cabecalho: dict, mensagens: list[dict], uso: dict | None = None) -> Response:
    """1ª linha = JSON (modo, fontes...); o resto = a resposta da IA, aos pedaços.
    `uso`: dados para o histórico de uso, gravado quando a resposta termina."""
    if uso is not None:
        origem, usuario = quem_perguntou()
        inicio = g.get("inicio", time.monotonic())

    def gerar():
        partes, erro = [], ""
        try:
            yield json.dumps(cabecalho, ensure_ascii=False) + "\n"
            if not redator.ativada:
                yield "A IA está desativada no config.ini. Veja abaixo os chamados encontrados."
                return
            try:
                for parte in redator.falar_em_partes(mensagens):
                    partes.append(parte)
                    yield parte
            except Exception as e:  # noqa: BLE001
                log.exception("Falha ao gerar resposta")
                erro = str(e)
                yield f"\n\n[Não foi possível gerar a resposta: {e}]"
        finally:
            # também quando o técnico fecha a janela no meio: grava o que saiu até ali
            if uso is not None:
                registro_uso.registrar(origem=origem, usuario=usuario, modo=cabecalho.get("modo", ""),
                                    fontes=cabecalho.get("fontes"), segundos=time.monotonic() - inicio,
                                    resposta="".join(partes), erro=erro, **uso)

    return Response(stream_with_context(gerar()), mimetype="text/plain; charset=utf-8",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def validar(historico) -> list[dict]:
    if not isinstance(historico, list) or not historico:
        raise ValueError("Envie 'mensagens' como uma lista não vazia")
    limpo = []
    for m in historico[-MAX_MENSAGENS:]:
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant") or not isinstance(m.get("content"), str):
            raise ValueError("Cada mensagem precisa de 'role' (user/assistant) e 'content' (texto)")
        limpo.append({"role": m["role"], "content": m["content"][:MAX_CARACTERES]})
    if limpo[-1]["role"] != "user" or not limpo[-1]["content"].strip():
        raise ValueError("A última mensagem precisa ser do técnico (role 'user')")
    return limpo


@app.get("/")
def pagina():
    return render_template("index.html", status=busca.status(), url_glpi=URL_GLPI,
                           inicial=request.args.get("q", "").strip())


@app.post("/api/conversar")
def api_conversar():
    """Recebe a conversa inteira e devolve, em stream: 1ª linha = JSON com os chamados consultados;
    o resto = a resposta da IA, aos pedaços."""
    dados = request.get_json(silent=True) or {}
    try:
        historico = validar(dados.get("mensagens"))
        modo, lista, mensagens = planejar(historico, chamado_pedido(dados))
    except PermissionError as e:
        return jsonify({"erro": str(e)}), 403
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        log.exception("Falha na busca")
        registrar_uso("chat", ultima_pergunta(dados.get("mensagens")), dados.get("chamado"), erro=str(e))
        return jsonify({"erro": f"Não foi possível buscar no GLPI: {e}"}), 500
    return resposta_em_partes({"modo": modo, "fontes": lista}, mensagens,
                              {"acao": "chat", "pergunta": ultima_pergunta(historico), "chamado": dados.get("chamado")})


@app.post("/api/sugestao")
def api_sugestao():
    """Sugestão de solução para um chamado (botão 💡 do plugin do GLPI). Mesmo formato de /api/conversar."""
    try:
        chamado = chamado_pedido(request.get_json(silent=True) or {})
        if not chamado:
            raise ValueError("Informe 'chamado'")
        partes = [chamado["titulo"], chamado["descricao"][:1500]] + chamado["acompanhamentos"][-2:]
        consulta = "\n".join(p for p in partes if p)
        resultados = sem_o_proprio(pesquisar(consulta, QTD_IA + 1, MINIMO_IA), chamado["id"], QTD_IA)
    except PermissionError as e:
        return jsonify({"erro": str(e)}), 403
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        log.exception("Falha na sugestão")
        registrar_uso("sugestao", "", (request.get_json(silent=True) or {}).get("chamado"), erro=str(e))
        return jsonify({"erro": f"Não foi possível buscar no GLPI: {e}"}), 500
    log.info("Sugestão para o chamado %d (%s)", chamado["id"], usuario_do_plugin() or "?")
    return resposta_em_partes(
        {"modo": "chamados", "chamado": {"id": chamado["id"], "titulo": chamado["titulo"]},
         "pergunta": f"Sugestão para o chamado #{chamado['id']}: {chamado['titulo']}", "fontes": fontes(resultados)},
        redator.mensagens_sugestao(glpi.chamado_em_texto(chamado), resultados),
        {"acao": "sugestao", "pergunta": f"Sugestão para o chamado: {chamado['titulo']}", "chamado": chamado["id"]})


@app.post("/api/categoria")
def api_categoria():
    """Sugestão de categoria e tipo para um chamado (painel 💡 do plugin). Só o plugin pode pedir.
    A IA só sugere: quem aplica é o plugin, no GLPI, com o login e as permissões do técnico."""
    if not SUGERIR_CATEGORIA:
        return jsonify({"sugerir": False, "motivo": "desativada no config.ini"})
    try:
        chamado = chamado_pedido(request.get_json(silent=True) or {})
        if not chamado:
            raise ValueError("Informe 'chamado'")
        consulta = f"{chamado['titulo']}. {chamado['descricao'][:1500]}"
        resultados = sem_o_proprio(pesquisar(consulta, 20), chamado["id"], 20)
        conn = glpi.conectar(cfg)
        try:
            resposta = classificacao.sugerir(conn, chamado["id"], resultados)
        finally:
            conn.close()
    except PermissionError as e:
        return jsonify({"erro": str(e)}), 403
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        log.exception("Falha na sugestão de categoria")
        return jsonify({"erro": f"Não foi possível sugerir a categoria: {e}"}), 500
    log.info("Categoria para o chamado %d (%s): %s", chamado["id"], usuario_do_plugin() or "?",
             f"{resposta['categoria']['nome']} / {resposta['tipo']['nome']} ({resposta['confianca']})"
             if resposta["sugerir"] else "sem sugestão")
    return jsonify(resposta)


@app.post("/api/conversar/json")
def api_conversar_json():
    """Mesma conversa, sem stream (para o bot do Google Chat)."""
    try:
        dados = request.get_json(silent=True) or {}
        historico = validar(dados.get("mensagens"))
        chamado = chamado_pedido(dados)
    except PermissionError as e:
        return jsonify({"erro": str(e)}), 403
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    modo, lista, mensagens = planejar(historico, chamado)
    resposta = redator.falar(mensagens)
    registrar_uso("chat", ultima_pergunta(historico), chamado and chamado["id"], modo, lista, resposta, api=True)
    return jsonify({"resposta": resposta, "modo": modo, "fontes": lista,
                    "consultas": [{"ferramenta": n, "argumentos": a} for n, a in g.get("consultas") or []]})


@app.get("/api/buscar")
def api_buscar():
    pergunta = request.args.get("q", "").strip()
    if not pergunta:
        return jsonify({"erro": "Informe o parâmetro q"}), 400
    n = min(request.args.get("n", QTD, type=int), 20)
    return jsonify({"pergunta": pergunta, "resultados": pesquisar(pergunta, n)})


@app.get("/api/responder")
def api_responder():
    """Pergunta avulsa, sem conversa."""
    pergunta = request.args.get("q", "").strip()
    if not pergunta:
        return jsonify({"erro": "Informe o parâmetro q"}), 400
    resultados = pesquisar(pergunta, QTD_IA, MINIMO_IA)
    lista, resposta = fontes(resultados), redator.responder(pergunta, resultados)
    registrar_uso("pergunta avulsa", pergunta[:MAX_CARACTERES], None, "chamados", lista, resposta, api=True)
    return jsonify({"pergunta": pergunta, "resposta": resposta, "fontes": lista})


# ---------- avaliações (👍/👎) e respostas validadas ----------

def _revisor() -> bool:
    return not SENHA_REVISAO or session.get("revisor") is True


@app.post("/api/avaliar")
def api_avaliar():
    """1º clique: grava a avaliação (devolve o id). Depois: troca o voto ou envia a correção pelo id."""
    dados = request.get_json(silent=True) or {}
    try:
        nota = dados.get("nota")
        correcao = dados.get("correcao")
        if dados.get("id"):
            if not avaliacoes.atualizar(int(dados["id"]), nota, correcao):
                return jsonify({"erro": "Esta avaliação já foi revisada e não pode mais ser alterada"}), 409
            return jsonify({"id": int(dados["id"])})
        conversa = validar_conversa_avaliada(dados.get("mensagens"))
        origem = (f"GLPI: {usuario_do_plugin()}" if usuario_do_plugin() else request.remote_addr) or ""
        id_ = avaliacoes.registrar(nota, conversa, dados.get("fontes") or [], dados.get("modo", "chamados"),
                                   correcao or "", origem)
        log.info("Avaliação %d: %s", id_, "👍" if nota == 1 else "👎")
        return jsonify({"id": id_})
    except (ValueError, TypeError) as e:
        return jsonify({"erro": str(e)}), 400


def validar_conversa_avaliada(historico) -> list[dict]:
    if not isinstance(historico, list) or len(historico) < 2 or not isinstance(historico[-1], dict) \
            or historico[-1].get("role") != "assistant":
        raise ValueError("Envie 'mensagens' terminando com a resposta avaliada")
    return validar(historico[:-1]) + [{"role": "assistant", "content": str(historico[-1].get("content", ""))
                                       [:MAX_CARACTERES * 2]}]


@app.route("/avaliacoes", methods=["GET", "POST"])
def pagina_avaliacoes():
    if request.method == "POST":  # login da revisão
        if SENHA_REVISAO and hmac.compare_digest(request.form.get("senha", "").encode(), SENHA_REVISAO.encode()):
            session["revisor"] = True
            session.permanent = True
            return redirect(url_for("pagina_avaliacoes", f=request.args.get("f", "revisar")))
        time.sleep(1)  # atrasa quem tenta adivinhar a senha
        return redirect(url_for("pagina_avaliacoes", f=request.args.get("f", "revisar"), senha="incorreta"))
    if not _revisor():
        return render_template("avaliacoes.html", entrar=True, senha_incorreta=request.args.get("senha") == "incorreta")
    filtro = request.args.get("f", "revisar")
    if filtro not in avaliacoes.FILTROS:
        filtro = "revisar"
    return render_template("avaliacoes.html", entrar=False, filtro=filtro, filtros=avaliacoes.FILTROS,
                           itens=avaliacoes.listar(filtro), numeros=avaliacoes.contagens(), url_glpi=URL_GLPI,
                           com_senha=bool(SENHA_REVISAO))


@app.post("/avaliacoes/sair")
def sair_avaliacoes():
    session.pop("revisor", None)
    return redirect(url_for("pagina"))


@app.post("/api/avaliacoes/<int:id_>/<acao>")
def api_revisar(id_, acao):
    if not _revisor():
        return jsonify({"erro": "Entre na página de avaliações com a senha de revisão"}), 403
    dados = request.get_json(silent=True) or {}
    try:
        if acao == "aprovar":
            doc = avaliacoes.aprovar(id_, dados.get("titulo", ""), dados.get("texto", ""))
            texto = glpi.texto_para_busca(doc)
            indice.publicar(doc, emb.modelo, texto, emb.gerar([texto])[0])
            log.info("Resposta validada nº %d publicada na busca", id_)
        elif acao == "arquivar":
            antes = avaliacoes.obter(id_)
            if not antes or not avaliacoes.arquivar(id_):
                return jsonify({"erro": "Avaliação não encontrada"}), 404
            if antes["situacao"] == "aprovada":
                indice.retirar(avaliacoes.chave(id_))
                log.info("Resposta validada nº %d tirada da busca", id_)
        else:
            return jsonify({"erro": "ação desconhecida"}), 404
    except ValueError as e:
        return jsonify({"erro": str(e)}), 400
    except Exception as e:  # noqa: BLE001
        log.exception("Falha ao revisar a avaliação %d", id_)
        return jsonify({"erro": f"Não foi possível concluir: {e}"}), 500
    return jsonify({"ok": True})


@app.get("/documentos/<path:caminho>")
def abrir_documento(caminho):
    """Abre o arquivo original de um documento citado (só arquivos de dentro da pasta de documentos)."""
    return send_from_directory(documentos.pasta(cfg), caminho)


@app.get("/saude")
def saude():
    return jsonify(busca.status())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(config.LOGS / "app.log", encoding="utf-8")])
    from waitress import serve
    host = cfg["servidor"].get("host", "0.0.0.0")
    porta = cfg["servidor"].getint("porta", 8090)
    log.info("Disponível em http://%s:%d", host, porta)
    # send_bytes=1: envia cada pedaço da resposta da IA assim que ele é gerado
    serve(app, host=host, port=porta, threads=6, send_bytes=1)
