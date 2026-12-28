"""Conversão do HTML do GLPI para texto e anonimização de dados pessoais."""
import html
import re

_SCRIPT = re.compile(r"(?is)<(script|style)\b.*?</\1>")
_QUEBRA = re.compile(r"(?i)<br\s*/?>|</p>|</div>|</li>|</tr>|</h\d>|</blockquote>")
_TAG = re.compile(r"<[^>]+>")
_ESPACOS = re.compile(r"[ \t\r\f\v]+")
_LINHAS = re.compile(r"\n\s*\n+")

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_CPF = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b|\b\d{11}\b")
_CNPJ = re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b")
_TELEFONE = re.compile(r"(?:\(?\b\d{2}\)?\s?)?\b9?\d{4}[-\s]\d{4}\b")
# só remove quando há separador explícito: "senha: x", "senha = x", "senha é x"
_SENHA = re.compile(r"(?i)\b(senha|password|pass|pwd)(\s*(?::|=|\bé\b|\beh\b)\s*)(?!\[)(\S+)")
# "Senha alterada: Empresa2021", "senha alterada para Abc@2025", "troca de senha no próximo acesso: abc042022":
# remove a palavra seguinte quando ela tem número ou símbolo (cara de senha)
_SENHA_FRASE = re.compile(r"(?i)\b(senha\b[^\n:]{0,50}?(?::|\bpara\b|\bé\b|\bfica\b)\s*)(?!\[)(\S*[\d@#*!$%&]\S*)")
# número de AnyDesk do usuário: "AnyDesk: 123456789", "anydesk para acesso remoto: : 123 456 789"
_ANYDESK = re.compile(r"(?i)(any\s*desk\b[^0-9\n]{0,40}?)(\d[\d .\-]{6,14}\d)")
# "Segue abaixo: 123 456 789" (só com espaços: com pontos poderia ser parte de um IP, 10.0.200.150)
_ANYDESK_SOLTO = re.compile(r"(?<![\d.])\d{3} \d{3} \d{3}(?: \d)?(?![\d.])")


def html_para_texto(conteudo: str | None) -> str:
    if not conteudo:
        return ""
    s = str(conteudo)
    # versões antigas do GLPI guardavam o HTML com entidades (&lt;p&gt;)
    for _ in range(3):
        novo = html.unescape(s)
        if novo == s:
            break
        s = novo
    s = _SCRIPT.sub(" ", s)
    s = _QUEBRA.sub("\n", s)
    s = _TAG.sub(" ", s)
    s = s.replace("\xa0", " ")
    s = _ESPACOS.sub(" ", s)
    s = "\n".join(linha.strip() for linha in s.split("\n"))
    s = _LINHAS.sub("\n\n", s)
    return s.strip()


def remover_senhas(texto: str) -> str:
    return _SENHA.sub(r"\1\2[senha removida]", texto) if texto else ""


def anonimizar(texto: str) -> str:
    if not texto:
        return ""
    texto = _SENHA.sub(r"\1\2[senha removida]", texto)
    texto = _SENHA_FRASE.sub(r"\1[senha removida]", texto)
    texto = _ANYDESK.sub(r"\1[anydesk]", texto)
    texto = _ANYDESK_SOLTO.sub("[anydesk]", texto)
    texto = _EMAIL.sub("[e-mail]", texto)
    texto = _CNPJ.sub("[cnpj]", texto)
    texto = _CPF.sub("[cpf]", texto)
    texto = _TELEFONE.sub("[telefone]", texto)
    return texto


def limpar(conteudo: str | None) -> str:
    return anonimizar(html_para_texto(conteudo))


# --- remoção de "conversa" que não ajuda a resolver nada ---
# saudação + nome próprio opcional (até 2 palavras com inicial maiúscula): "Bom dia, Antônio!"
_SAUDACAO = re.compile(
    r"^\s*(?i:bom dia|boa tarde|boa noite|ol[áa]|oi|prezad[oa]s?|car[oa]|sra?\.?)\b"
    r"(?:[,\s]+[A-ZÀ-Ý][\wÀ-ÿ]*\.?(?:\s+[A-ZÀ-Ý][\wÀ-ÿ]*)?)?\s*[,.!:?]?\s*")
_DESPEDIDA = re.compile(
    r"(?i)^\s*(obrigad[oa]|grat[oa]|agrade[çc]o|att\.?|atenciosamente|abs\.?|abra[çc]os?|"
    r"fico no aguardo|aguardo retorno|qualquer d[úu]vida)\b.*$")
_SEM_CONTEUDO = re.compile(
    r"(?i)^\s*(ok|okay|blz|beleza|certo|feito|resolvido|solucionado|conclu[íi]do|finalizado|encerrado|"
    r"atendido|realizado|pronto|show|perfeito|tudo certo|top|sim|n[ãa]o|obrigad[oa])\s*[.!]*\s*$")


def remover_ruido(texto: str) -> str:
    """Tira saudações (com o nome da pessoa), despedidas e linhas sem conteúdo técnico."""
    linhas = []
    for linha in texto.split("\n"):
        linha = _SAUDACAO.sub("", linha)
        if (_DESPEDIDA.match(linha) and len(linha) < 80) or _SEM_CONTEUDO.match(linha):
            continue
        linhas.append(linha)
    return _LINHAS.sub("\n\n", "\n".join(linhas)).strip()


def tem_conteudo(texto: str, minimo: int = 25) -> bool:
    """Falso para soluções do tipo "resolvido", "ok", "feito"."""
    return len(re.sub(r"\W+", "", texto)) >= minimo


def cortar(texto: str, limite: int) -> str:
    if len(texto) <= limite:
        return texto
    return texto[:limite].rsplit(" ", 1)[0] + " […]"
