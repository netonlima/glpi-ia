"""Lê documentos de processos de uma pasta (PDF, Word, Excel, CSV, TXT) e divide em trechos para o índice."""
import csv
import io
import logging
import re
from datetime import datetime
from pathlib import Path

from config import BASE
from limpeza import anonimizar, remover_senhas

log = logging.getLogger(__name__)
# PDFs com estrutura um pouco fora do padrão geram dezenas de "Ignoring wrong pointing object" por
# arquivo: o texto é lido normalmente, o aviso só enchia o log
logging.getLogger("pypdf").setLevel(logging.ERROR)


def texto_valido(texto: str) -> str:
    """Alguns PDFs devolvem caracteres "quebrados" (metade de um emoji ou símbolo). Eles não podem ser
    gravados em UTF-8 e derrubavam a indexação inteira; viram "�"."""
    return texto.encode("utf-16", "surrogatepass").decode("utf-16", "replace")

TAMANHO = 1200          # caracteres por trecho
SOBREPOSICAO = 200      # repete o fim do trecho anterior (se curto) para não cortar o assunto no meio
MAX_LINHAS_PLANILHA = 3000
NAO_SUPORTADOS = {
    ".doc": "salve como .docx ou PDF",
    ".xls": "salve como .xlsx",
    ".gdoc": "no Google Docs, use Arquivo > Fazer download > .docx ou PDF",
    ".gsheet": "no Google Sheets, use Arquivo > Fazer download > .xlsx",
    ".pptx": "salve como PDF",
    ".ppt": "salve como PDF",
}


# ---------- extração de texto: cada função recebe um caminho OU os bytes do arquivo (Google Drive)
# ---------- e devolve [(seção, texto), ...]

def _abrir(fonte):
    return io.BytesIO(fonte) if isinstance(fonte, bytes) else str(fonte)


def _pdf(fonte):
    from pypdf import PdfReader
    leitor = PdfReader(_abrir(fonte))
    return [(f"p. {i}", pagina.extract_text() or "") for i, pagina in enumerate(leitor.pages, 1)]


def _docx(fonte):
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    documento = Document(_abrir(fonte))
    blocos, secao, linhas = [], None, []
    for elemento in documento.element.body.iterchildren():
        if elemento.tag.endswith("}p"):
            p = Paragraph(elemento, documento)
            texto = p.text.strip()
            estilo = (p.style.name or "").lower() if p.style is not None else ""
            if texto and estilo.startswith(("heading", "título", "titulo", "title")):
                if linhas:
                    blocos.append((secao, "\n".join(linhas)))
                secao, linhas = texto[:80], [texto]
            elif texto:
                linhas.append(texto)
        elif elemento.tag.endswith("}tbl"):
            for linha in Table(elemento, documento).rows:
                celulas = [c.text.strip() for c in linha.cells]
                celulas = [c for i, c in enumerate(celulas) if c and c not in celulas[:i]]  # células mescladas
                if celulas:
                    linhas.append(" | ".join(celulas))
    if linhas:
        blocos.append((secao, "\n".join(linhas)))
    if not blocos:
        # manuais feitos em modelo com caixas de texto ou "controles de conteúdo": o texto fica fora dos
        # parágrafos normais e a leitura acima não acha nada. Pega o texto de todos os parágrafos.
        from docx.oxml.ns import qn
        textos = []
        for p in documento.element.body.iter(qn("w:p")):
            if any(str(a.tag).endswith("}Fallback") for a in p.iterancestors()):
                continue  # o Word guarda cada caixa de texto 2 vezes; a cópia "Fallback" é repetida
            # só o texto do próprio parágrafo, não o das caixas de texto que estão dentro dele
            texto = "".join(t.text or "" for t in p.iter(qn("w:t"))
                            if next(t.iterancestors(qn("w:p")), None) is p).strip()
            if texto and (not textos or textos[-1] != texto):
                textos.append(texto)
        if textos:
            blocos.append((None, "\n".join(textos)))
    return blocos


def _linhas_tabela(linhas):
    """Transforma linhas de planilha em texto 'Coluna: valor | Coluna: valor'."""
    linhas = [[("" if v is None else str(v).strip()) for v in linha] for linha in linhas]
    linhas = [l for l in linhas if any(l)]
    if not linhas:
        return ""
    cabecalho, saida = linhas[0], []
    for linha in linhas[1:MAX_LINHAS_PLANILHA + 1]:
        pares = [f"{cabecalho[i] or f'Coluna {i + 1}'}: {v}" if i < len(cabecalho) else v
                 for i, v in enumerate(linha) if v]
        saida.append(" | ".join(pares))
    if len(linhas) > MAX_LINHAS_PLANILHA + 1:
        log.warning("Planilha grande: só as primeiras %d linhas foram lidas.", MAX_LINHAS_PLANILHA)
    return "\n".join(saida) if saida else " | ".join(cabecalho)


def _xlsx(fonte):
    from openpyxl import load_workbook
    livro = load_workbook(_abrir(fonte), read_only=True, data_only=True)
    try:
        return [(f"aba {aba.title}", _linhas_tabela(aba.iter_rows(values_only=True))) for aba in livro.worksheets]
    finally:
        livro.close()


def _ler_texto(fonte) -> str:
    dados = fonte if isinstance(fonte, bytes) else Path(fonte).read_bytes()
    for codificacao in ("utf-8-sig", "cp1252"):
        try:
            return dados.decode(codificacao)
        except UnicodeDecodeError:
            continue
    return dados.decode("latin-1")


def _csv(fonte):
    texto = _ler_texto(fonte)
    try:
        dialeto = csv.Sniffer().sniff(texto[:5000], delimiters=",;\t|")
    except csv.Error:
        dialeto = csv.excel
    return [(None, _linhas_tabela(csv.reader(io.StringIO(texto), dialeto)))]


def _txt(fonte):
    return [(None, _ler_texto(fonte))]


LEITORES = {".pdf": _pdf, ".docx": _docx, ".xlsx": _xlsx, ".xlsm": _xlsx, ".csv": _csv, ".txt": _txt, ".md": _txt}


# ---------- divisão em trechos ----------

def _paragrafos(texto: str):
    for p in re.split(r"\n", texto):
        p = re.sub(r"[ \t]+", " ", p).strip()
        while len(p) > TAMANHO:
            corte = p.rfind(". ", 0, TAMANHO)
            corte = corte + 1 if corte > TAMANHO // 2 else TAMANHO
            yield p[:corte].strip()
            p = p[corte:].strip()
        if p:
            yield p


def _rotulo(secoes):
    secoes = [s for s in secoes if s]
    if not secoes:
        return None
    return secoes[0] if secoes[0] == secoes[-1] else f"{secoes[0]} a {secoes[-1]}"


def dividir(blocos) -> list[tuple[str | None, str]]:
    trechos, atual, secoes, tamanho = [], [], [], 0
    for secao, texto in blocos:
        secao = texto_valido(secao) if secao else secao
        for p in _paragrafos(texto_valido(texto or "")):
            if atual and tamanho + len(p) > TAMANHO:
                trechos.append((_rotulo(secoes), "\n".join(atual)))
                if len(atual[-1]) <= SOBREPOSICAO:
                    atual, secoes, tamanho = [atual[-1]], [secoes[-1]], len(atual[-1])
                else:
                    atual, secoes, tamanho = [], [], 0
            atual.append(p)
            secoes.append(secao)
            tamanho += len(p) + 1
    if atual:
        trechos.append((_rotulo(secoes), "\n".join(atual)))
    return [(s, t) for s, t in trechos if len(re.sub(r"\W", "", t)) >= 40]


def montar(chave: str, nome: str, trechos, categoria: str, data: str, arquivo: str, completo: bool) -> list[dict]:
    """Um registro do índice por trecho. `arquivo` é o caminho na pasta local ou o link do Google Drive."""
    docs = []
    for n, (secao, texto) in enumerate(trechos, 1):
        docs.append({
            "chave": f"{chave}#{n}", "tipo": "documento", "glpi_id": 0,
            "titulo": f"{nome} ({secao})" if secao else nome,
            "categoria": categoria, "data": data, "descricao": "",
            "solucao": anonimizar(texto) if completo else remover_senhas(texto),
            "acompanhamentos": "", "arquivo": arquivo,
        })
    return docs


# ---------- leitura da pasta ----------

def pasta(cfg) -> Path:
    return Path(cfg.get("documentos", "pasta", fallback="").strip() or BASE / "documentos")


def ler_pasta(cfg) -> list[dict]:
    if not cfg.getboolean("documentos", "ativado", fallback=True):
        return []
    raiz = pasta(cfg)
    if not raiz.is_dir():
        log.info("Pasta de documentos não encontrada (%s): nenhum documento indexado.", raiz)
        return []
    completo = cfg.getboolean("documentos", "anonimizar", fallback=False)
    docs, arquivos, ignorados = [], 0, []
    for caminho in sorted(raiz.rglob("*")):
        if not caminho.is_file() or caminho.name.startswith(("~$", ".")):
            continue
        ext = caminho.suffix.lower()
        rel = caminho.relative_to(raiz).as_posix()
        if ext not in LEITORES:
            if ext in NAO_SUPORTADOS:
                ignorados.append(f"{rel} ({NAO_SUPORTADOS[ext]})")
            continue
        try:
            trechos = dividir(LEITORES[ext](caminho))
        except Exception as e:  # noqa: BLE001 - um arquivo com problema não para a indexação
            log.warning("Não foi possível ler %s: %s", rel, e)
            continue
        if not trechos:
            log.warning("%s não tem texto aproveitável%s.", rel,
                        " (PDF escaneado como imagem?)" if ext == ".pdf" else "")
            continue
        arquivos += 1
        subpasta = caminho.parent.relative_to(raiz).as_posix()
        categoria = "Documento" + (f" > {subpasta.replace('/', ' > ')}" if subpasta != "." else "")
        data = datetime.fromtimestamp(caminho.stat().st_mtime).strftime("%Y-%m-%d")
        docs += montar(f"doc:{rel}", caminho.stem, trechos, categoria, data, rel, completo)
    log.info("%d documentos lidos da pasta, divididos em %d trechos.", arquivos, len(docs))
    for item in ignorados:
        log.warning("Formato não suportado, ignorado: %s", item)
    return docs
