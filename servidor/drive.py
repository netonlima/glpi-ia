"""Lê documentos de pastas do Google Drive ("Meu Drive" ou Drives compartilhados) com uma conta de
serviço, só leitura. Os arquivos continuam no Drive: só o texto extraído vai para o índice local.

Para não baixar tudo a cada indexação, guarda em dados/drive_cache.json os trechos de cada arquivo
junto com a data de modificação: só arquivos novos ou alterados são baixados de novo.
"""
import json
import logging
import re
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

import documentos
from config import BASE, DADOS

log = logging.getLogger(__name__)

ESCOPO = ["https://www.googleapis.com/auth/drive.readonly"]
CACHE = DADOS / "drive_cache.json"
VERSAO = 1                          # muda quando a forma de ler os arquivos mudar (força reler tudo)
MAX_BYTES = 100 * 1024 * 1024       # arquivos maiores são ignorados
GRAVAR_CACHE_A_CADA = 20            # arquivos baixados: se a tarefa for interrompida, o já lido não se perde
# arquivos que viram mais trechos que isso são exportações de dados (logs, listas, layouts), não procedimentos:
# ficam fora do índice. Ajustável em [drive] max_trechos_arquivo (0 = sem limite)
MAX_TRECHOS_ARQUIVO = 1000
# novas tentativas (com espera crescente, até ~1 min) quando o Google recusa por excesso de pedidos ou erro 5xx
TENTATIVAS = 6

PASTA = "application/vnd.google-apps.folder"
ATALHO = "application/vnd.google-apps.shortcut"
# arquivos nativos do Google são exportados para um formato que os leitores de documentos.py entendem
EXPORTAR = {
    "application/vnd.google-apps.document":
        ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", ".docx"),
    "application/vnd.google-apps.spreadsheet":
        ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
    "application/vnd.google-apps.presentation": ("text/plain", ".txt"),
}
POR_MIME = {"application/pdf": ".pdf", "text/plain": ".txt", "text/csv": ".csv"}
CAMPOS_ARQUIVO = "id, name, mimeType, modifiedTime, webViewLink, size, shortcutDetails, parents"


class DriveIndisponivel(Exception):
    pass


# ---------- configuração e conexão ----------

def ativado(cfg) -> bool:
    return cfg.getboolean("drive", "ativado", fallback=False)


def caminho_credenciais(cfg) -> Path:
    valor = cfg.get("drive", "credenciais", fallback="").strip()
    return Path(valor) if valor else BASE / "credenciais-drive.json"


def email_conta(cfg) -> str:
    """E-mail da conta de serviço: é com ele que as pastas precisam ser compartilhadas."""
    try:
        return json.loads(caminho_credenciais(cfg).read_text(encoding="utf-8")).get("client_email", "")
    except (OSError, ValueError):
        return ""


def pastas(cfg) -> list[str]:
    """IDs das pastas. Aceita o ID puro ou o link copiado do navegador."""
    ids = []
    for item in re.split(r"[,\s]+", cfg.get("drive", "pastas", fallback="")):
        if item:
            achou = re.search(r"folders/([\w-]+)", item) or re.search(r"[?&]id=([\w-]+)", item)
            ids.append(achou.group(1) if achou else item)
    if "*" in ids:  # tudo o que foi compartilhado já inclui as pastas listadas
        return ["*"]
    return ids


def conectar(cfg):
    caminho = caminho_credenciais(cfg)
    if not caminho.is_file():
        raise DriveIndisponivel(f"arquivo de credenciais não encontrado: {caminho}")
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    credenciais = service_account.Credentials.from_service_account_file(str(caminho), scopes=ESCOPO)
    return build("drive", "v3", credentials=credenciais, cache_discovery=False)


# ---------- listagem ----------

def _limite_pedidos(e) -> bool:
    """403 por excesso de pedidos (userRateLimitExceeded / rateLimitExceeded): passa sozinho em minutos."""
    status = getattr(getattr(e, "resp", None), "status", None)
    conteudo = getattr(e, "content", b"") or b""
    texto = (conteudo.decode("utf-8", "replace") if isinstance(conteudo, bytes) else str(conteudo)) + str(e)
    return status in (403, "403") and "ratelimit" in texto.lower()


def _temporario(e) -> bool:
    """Erro do Google ou da rede (vale tentar na próxima indexação), e não do arquivo em si."""
    if _limite_pedidos(e):
        return True
    status = getattr(getattr(e, "resp", None), "status", None)
    if status is not None:
        return int(status) >= 500 or int(status) == 429
    return isinstance(e, (OSError, TimeoutError)) or type(e).__name__ in ("TransportError", "RefreshError")


def _erro(e) -> str:
    status = getattr(getattr(e, "resp", None), "status", None)
    if _limite_pedidos(e):
        return "limite de pedidos do Google atingido (temporário: passa sozinho em alguns minutos)"
    if status == 404:
        return "não encontrada, ou não compartilhada com a conta de serviço"
    if status == 403:
        return "sem permissão (a API do Google Drive está ativada no projeto?)"
    return str(e)


def info_pasta(servico, pasta_id: str) -> dict:
    info = servico.files().get(fileId=pasta_id, fields="id, name, mimeType, driveId",
                               supportsAllDrives=True).execute(num_retries=TENTATIVAS)
    if info.get("driveId") == pasta_id:  # raiz de um Drive compartilhado: usa o nome do Drive
        try:
            info["name"] = servico.drives().get(driveId=pasta_id, fields="name").execute(num_retries=TENTATIVAS)["name"]
        except Exception:  # noqa: BLE001
            pass
    return info


def _consultar(servico, q: str):
    token = None
    while True:
        resposta = servico.files().list(
            q=q, fields=f"nextPageToken, files({CAMPOS_ARQUIVO})", pageSize=1000, pageToken=token,
            supportsAllDrives=True, includeItemsFromAllDrives=True, corpora="allDrives",
        ).execute(num_retries=TENTATIVAS)
        yield from resposta.get("files", [])
        token = resposta.get("nextPageToken")
        if not token:
            return


def _filhos(servico, pasta_id: str):
    return _consultar(servico, f"'{pasta_id}' in parents and trashed = false")


def _drives_compartilhados(servico) -> dict:
    nomes, token = {}, None
    try:
        while True:
            resposta = servico.drives().list(pageSize=100, pageToken=token,
                                             fields="nextPageToken, drives(id, name)").execute(num_retries=TENTATIVAS)
            nomes.update({d["id"]: d["name"] for d in resposta.get("drives", [])})
            token = resposta.get("nextPageToken")
            if not token:
                return nomes
    except Exception:  # noqa: BLE001 - sem os nomes, os documentos só ficam sem a categoria do Drive
        return nomes


def listar_tudo(servico, vistos: set, ignorar_pastas: list[str] = ()):
    """Modo `pastas = *`: tudo o que foi compartilhado com a conta de serviço (arquivos, pastas e
    Drives compartilhados). Devolve [(arquivo, caminho_de_pastas)], como listar()."""
    itens = {i["id"]: i for i in _consultar(servico, "trashed = false")}
    drives = _drives_compartilhados(servico)

    def caminho(item):
        partes, pai, passos = [], (item.get("parents") or [None])[0], 0
        while pai in itens and passos < 50:
            partes.insert(0, itens[pai]["name"])
            pai, passos = (itens[pai].get("parents") or [None])[0], passos + 1
        if pai in drives:
            partes.insert(0, drives[pai])
        return partes or ["Compartilhados com a IA"]

    arquivos = []
    for item in itens.values():
        if item["mimeType"] == PASTA:
            continue
        if item["mimeType"] == ATALHO:
            alvo = (item.get("shortcutDetails") or {}).get("targetId")
            if not alvo or alvo in itens:  # o arquivo original já está na lista
                continue
            local = caminho(item)
            try:
                item = servico.files().get(fileId=alvo, fields=CAMPOS_ARQUIVO, supportsAllDrives=True).execute(num_retries=TENTATIVAS)
            except Exception as e:  # noqa: BLE001
                log.warning("Atalho '%s' aponta para um arquivo inacessível: %s", item.get("name"), _erro(e))
                continue
            if item["mimeType"] == PASTA:
                if item["id"] not in vistos and not pasta_ignorada(item["name"], ignorar_pastas):
                    arquivos += listar(servico, item["id"], item["name"], vistos, ignorar_pastas)
                continue
        else:
            local = caminho(item)
        if item["id"] not in vistos:
            vistos.add(item["id"])
            arquivos.append((item, local))
    return arquivos


def padroes(cfg, chave: str) -> list[str]:
    """Lista de [drive] ignorar_pastas / ignorar_arquivos: nomes separados por vírgula, com * e ?."""
    return [p.strip().lower() for p in re.split(r"[,;\n]", cfg.get("drive", chave, fallback="")) if p.strip()]


def pasta_ignorada(nome: str, ignorar_pastas: list[str]) -> bool:
    return any(fnmatch(nome.strip().lower(), p) for p in ignorar_pastas)


def ignorado(caminho: list[str], nome: str, ignorar_pastas: list[str], ignorar_arquivos: list[str]) -> bool:
    return (any(pasta_ignorada(p, ignorar_pastas) for p in caminho)
            or any(fnmatch(nome.strip().lower(), p) for p in ignorar_arquivos))


def fonte(servico, raiz: str, vistos: set, ignorar_pastas: list[str] = ()):
    """(nome, [(arquivo, caminho)]) de uma entrada de `pastas`: uma pasta, ou * para tudo."""
    if raiz == "*":
        return "tudo o que foi compartilhado com a conta", listar_tudo(servico, vistos, ignorar_pastas)
    nome = info_pasta(servico, raiz)["name"]
    return nome, listar(servico, raiz, nome, vistos, ignorar_pastas)


def listar(servico, pasta_id: str, nome_raiz: str, vistos: set, ignorar_pastas: list[str] = ()):
    """Percorre a pasta e as subpastas (seguindo atalhos) e devolve [(arquivo, caminho_de_pastas)]."""
    arquivos, fila = [], [(pasta_id, [nome_raiz])]
    vistos.add(pasta_id)
    while fila:
        atual, caminho = fila.pop(0)
        for item in _filhos(servico, atual):
            if item["mimeType"] == ATALHO:
                alvo = (item.get("shortcutDetails") or {}).get("targetId")
                if not alvo or alvo in vistos:
                    continue
                try:
                    item = servico.files().get(fileId=alvo, fields=CAMPOS_ARQUIVO, supportsAllDrives=True).execute(num_retries=TENTATIVAS)
                except Exception as e:  # noqa: BLE001
                    log.warning("Atalho '%s' aponta para um arquivo inacessível: %s", item.get("name"), _erro(e))
                    continue
            if item["id"] in vistos:
                continue
            vistos.add(item["id"])
            if item["mimeType"] == PASTA:
                if not pasta_ignorada(item["name"], ignorar_pastas):  # nem entra: economiza a listagem
                    fila.append((item["id"], caminho + [item["name"]]))
            else:
                arquivos.append((item, caminho))
    return arquivos


# ---------- download e leitura ----------

def extensao(item) -> str | None:
    if item["mimeType"] in EXPORTAR:
        return EXPORTAR[item["mimeType"]][1]
    ext = PurePosixPath(item["name"]).suffix.lower()
    return ext or POR_MIME.get(item["mimeType"])


def baixar(servico, item) -> bytes:
    if item["mimeType"] in EXPORTAR:
        return servico.files().export_media(fileId=item["id"], mimeType=EXPORTAR[item["mimeType"]][0]).execute(num_retries=TENTATIVAS)
    return servico.files().get_media(fileId=item["id"], supportsAllDrives=True).execute(num_retries=TENTATIVAS)


def _nome(item) -> str:
    nome = item["name"]
    return PurePosixPath(nome).stem if item["mimeType"] not in EXPORTAR and PurePosixPath(nome).suffix else nome


def _ler_cache() -> dict:
    try:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _gravar_cache(cache: dict):
    temporario = CACHE.with_suffix(".tmp")
    # errors="replace": um caractere quebrado que escape da leitura vira "?" em vez de parar a indexação
    temporario.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8", errors="replace")
    temporario.replace(CACHE)


def ler(cfg, servico=None) -> list[dict]:
    """Documentos de todas as pastas configuradas. Se o Drive (ou uma pasta) estiver inacessível,
    mantém o que foi lido na última indexação, em vez de tirar os documentos do índice."""
    if not ativado(cfg):
        return []
    ids = pastas(cfg)
    if not ids:
        log.warning("Google Drive ativado, mas nenhuma pasta configurada em [drive] pastas.")
        return []
    secao = "drive" if cfg.get("drive", "anonimizar", fallback="").strip() else "documentos"
    completo = cfg.getboolean(secao, "anonimizar", fallback=False)
    versao = f"{VERSAO}|{completo}"
    cache, novo = _ler_cache(), {}
    ignorar_pastas, ignorar_arquivos = padroes(cfg, "ignorar_pastas"), padroes(cfg, "ignorar_arquivos")
    max_trechos = cfg.getint("drive", "max_trechos_arquivo", fallback=MAX_TRECHOS_ARQUIVO)

    def entrada_ignorada(entrada) -> bool:
        """Arquivo do cache que caiu em ignorar_pastas / ignorar_arquivos. Usado quando a listagem do
        Drive falha e o cache antigo é mantido: sem isso, as pastas ignoradas voltariam ao índice."""
        docs = entrada.get("docs") or []
        caminho = docs[0].get("categoria", "").split(" > ")[1:] if docs else []
        return ignorado(caminho, entrada.get("nome", ""), ignorar_pastas, ignorar_arquivos)

    def saida(entradas) -> list[dict]:
        """Trechos que vão para o índice. Arquivos grandes demais continuam no cache (se o limite for
        aumentado, não precisam ser baixados de novo), mas ficam fora do índice."""
        entradas = [e for e in entradas if not entrada_ignorada(e)]
        grandes = sorted(((len(e["docs"]), e.get("nome", "?")) for e in entradas
                          if max_trechos and len(e["docs"]) > max_trechos), reverse=True)
        if grandes:
            log.warning("%d arquivos do Drive com mais de %d trechos ficaram fora do índice (exportações de "
                        "dados, não procedimentos; ajuste em [drive] max_trechos_arquivo): %s", len(grandes),
                        max_trechos, "; ".join(f"{nome} ({n})" for n, nome in grandes[:15]))
        return [d for e in entradas if not (max_trechos and len(e["docs"]) > max_trechos) for d in e["docs"]]

    def manter_da_raiz(raiz):
        for fid, entrada in cache.items():
            if entrada.get("raiz") == raiz and not entrada_ignorada(entrada):
                novo[fid] = entrada

    try:
        servico = servico or conectar(cfg)
    except Exception as e:  # noqa: BLE001
        log.error("Google Drive indisponível (%s). Mantendo os documentos da última indexação.", e)
        return saida(cache.values())

    vistos, baixados, ignorados = set(), 0, []
    sem_texto = pela_config = 0

    def lembrar_vazio(fid, item, raiz):
        """Arquivo sem texto ou com defeito: guarda no cache (sem trechos) para não baixar de novo a cada
        indexação. Se o arquivo for alterado no Drive, a data muda e ele é relido."""
        novo[fid] = {"modificado": item.get("modifiedTime"), "versao": versao, "raiz": raiz,
                     "nome": item["name"], "docs": []}

    def gravar_parcial():
        # junta o que já foi lido nesta rodada com o cache antigo: se a tarefa parar no meio (limite de
        # tempo, máquina reiniciada), a próxima indexação continua daqui em vez de baixar tudo de novo
        _gravar_cache({**cache, **novo})

    for raiz in ids:
        try:
            _, itens = fonte(servico, raiz, vistos, ignorar_pastas)
        except Exception as e:  # noqa: BLE001
            log.error("Pasta do Drive %s: %s. Mantendo os documentos dela da última indexação.", raiz, _erro(e))
            manter_da_raiz(raiz)
            continue

        for item, caminho in itens:
            fid, ext = item["id"], extensao(item)
            if ignorado(caminho, item["name"], ignorar_pastas, ignorar_arquivos):
                pela_config += 1  # fora do cache e do índice (some do índice na próxima indexação)
                continue
            anterior = cache.get(fid)
            if anterior and anterior.get("modificado") == item.get("modifiedTime") and anterior.get("versao") == versao:
                novo[fid] = {**anterior, "raiz": raiz}
                continue
            if ext not in documentos.LEITORES:
                if ext in documentos.NAO_SUPORTADOS:
                    ignorados.append(f"{'/'.join(caminho)}/{item['name']} ({documentos.NAO_SUPORTADOS[ext]})")
                continue
            if int(item.get("size") or 0) > MAX_BYTES:
                log.warning("Arquivo grande demais, ignorado: %s", item["name"])
                continue
            try:
                trechos = documentos.dividir(documentos.LEITORES[ext](baixar(servico, item)))
            except Exception as e:  # noqa: BLE001 - um arquivo com problema não para a indexação
                log.warning("Não foi possível ler '%s' do Drive: %s", item["name"], _erro(e))
                if _temporario(e):
                    if anterior:
                        novo[fid] = anterior
                else:
                    lembrar_vazio(fid, item, raiz)  # arquivo com defeito: só tenta de novo se for alterado
                continue
            if not trechos:
                log.warning("'%s' não tem texto aproveitável%s.", item["name"],
                            " (PDF escaneado como imagem?)" if ext == ".pdf" else "")
                lembrar_vazio(fid, item, raiz)
                sem_texto += 1
                continue
            baixados += 1
            categoria = "Documento > " + " > ".join(caminho)
            docs = documentos.montar(f"drive:{fid}", _nome(item), trechos, categoria,
                                     (item.get("modifiedTime") or "")[:10],
                                     item.get("webViewLink") or f"https://drive.google.com/file/d/{fid}/view",
                                     completo)
            novo[fid] = {"modificado": item.get("modifiedTime"), "versao": versao, "raiz": raiz,
                         "nome": item["name"], "docs": docs}
            if baixados % GRAVAR_CACHE_A_CADA == 0:
                gravar_parcial()

    _gravar_cache(novo)
    docs = saida(novo.values())
    log.info("Google Drive: %d arquivos (%d lidos agora, %d sem texto, os demais sem alteração), %d trechos.",
             len(novo), baixados, sem_texto, len(docs))
    if pela_config:
        log.info("Google Drive: %d arquivos ignorados por [drive] ignorar_pastas / ignorar_arquivos.", pela_config)
    for item in ignorados:
        log.warning("Formato não suportado no Drive, ignorado: %s", item)
    return docs
