"""Perguntas sobre o inventário do GLPI: equipamentos (computadores, monitores, telefones, impressoras,
periféricos, rede e ativos personalizados), usuários, softwares, atualizações (KB) e garantias.

A IA não escreve SQL: ela escolhe uma das consultas prontas abaixo (tool calling do Ollama) e
preenche os parâmetros. As consultas são só leitura, com limite de linhas e de tempo, e rodam na
hora no MySQL do GLPI, então os dados estão sempre atuais.
"""
import json
import logging
import re
import unicodedata
from datetime import date, datetime, timedelta

log = logging.getLogger(__name__)

LIMITE_LINHAS = 500          # máximo de linhas lidas por consulta
DISCO_MINIMO_MB = 10240      # discos menores que 10 GB ficam fora de "pouco espaço" (partições de recuperação)
LIMITE_LISTA_CHAMADOS = 100  # máximo de chamados numa lista (o total continua informado)
STATUS_CHAMADO = {1: "Novo", 2: "Em atendimento (atribuído)", 3: "Em atendimento (planejado)",
                  4: "Pendente", 5: "Solucionado", 6: "Fechado"}
TIPO_CHAMADO = {1: "Incidente", 2: "Requisição"}
PRIORIDADE = {1: "Muito baixa", 2: "Baixa", 3: "Média", 4: "Alta", 5: "Muito alta", 6: "Urgente"}
DIAS_SEMANA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
AUTENTICACAO = {1: "interna do GLPI", 2: "servidor de e-mail", 3: "LDAP/Active Directory", 4: "externa (SSO)"}
VAZIAS = {"de", "da", "do", "das", "dos", "e"}


def sem_acento(texto: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", str(texto).lower()) if not unicodedata.combining(c))


# ---------- tipos de equipamento ----------

# chave: tabela, itemtype (como o GLPI grava em tabelas ligadas), rótulo, prefixo das tabelas de
# modelo/tipo, página do GLPI, se tem data de inventário, campo extra e palavras que indicam o tipo
TIPOS = {
    "computador": {"tabela": "glpi_computers", "itemtype": "Computer", "rotulo": "Computador",
                   "prefixo": "computer", "inventario": True,
                   "palavras": ("comput", "pc", "desktop", "notebook", "maquina", "estac")},
    "monitor": {"tabela": "glpi_monitors", "itemtype": "Monitor", "rotulo": "Monitor",
                "prefixo": "monitor", "inventario": False, "palavras": ("monitor", "tela")},
    "telefone": {"tabela": "glpi_phones", "itemtype": "Phone", "rotulo": "Telefone",
                 "prefixo": "phone", "inventario": True, "extra": ("x.number_line", "linha"),
                 "palavras": ("telefon", "ramal", "ramais", "celular", "aparelho")},
    "impressora": {"tabela": "glpi_printers", "itemtype": "Printer", "rotulo": "Impressora",
                   "prefixo": "printer", "inventario": True, "extra": ("x.last_pages_counter", "contador_paginas"),
                   "palavras": ("impress", "multifunc", "zebra")},
    "periferico": {"tabela": "glpi_peripherals", "itemtype": "Peripheral", "rotulo": "Periférico",
                   "prefixo": "peripheral", "inventario": False,
                   "palavras": ("perif", "teclado", "mouse", "headset", "webcam", "nobreak", "scanner")},
    "rede": {"tabela": "glpi_networkequipments", "itemtype": "NetworkEquipment", "rotulo": "Equipamento de rede",
             "prefixo": "networkequipment", "inventario": True,
             "palavras": ("rede", "switch", "roteador", "access point", "firewall", "ap ")},
}
PAGINA = {"computador": "computer", "monitor": "monitor", "telefone": "phone", "impressora": "printer",
          "periferico": "peripheral", "rede": "networkequipment"}

# ---------- descrição das ferramentas para o modelo ----------

def _ferramenta(nome, descricao, propriedades, obrigatorios=()):
    return {"type": "function", "function": {
        "name": nome, "description": descricao,
        "parameters": {"type": "object", "properties": propriedades, "required": list(obrigatorios)}}}


def _texto(descricao):
    return {"type": "string", "description": descricao}


def _numero(descricao):
    return {"type": "integer", "description": descricao}


def _decimal(descricao):
    return {"type": "number", "description": descricao}


def _sim_nao(descricao):
    return {"type": "boolean", "description": descricao}


TIPO = _texto("tipo de equipamento: computador, monitor, telefone, impressora, periferico, rede, ou o nome de "
              "um tipo de ativo personalizado do GLPI. Vazio = todos os tipos")

FILTROS_CHAMADOS = {
    "data_inicio": _texto("início do período, AAAA-MM-DD (inclusive). Omitir = desde o começo"),
    "data_fim": _texto("fim do período, AAAA-MM-DD (inclusive). Omitir = até hoje"),
    "contar_por_data": {"type": "string", "enum": ["abertura", "solucao"],
                        "description": "abertura (padrão) = chamados abertos no período; solucao = chamados "
                                       "solucionados no período (ex.: 'quantos chamados o Pedro resolveu em novembro')"},
    "categoria": _texto("categoria do chamado, ou parte dela"),
    "tecnico": _texto("nome do técnico atribuído"),
    "grupo_tecnico": _texto("grupo de técnicos atribuído"),
    "requerente": _texto("nome do usuário que ABRIU/solicitou o chamado"),
    "status": {"type": "string",
               "enum": ["abertos", "novos", "em atendimento", "pendentes", "solucionados", "fechados",
                        "resolvidos", "atrasados"],
               "description": "filtrar por situação; abertos = não solucionados; resolvidos = solucionados + "
                              "fechados; atrasados = fora do prazo (SLA)"},
    "tipo": {"type": "string", "enum": ["incidente", "requisicao"], "description": "tipo do chamado"},
    "origem": _texto("origem da requisição, ex.: E-mail, Telefone, Helpdesk"),
    "local": _texto("local do chamado"),
    "sem_atribuicao": {"type": "boolean",
                       "description": "true = só chamados SEM técnico e SEM grupo atribuído (use com status abertos)"},
    "prioridade": _texto("prioridade: muito baixa, baixa, media, alta, muito alta, urgente; acrescente "
                         "'ou maior' para incluir as acima (ex.: 'alta ou maior')"),
    "texto": _texto("palavra no TÍTULO do chamado, ex.: impressora, VPN, ERP"),
    "equipamento": _texto("nome, série ou patrimônio do equipamento ligado ao chamado (ex.: 'chamados abertos "
                          "do PC-123', 'tem chamado para esse computador?')"),
}

FERRAMENTAS = [
    _ferramenta(
        "buscar_equipamentos",
        "Procura equipamentos no inventário do GLPI (computadores, monitores, telefones, impressoras, "
        "periféricos, equipamentos de rede e ativos personalizados) e devolve tipo, nome, usuário, modelo, "
        "série, patrimônio, local, status e IP. Use para 'quais equipamentos são do João', 'qual computador "
        "é do João', 'de quem é o monitor patrimônio 123', 'impressoras do Financeiro', 'qual o ramal da "
        "Maria', 'computadores com Windows 10', 'quem está com o IP 192.168.0.50', 'o que tem na faixa "
        "192.168.1.'. Preencha só os filtros citados na pergunta.",
        {"tipo": TIPO,
         "usuario": _texto("nome ou login do usuário do equipamento"),
         "nome": _texto("nome do equipamento, ou parte dele"),
         "serial": _texto("número de série ou patrimônio"),
         "local": _texto("local/setor cadastrado no GLPI"),
         "modelo": _texto("modelo ou fabricante, ex.: Dell OptiPlex 3080"),
         "sistema": _texto("sistema operacional (só computadores), ex.: Windows 10"),
         "ip": _texto("endereço IP completo (ex.: 192.168.0.50) ou o começo dele para uma faixa (ex.: 192.168.1.)")}),
    _ferramenta(
        "detalhes_computador",
        "Ficha completa de UM computador: usuário, modelo, série, sistema, memória, processador, discos "
        "(espaço livre), IPs, MAC, último boot, último inventário, compra e garantia. Use para 'qual o IP "
        "do PC-123', 'quanta memória tem o computador do João' (nesse caso, passe o usuário).",
        {"computador": _texto("nome do computador, número de série ou patrimônio"),
         "usuario": _texto("nome do usuário, se a pergunta citar o dono em vez do computador")}),
    _ferramenta(
        "computadores_com_software",
        "Lista os computadores que TÊM (ou que NÃO têm) um programa ou uma atualização do Windows "
        "instalada. Use para 'quais computadores têm a KB5034441', 'quem tem o AnyDesk', 'quais "
        "computadores não têm o antivírus X', 'quem está com o Chrome versão 120'.",
        {"software": _texto("nome do programa ou código da atualização, ex.: KB5034441, AnyDesk, Office"),
         "versao": _texto("versão do programa, só se a pergunta citar"),
         "instalado": _sim_nao("true = computadores que têm (padrão); false = computadores que NÃO têm")},
        ["software"]),
    _ferramenta(
        "softwares_do_computador",
        "Lista os programas e atualizações instalados em UM computador, com versão e data. Use para 'o "
        "que está instalado no PC-123', 'qual versão do Office tem o computador do João', 'quais KBs "
        "o PC-123 tem'.",
        {"computador": _texto("nome do computador, número de série ou patrimônio"),
         "usuario": _texto("nome do usuário, se a pergunta citar o dono em vez do computador"),
         "filtro": _texto("parte do nome do programa para filtrar, ex.: Office, KB, Chrome")}),
    _ferramenta(
        "info_usuario",
        "Cadastro de um usuário do GLPI: se está ativo, login, e-mails, telefones, matrícula, cargo, "
        "local, grupos, perfis, supervisor, último login no GLPI, tipo de autenticação (AD/LDAP), "
        "equipamentos e quantidade de chamados abertos. Use para 'o João está ativo?', 'qual o e-mail "
        "da Maria', 'de qual grupo é o Pedro', 'qual o login do João Silva'.",
        {"usuario": _texto("nome, sobrenome ou login do usuário")}, ["usuario"]),
    _ferramenta(
        "listar_usuarios",
        "Lista usuários do GLPI por filtros. Use para 'quais usuários estão inativos', 'quem é do grupo "
        "Financeiro', 'quem tem o perfil Super-Admin', 'usuários que não entram no GLPI há 90 dias', "
        "'usuários do local Matriz'.",
        {"grupo": _texto("nome do grupo"), "perfil": _texto("nome do perfil do GLPI, ex.: Super-Admin, Technician"),
         "local": _texto("local do usuário"), "cargo": _texto("cargo/título do usuário"),
         "ativo": _sim_nao("true = só ativos; false = só inativos; omitir = todos"),
         "sem_login_ha_dias": _numero("só usuários que não entram no GLPI há pelo menos esse número de dias")}),
    _ferramenta(
        "garantias",
        "Compra, idade e garantia de equipamentos (data de compra, fim da garantia, fornecedor). Use para "
        "'quais equipamentos têm garantia vencendo nos próximos 60 dias', 'quais notebooks estão fora da "
        "garantia', 'quando foi comprado o PC-123', 'a garantia do monitor do João ainda vale?', "
        "'computadores comprados antes de 2020', 'quais PCs têm mais de 5 anos'.",
        {"tipo": TIPO, "nome": _texto("nome do equipamento"), "usuario": _texto("usuário do equipamento"),
         "vencendo_em_dias": _numero("só garantias que vencem daqui até esse número de dias"),
         "vencidas": _sim_nao("true = só garantias já vencidas"),
         "comprados_antes_de": _texto("só equipamentos comprados ANTES dessa data, AAAA-MM-DD (ex.: 2020-01-01)"),
         "idade_minima_anos": _decimal("só equipamentos com PELO MENOS essa idade desde a compra, em anos")}),
    _ferramenta(
        "chamados_de",
        "Lista os chamados ligados a um equipamento, ou os que um usuário ABRIU (solicitou). Use SÓ para "
        "'histórico de chamados do PC-123' ou da impressora X, e 'quais chamados o João abriu/solicitou'. "
        "Para 'chamados do João', 'pendentes do João' e qualquer pergunta de técnico, sem atribuição, "
        "atrasados ou categoria, use listar_chamados.",
        {"usuario": _texto("nome ou login do usuário que abriu os chamados"),
         "equipamento": _texto("nome do equipamento (computador, impressora, monitor...)"),
         "apenas_abertos": _sim_nao("true = só não solucionados (padrão); false = todos")}),
    _ferramenta(
        "listar_chamados",
        "LISTA os chamados (nº, título, status, prioridade, técnico, grupo, requerente, datas, prazo) com "
        "filtros. Use quando o técnico quer VER QUAIS chamados: 'quais chamados pendentes do João', 'chamados "
        "do João', 'o que está com o João' (em todos esses, João é o TÉCNICO: use tecnico), 'liste os chamados "
        "sem atribuição', 'chamados atrasados', 'chamados da categoria Rede esta semana', 'chamados abertos de "
        "prioridade alta', 'chamados com impressora no título', 'os chamados abertos mais antigos'. "
        "'Pendentes', 'em aberto' ou 'em andamento' do técnico, sem mais detalhes = status abertos. Use "
        "status pendentes só se pedirem o status Pendente do GLPI. 'Chamados que o João abriu/solicitou' = "
        "requerente. 'Tem chamado aberto para o PC-123 / esse computador' = equipamento. Sempre preencha o "
        "filtro da pessoa ou do equipamento citado. Para QUANTIDADE use estatisticas_chamados.",
        {**FILTROS_CHAMADOS,
         "ordenar": {"type": "string", "enum": ["mais_recentes", "mais_antigos", "prazo"],
                     "description": "mais_recentes (padrão); mais_antigos = abertos há mais tempo primeiro; "
                                    "prazo = vencimento do SLA mais próximo primeiro"}}),
    _ferramenta(
        "estatisticas_chamados",
        "Conta chamados do GLPI num período e mostra números: total, por status, por tipo, tempo médio de "
        "solução, prazo (SLA) e agrupamentos. Use para QUALQUER pergunta de quantidade ou relatório de "
        "chamados: 'quantos chamados tivemos em novembro', 'chamados por categoria este mês', 'quantos "
        "chamados o técnico Pedro atendeu', 'quantos chamados estão abertos', 'quantos atrasados', 'tempo "
        "médio de solução por técnico', 'qual categoria teve mais chamados no ano'.",
        {**FILTROS_CHAMADOS,
         "agrupar_por": {"type": "string",
                         "enum": ["categoria", "tecnico", "grupo_tecnico", "requerente", "status", "tipo", "prioridade",
                                  "origem", "local", "mes", "dia", "dia_semana"],
                         "description": "dividir a contagem por esse campo"}}),
    _ferramenta(
        "contar_equipamentos",
        "Conta equipamentos agrupados por um campo. Use para 'quantos computadores por sistema "
        "operacional', 'quantos monitores de cada modelo', 'quantos equipamentos de cada tipo', "
        "'quantas impressoras por local'.",
        {"agrupar_por": {"type": "string",
                         "enum": ["tipo_equipamento", "sistema", "modelo", "fabricante", "local", "status", "categoria"],
                         "description": "campo para agrupar; tipo_equipamento = quantos de cada tipo; sistema só vale "
                                        "para computadores; categoria = tipo cadastrado no GLPI (ex.: Notebook)"},
         "tipo": TIPO},
        ["agrupar_por"]),
    _ferramenta(
        "computadores_sem_inventario",
        "Computadores que não enviam inventário há X dias (agente parado, máquina desligada ou fora "
        "da rede) ou que nunca enviaram. Use para 'quais computadores não reportam há 30 dias'.",
        {"dias": _numero("dias sem inventário; padrão 30")}),
    _ferramenta(
        "discos_com_pouco_espaco",
        "Computadores com disco quase cheio. Use para 'quais computadores estão com pouco espaço em "
        "disco', 'quem tem menos de 10% livre no C:'.",
        {"percentual_livre": _numero("mostrar discos com menos que esse percentual livre; padrão 10")}),
    _ferramenta(
        "computadores_sem_reiniciar",
        "Computadores LIGADOS há muito tempo sem reiniciar: último boot antigo, mas que continuam enviando "
        "inventário. Use para 'quais computadores estão sem reiniciar há 30 dias', 'quem não reinicia há uma "
        "semana'. Não é a mesma coisa que computadores_sem_inventario (máquinas que pararam de reportar).",
        {"dias": _numero("dias desde o último boot; padrão 30")}),
    _ferramenta(
        "computadores_por_hardware",
        "Lista computadores filtrando pela MEMÓRIA RAM (GB), pelo PROCESSADOR e/ou pelo TAMANHO DO DISCO C: "
        "(GB), com memória, processador e disco de cada um. Use para 'algum computador tem menos de 8 GB de "
        "memória', 'computadores com HD/SSD menor que 256 GB', 'quais PCs têm "
        "4 GB de RAM', 'computadores com 16 GB ou mais', 'quem tem processador i3', 'quantos computadores "
        "com Core i5 e menos de 8 GB'. Para 'menos de 8 GB' use memoria_menor_que_gb = 8; para '16 GB ou "
        "mais' use memoria_minima_gb = 16; para 'exatamente 4 GB' use memoria_minima_gb = 4 e "
        "memoria_menor_que_gb = 4.5.",
        {"memoria_menor_que_gb": _decimal("só computadores com MENOS que esse total de memória, em GB"),
         "memoria_minima_gb": _decimal("só computadores com PELO MENOS esse total de memória, em GB"),
         "processador": _texto("parte do nome do processador, ex.: i3, i5-10500, Ryzen 5, Celeron"),
         "disco_menor_que_gb": _decimal("só computadores com o disco C: MENOR que esse tamanho total, em GB"),
         "disco_minimo_gb": _decimal("só computadores com o disco C: de PELO MENOS esse tamanho total, em GB"),
         "local": _texto("local/setor cadastrado no GLPI"),
         "sistema": _texto("sistema operacional, ex.: Windows 10")}),
]
NOMES = {f["function"]["name"] for f in FERRAMENTAS}

# ---------- quando vale a pena perguntar ao modelo se é uma pergunta de inventário ----------

_GATILHOS = re.compile(
    r"\b(computador\w*|maquina\w*|notebook\w*|desktop\w*|pcs?|estac(ao|oes)|equipamento\w*|ativos?|"
    r"monitor\w*|telefone\w*|ramal|ramais|celular\w*|impressora\w*|multifunciona\w*|periferico\w*|"
    r"headset\w*|teclado\w*|webcam\w*|nobreak\w*|switch\w*|roteador\w*|access point|"
    r"inventario|softwares?|programas?|instalad\w*|instalar|atualizac\w*|kb\s?\d{4,8}|kbs?|vers(ao|oes)|"
    r"serial|serie|patrimonio|ip|ips|mac|memoria|ram|processador|disco\w*|hd|ssd|espaco|garantia\w*|comprad\w*|"
    r"reinici\w*|boot|atribu\w*|pendentes?|prioridade|"
    r"fornecedor\w*|sistema operacional|windows|quem usa|de quem|usuarios?|login|e-?mails?|"
    r"inativ\w*|ativad\w*|desativad\w*|grupos?|perfil|perfis|matricula|cargo|supervisor|"
    r"reporta\w*|chamados?|tecnicos?|categorias?|sla|prazos?|atrasad\w*|tempo medio|estatistic\w*|"
    r"relatorio\w*|quant[oa]s?|quantidade|atendid\w*|atendeu|solucionad\w*|resolvid\w*|resolveu|incidentes?|"
    r"requisic\w*|faixa)\b|\b\d{1,3}\.\d{1,3}\.\d{1,3}\.")


def parece_inventario(texto: str) -> bool:
    return bool(_GATILHOS.search(sem_acento(texto)))


# ---------- quais ferramentas mostrar ao modelo ----------
# A descrição das 15 ferramentas sozinha ocupa quase toda a memória do modelo (contexto de 6144 tokens na
# RTX 2060). Mandando só as do assunto da pergunta, sobra espaço para as instruções e a conversa.

ASSUNTOS = {
    "chamados": (re.compile(
        r"\b(chamad\w*|tickets?|tecnic\w*|sla|prazos?|atrasad\w*|pendent\w*|atribu\w*|categori\w*|incident\w*|"
        r"requisic\w*|solucionad\w*|resolv\w*|resolveu|atend\w*|tempo medio|relatorio\w*|estatistic\w*|"
        r"prioridade\w*|urgent\w*|abriu|abert[oa]s?|solicit\w*|requerente\w*|fila)\b"),
        ("listar_chamados", "estatisticas_chamados", "chamados_de")),
    "usuarios": (re.compile(
        r"\b(usuari\w*|login|e-?mails?|ativ[oa]s?|inativ\w*|desativad\w*|grupos?|perfil|perfis|matricula|cargo|"
        r"supervisor|gestor|autentica\w*|ldap|entra\w*|acess\w*)\b"),
        ("info_usuario", "listar_usuarios", "buscar_equipamentos")),
    "equipamentos": (re.compile(
        r"\b(computador\w*|maquina\w*|notebook\w*|desktop\w*|pcs?|estac(ao|oes)|equipamento\w*|ativos?|"
        r"monitor\w*|telefone\w*|ramal|ramais|celular\w*|impressora\w*|multifuncion\w*|periferico\w*|headset\w*|"
        r"teclado\w*|mouse|webcam\w*|nobreak\w*|switch\w*|roteador\w*|access point|inventario|softwares?|"
        r"programas?|instalad\w*|instalar|atualizac\w*|kb\s?\d{4,8}|kbs?|vers(ao|oes)|serial|serie|patrimonio|"
        r"ip|ips|mac|memoria|ram|processador|disco\w*|hd|ssd|espaco|garantia\w*|comprad\w*|compra|idade|anos|"
        r"reinici\w*|boot|fornecedor\w*|sistema operacional|windows|office|quem usa|de quem|reporta\w*|"
        r"faixa|ele|dele|nele)\b|\b\d{1,3}\.\d{1,3}\.\d{1,3}\."),
        ("buscar_equipamentos", "detalhes_computador", "computadores_com_software", "softwares_do_computador",
         "garantias", "contar_equipamentos", "computadores_sem_inventario", "discos_com_pouco_espaco",
         "computadores_sem_reiniciar", "computadores_por_hardware", "chamados_de")),
}


def ferramentas_para(mensagens: list[str]) -> list[dict]:
    """Ferramentas do assunto da mensagem atual (mensagens[-1]); se ela não indicar assunto ("e quantos
    deles?"), olha as anteriores; sem nenhuma pista, manda todas."""
    for texto in (mensagens[-1:], mensagens[-3:]):
        alvo = sem_acento(" ".join(texto))
        nomes = {n for regex, ferramentas in ASSUNTOS.values() if regex.search(alvo) for n in ferramentas}
        if nomes:
            return [f for f in FERRAMENTAS if f["function"]["name"] in nomes]
    return FERRAMENTAS


# ---------- SQL ----------

NOME_USUARIO = "TRIM(CONCAT(COALESCE(u.firstname, ''), ' ', COALESCE(u.realname, '')))"
SO = ("(SELECT CONCAT_WS(' ', os.name, osv.name) FROM glpi_items_operatingsystems io "
      "LEFT JOIN glpi_operatingsystems os ON os.id = io.operatingsystems_id "
      "LEFT JOIN glpi_operatingsystemversions osv ON osv.id = io.operatingsystemversions_id "
      "WHERE io.itemtype = 'Computer' AND io.items_id = c.id AND io.is_deleted = 0 LIMIT 1)")
CAMPOS = (f"c.id, c.name AS computador, {NOME_USUARIO} AS usuario, "
          f"u.name AS login, c.contact AS ultimo_login, m.name AS modelo, f.name AS fabricante, "
          f"c.serial, c.otherserial AS patrimonio, l.completename AS local, s.name AS status, "
          f"{SO} AS sistema, c.last_inventory_update AS ultimo_inventario")
DE = ("FROM glpi_computers c "
      "LEFT JOIN glpi_users u ON u.id = c.users_id "
      "LEFT JOIN glpi_computermodels m ON m.id = c.computermodels_id "
      "LEFT JOIN glpi_manufacturers f ON f.id = c.manufacturers_id "
      "LEFT JOIN glpi_computertypes t ON t.id = c.computertypes_id "
      "LEFT JOIN glpi_locations l ON l.id = c.locations_id "
      "LEFT JOIN glpi_states s ON s.id = c.states_id ")
ATIVOS = "c.is_deleted = 0 AND c.is_template = 0"
MEMORIA_MB = ("(SELECT SUM(dm.size) FROM glpi_items_devicememories dm WHERE dm.itemtype = 'Computer' "
              "AND dm.items_id = c.id AND dm.is_deleted = 0)")
PROCESSADOR = ("(SELECT GROUP_CONCAT(DISTINCT dp.designation SEPARATOR '; ') FROM glpi_items_deviceprocessors ip "
               "JOIN glpi_deviceprocessors dp ON dp.id = ip.deviceprocessors_id "
               "WHERE ip.itemtype = 'Computer' AND ip.items_id = c.id AND ip.is_deleted = 0)")
# disco C: (sistema); {} = totalsize ou freesize, em MB
DISCO_C = ("(SELECT MAX(dk.{}) FROM glpi_items_disks dk WHERE dk.itemtype = 'Computer' AND dk.items_id = c.id "
           "AND dk.is_deleted = 0 AND (SUBSTR(dk.mountpoint, 1, 2) = 'C:' OR SUBSTR(dk.name, 1, 2) = 'C:'))")
USUARIO = ("u.firstname", "u.realname", "u.name", "c.contact")
USUARIO_X = ("u.firstname", "u.realname", "u.name", "x.contact")


def _sql_tipo(chave: str) -> str:
    """SELECT de um tipo de equipamento (alias x), com as mesmas colunas para todos os tipos."""
    t = TIPOS[chave]
    p = t["prefixo"]
    if chave == "computador":
        extra = (SO.replace("c.id", "x.id"), "sistema")
    else:
        extra = t.get("extra", ("NULL", "detalhe"))
    inventario = "x.last_inventory_update" if t["inventario"] else "NULL"
    ips = ("(SELECT GROUP_CONCAT(DISTINCT ip.name SEPARATOR ',') FROM glpi_ipaddresses ip "
           f"WHERE ip.mainitemtype = '{t['itemtype']}' AND ip.mainitems_id = x.id AND ip.is_deleted = 0 "
           "AND ip.version = 4)")
    return (f"SELECT x.id, '{chave}' AS chave_tipo, '{t['rotulo']}' AS tipo, x.name AS equipamento, "
            f"{NOME_USUARIO} AS usuario, u.name AS login, x.contact AS ultimo_login, m.name AS modelo, "
            f"ty.name AS categoria, f.name AS fabricante, x.serial, x.otherserial AS patrimonio, "
            f"l.completename AS local, s.name AS status, {extra[0]} AS {extra[1]}, "
            f"{inventario} AS ultimo_inventario, {ips} AS ips "
            f"FROM {t['tabela']} x "
            "LEFT JOIN glpi_users u ON u.id = x.users_id "
            f"LEFT JOIN glpi_{p}models m ON m.id = x.{p}models_id "
            f"LEFT JOIN glpi_{p}types ty ON ty.id = x.{p}types_id "
            "LEFT JOIN glpi_manufacturers f ON f.id = x.manufacturers_id "
            "LEFT JOIN glpi_locations l ON l.id = x.locations_id "
            "LEFT JOIN glpi_states s ON s.id = x.states_id "
            "WHERE x.is_deleted = 0 AND x.is_template = 0")


SQL_PERSONALIZADO = (
    f"SELECT x.id, 'personalizado' AS chave_tipo, d.label AS tipo, d.system_name AS classe, x.name AS equipamento, "
    f"{NOME_USUARIO} AS usuario, u.name AS login, x.contact AS ultimo_login, m.name AS modelo, "
    "ty.name AS categoria, f.name AS fabricante, x.serial, x.otherserial AS patrimonio, "
    "l.completename AS local, s.name AS status, x.last_inventory_update AS ultimo_inventario "
    "FROM glpi_assets_assets x "
    "JOIN glpi_assets_assetdefinitions d ON d.id = x.assets_assetdefinitions_id AND d.is_active = 1 "
    "LEFT JOIN glpi_users u ON u.id = x.users_id "
    "LEFT JOIN glpi_assets_assetmodels m ON m.id = x.assets_assetmodels_id "
    "LEFT JOIN glpi_assets_assettypes ty ON ty.id = x.assets_assettypes_id "
    "LEFT JOIN glpi_manufacturers f ON f.id = x.manufacturers_id "
    "LEFT JOIN glpi_locations l ON l.id = x.locations_id "
    "LEFT JOIN glpi_states s ON s.id = x.states_id "
    "WHERE x.is_deleted = 0 AND x.is_template = 0")

AGRUPAR = {"sistema": "sistema", "modelo": "modelo", "fabricante": "fabricante", "local": "local",
           "status": "status", "categoria": "categoria"}

SQL_USUARIO = (
    f"SELECT u.id, u.name AS login, {NOME_USUARIO} AS nome, u.is_active AS ativo, u.is_deleted AS na_lixeira, "
    "(SELECT e.email FROM glpi_useremails e WHERE e.users_id = u.id ORDER BY e.is_default DESC LIMIT 1) AS email, "
    "u.last_login AS ultimo_login_glpi, g.completename AS grupo_padrao, l.completename AS local "
    "FROM glpi_users u "
    "LEFT JOIN glpi_groups g ON g.id = u.groups_id "
    "LEFT JOIN glpi_locations l ON l.id = u.locations_id ")


def _palavras(texto) -> list[str]:
    return [p for p in re.findall(r"[^\s,;]+", str(texto or "")) if p.lower() not in VAZIAS][:6]


def _contem(campos, texto):
    """Cada palavra do texto precisa aparecer em algum dos campos (o GLPI ignora maiúsculas e acentos)."""
    condicoes, parametros = [], []
    for p in _palavras(texto):
        condicoes.append("(" + " OR ".join(f"{c} LIKE %s" for c in campos) + ")")
        parametros += [f"%{p}%"] * len(campos)
    return condicoes, parametros


def _limpar(linha: dict) -> dict:
    saida = {}
    for k, v in linha.items():
        if v is None or v == "":
            continue
        if hasattr(v, "strftime"):
            v = v.strftime("%Y-%m-%d %H:%M") if hasattr(v, "hour") else v.strftime("%Y-%m-%d")
        saida[k] = v
    return saida


def _falso(valor) -> bool:
    return valor is False or str(valor).strip().lower() in ("false", "nao", "não", "0", "no")


def _verdadeiro(valor) -> bool:
    return valor is True or str(valor).strip().lower() in ("true", "sim", "1", "yes")


def _inteiro(valor, padrao):
    try:
        return int(float(valor))
    except (TypeError, ValueError):
        return padrao


def _prioridade(valor):
    """'alta' -> ('=', 4); 'alta ou maior' / 'alta+' -> ('>=', 4). None se não reconhecer."""
    texto = sem_acento(str(valor or "")).strip()
    if not texto:
        return None
    operador = ">=" if any(p in texto for p in ("ou mais", "ou maior", "ou acima", "+", "acima")) else "="
    for numero, nome in sorted(PRIORIDADE.items(), key=lambda x: -len(x[1])):
        if sem_acento(nome) in texto:
            return operador, numero
    if texto.isdigit() and 1 <= int(texto) <= 6:
        return operador, int(texto)
    return None


def _gb(valor):
    try:
        numero = float(str(valor).replace(",", ".").lower().replace("gb", "").strip())
    except (TypeError, ValueError):
        return None
    return numero if numero > 0 else None


def _data(valor):
    try:
        return date.fromisoformat(str(valor)[:10])
    except (TypeError, ValueError):
        return None


def _data_hora(valor):
    try:
        return datetime.fromisoformat(str(valor)[:19])
    except (TypeError, ValueError):
        return None


def _somar_meses(inicio: date, meses: int) -> date:
    ano, mes = divmod(inicio.month - 1 + meses, 12)
    ano, mes = inicio.year + ano, mes + 1
    dias = [31, 29 if ano % 4 == 0 and (ano % 100 or ano % 400 == 0) else 28,
            31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mes - 1]
    return date(ano, mes, min(inicio.day, dias))


def _ips(valor) -> list[str]:
    return sorted({ip.strip() for ip in str(valor or "").split(",")
                   if ip.strip() and not ip.strip().startswith(("127.", "169.254."))})


class Inventario:
    """`consultar(sql, parametros)` devolve uma lista de dicionários."""

    def __init__(self, consultar):
        self.consultar = consultar

    def _q(self, sql, parametros=()):
        return [_limpar(l) for l in self.consultar(sql, list(parametros))]

    # ---------- tipos de equipamento ----------

    def _personalizados(self) -> list[dict]:
        """Tipos de ativo personalizados do GLPI 11 (vazio se não houver ou sem permissão)."""
        try:
            return self._q("SELECT id, system_name, label FROM glpi_assets_assetdefinitions WHERE is_active = 1")
        except Exception:  # noqa: BLE001
            return []

    def _alvos(self, tipo):
        """(tipos padrão, ids de tipos personalizados) a consultar. None nos personalizados = todos."""
        if not tipo or sem_acento(tipo).strip() in ("todos", "todas", "tudo", "equipamento", "equipamentos", "ativos"):
            return list(TIPOS), None
        alvo = sem_acento(tipo).strip()
        personalizados = [d["id"] for d in self._personalizados()
                          if alvo.rstrip("s") in sem_acento(d.get("label", "")) or
                          alvo.rstrip("s") in sem_acento(d.get("system_name", ""))]
        if personalizados:
            return [], personalizados
        if alvo in TIPOS:
            return [alvo], []
        padrao = [k for k, t in TIPOS.items() if any(alvo.startswith(p) or p in alvo for p in t["palavras"])]
        if alvo in ("outros", "personalizado", "personalizados"):
            return [], None
        return (padrao or list(TIPOS)), ([] if padrao else None)

    def _equipamentos(self, tipos, personalizados, condicoes_x, parametros, limite=LIMITE_LINHAS + 1,
                      ordem="x.name"):
        linhas = []
        for chave in tipos:
            sql = _sql_tipo(chave) + "".join(f" AND {c}".replace("{itemtype}", TIPOS[chave]["itemtype"])
                                             for c in condicoes_x)
            linhas += self._q(f"{sql} ORDER BY {ordem} LIMIT {limite}", parametros)
        if personalizados != []:
            sql = SQL_PERSONALIZADO + "".join(f" AND {c}" for c in condicoes_x)
            extra = []
            if personalizados:
                sql += f" AND x.assets_assetdefinitions_id IN ({', '.join(str(int(i)) for i in personalizados)})"
            try:
                linhas += self._q(f"{sql} ORDER BY {ordem} LIMIT {limite}", parametros + extra)
            except Exception as e:  # noqa: BLE001 - sem permissão ou sem ativos personalizados
                log.debug("Ativos personalizados indisponíveis: %s", e)
        for l in linhas:
            if "ips" in l:
                l["ips"] = _ips(l["ips"]) or None
            if not l.get("ips"):
                l.pop("ips", None)
        return linhas

    def buscar_equipamentos(self, tipo=None, usuario=None, nome=None, serial=None, local=None, modelo=None,
                            sistema=None, ip=None):
        filtros = {k: v for k, v in dict(tipo=tipo, usuario=usuario, nome=nome, serial=serial, local=local,
                                         modelo=modelo, sistema=sistema, ip=ip).items() if v}
        tipos, personalizados = self._alvos(tipo)
        if not (set(filtros) - {"tipo"}) and (not tipo or len(tipos) == len(TIPOS)):
            return {"erro": "informe um filtro (usuário, nome, série, local, modelo) ou um tipo de equipamento"}
        if sistema:
            tipos, personalizados = ["computador"], []
        condicoes, parametros = [], []
        for campos, valor in ((USUARIO_X, usuario), (("x.name",), nome), (("x.serial", "x.otherserial"), serial),
                              (("l.completename",), local), (("m.name", "f.name"), modelo),
                              ((SO.replace("c.id", "x.id"),), sistema)):
            if valor:
                c, p = _contem(campos, valor)
                condicoes += c
                parametros += p
        if ip:
            ip = str(ip).strip()
            completo = re.fullmatch(r"\d{1,3}(\.\d{1,3}){3}", ip) is not None
            # {itemtype} é trocado pelo tipo de cada tabela em _equipamentos; ativos personalizados não têm IP
            condicoes.append("EXISTS (SELECT 1 FROM glpi_ipaddresses ipf WHERE ipf.mainitemtype = '{itemtype}' "
                             "AND ipf.mainitems_id = x.id AND ipf.is_deleted = 0 AND ipf.name "
                             + ("= %s)" if completo else "LIKE %s)"))
            parametros.append(ip if completo else ip + "%")
            personalizados = []
        linhas = self._equipamentos(tipos, personalizados, condicoes, parametros)
        por_tipo = {}
        for l in linhas:
            por_tipo[l["tipo"]] = por_tipo.get(l["tipo"], 0) + 1
        return {"filtros": filtros, "total": len(linhas[:LIMITE_LINHAS]), "total_e_minimo": len(linhas) > LIMITE_LINHAS,
                "por_tipo": por_tipo, "equipamentos": linhas[:LIMITE_LINHAS]}

    def contar_equipamentos(self, agrupar_por, tipo=None):
        agrupar = sem_acento(agrupar_por or "").strip()
        if agrupar in ("tipo_equipamento", "tipo de equipamento", "tipos"):
            grupos = []
            for chave, t in TIPOS.items():
                n = self._q(f"SELECT COUNT(*) AS n FROM {t['tabela']} WHERE is_deleted = 0 AND is_template = 0")
                if n and n[0].get("n"):
                    grupos.append({"grupo": t["rotulo"], "quantidade": n[0]["n"]})
            try:
                grupos += [{"grupo": l["label"], "quantidade": l["n"]} for l in self._q(
                    "SELECT d.label, COUNT(*) AS n FROM glpi_assets_assets x JOIN glpi_assets_assetdefinitions d "
                    "ON d.id = x.assets_assetdefinitions_id AND d.is_active = 1 "
                    "WHERE x.is_deleted = 0 AND x.is_template = 0 GROUP BY d.label")]
            except Exception:  # noqa: BLE001
                pass
            grupos.sort(key=lambda g: -g["quantidade"])
            return {"agrupado_por": "tipo de equipamento", "total": sum(g["quantidade"] for g in grupos), "grupos": grupos}
        if agrupar not in AGRUPAR:
            return {"erro": f"agrupar_por deve ser um de: tipo_equipamento, {', '.join(AGRUPAR)}"}
        tipos, personalizados = self._alvos(tipo or "computador")
        if agrupar == "sistema":
            tipos, personalizados = ["computador"], []
        partes = [f"SELECT {AGRUPAR[agrupar]} AS grupo FROM ({_sql_tipo(k)}) y" for k in tipos]
        if personalizados != []:
            filtro = (f" AND x.assets_assetdefinitions_id IN ({', '.join(str(int(i)) for i in personalizados)})"
                      if personalizados else "")
            partes.append(f"SELECT {AGRUPAR[agrupar]} AS grupo FROM ({SQL_PERSONALIZADO}{filtro}) y")
        try:
            linhas = self._q(f"SELECT grupo, COUNT(*) AS quantidade FROM ({' UNION ALL '.join(partes)}) z "
                             "GROUP BY grupo ORDER BY quantidade DESC LIMIT 60")
        except Exception:  # noqa: BLE001 - sem permissão nos personalizados: conta só os padrão
            partes = [f"SELECT {AGRUPAR[agrupar]} AS grupo FROM ({_sql_tipo(k)}) y" for k in tipos]
            linhas = self._q(f"SELECT grupo, COUNT(*) AS quantidade FROM ({' UNION ALL '.join(partes)}) z "
                             "GROUP BY grupo ORDER BY quantidade DESC LIMIT 60")
        for l in linhas:
            l.setdefault("grupo", "(não informado)")
        return {"agrupado_por": agrupar, "tipos": [TIPOS[k]["rotulo"] for k in tipos] or ["personalizados"],
                "total": sum(l["quantidade"] for l in linhas), "grupos": linhas}

    # ---------- computadores ----------

    def _achar_um(self, computador=None, usuario=None):
        """Devolve (computador, candidatos). Nome exato primeiro; senão, parte do nome, série ou usuário."""
        if computador:
            exato = self._q(f"SELECT {CAMPOS} {DE} WHERE {ATIVOS} AND (c.name = %s OR c.serial = %s "
                            f"OR c.otherserial = %s) LIMIT 2", [computador] * 3)
            if len(exato) == 1:
                return exato[0], []
            condicoes, parametros = _contem(("c.name", "c.serial", "c.otherserial"), computador)
        elif usuario:
            condicoes, parametros = _contem(USUARIO, usuario)
        else:
            return None, []
        achados = self._q(f"SELECT {CAMPOS} {DE} WHERE {ATIVOS} AND {' AND '.join(condicoes)} "
                          f"ORDER BY c.last_inventory_update DESC LIMIT 11", parametros)
        return (achados[0], []) if len(achados) == 1 else (None, achados)

    def _nao_achou(self, candidatos, computador, usuario):
        if candidatos:
            return {"erro": "mais de um corresponde. Pergunte ao técnico qual deles.", "candidatos": candidatos[:10]}
        return {"erro": f"nada encontrado para '{computador or usuario}'"}

    def _compra(self, itemtype, item_id) -> dict:
        linhas = self._q("SELECT ic.buy_date AS compra, ic.warranty_date AS inicio_garantia, "
                         "ic.warranty_duration AS meses_garantia, ic.warranty_info AS info_garantia, "
                         "sp.name AS fornecedor, ic.order_number AS pedido FROM glpi_infocoms ic "
                         "LEFT JOIN glpi_suppliers sp ON sp.id = ic.suppliers_id "
                         "WHERE ic.itemtype = %s AND ic.items_id = %s", [itemtype, item_id])
        return self._fim_garantia(linhas[0]) if linhas else {}

    @staticmethod
    def _fim_garantia(linha: dict) -> dict:
        meses = _inteiro(linha.get("meses_garantia"), 0)
        inicio = _data(linha.get("inicio_garantia")) or _data(linha.get("compra"))
        if meses == -1:
            linha["fim_garantia"] = "vitalícia"
        elif meses > 0 and inicio:
            fim = _somar_meses(inicio, meses)
            linha["fim_garantia"] = fim.isoformat()
            linha["garantia_vigente"] = "sim" if fim >= date.today() else "não"
        return linha

    def detalhes_computador(self, computador=None, usuario=None):
        pc, candidatos = self._achar_um(computador, usuario)
        if not pc:
            return self._nao_achou(candidatos, computador, usuario)
        i = pc["id"]
        extra = self._q("SELECT c.last_boot AS ultimo_boot, c.uuid FROM glpi_computers c WHERE c.id = %s", [i])
        pc.update(extra[0] if extra else {})
        ram = self._q("SELECT SUM(size) AS mb FROM glpi_items_devicememories "
                      "WHERE itemtype = 'Computer' AND items_id = %s AND is_deleted = 0", [i])
        if ram and ram[0].get("mb"):
            pc["memoria_gb"] = round(float(ram[0]["mb"]) / 1024, 1)
        pc["processador"] = [p["designation"] + (f" ({p['nbcores']} núcleos)" if p.get("nbcores") else "")
                             for p in self._q(
            "SELECT d.designation, ip.nbcores FROM glpi_items_deviceprocessors ip "
            "JOIN glpi_deviceprocessors d ON d.id = ip.deviceprocessors_id "
            "WHERE ip.itemtype = 'Computer' AND ip.items_id = %s AND ip.is_deleted = 0", [i]) if p.get("designation")]
        pc["discos"] = [{"disco": d.get("mountpoint") or d.get("name"),
                         "total_gb": round((d.get("totalsize") or 0) / 1024, 1),
                         "livre_gb": round((d.get("freesize") or 0) / 1024, 1)}
                        for d in self._q("SELECT name, mountpoint, totalsize, freesize FROM glpi_items_disks "
                                         "WHERE itemtype = 'Computer' AND items_id = %s AND is_deleted = 0 "
                                         "ORDER BY mountpoint", [i])]
        pc["ips"] = _ips(",".join(r.get("name", "") for r in self._q(
            "SELECT name FROM glpi_ipaddresses WHERE mainitemtype = 'Computer' AND mainitems_id = %s "
            "AND is_deleted = 0 AND version = 4", [i])))
        pc["mac"] = sorted({r["mac"] for r in self._q(
            "SELECT mac FROM glpi_networkports WHERE itemtype = 'Computer' AND items_id = %s AND is_deleted = 0", [i])
            if r.get("mac") and r["mac"] != "00:00:00:00:00:00"})
        n = self._q("SELECT COUNT(*) AS n FROM glpi_items_softwareversions "
                    "WHERE itemtype = 'Computer' AND items_id = %s AND is_deleted = 0", [i])
        pc["softwares_instalados"] = n[0].get("n", 0) if n else 0
        try:
            pc["compra_e_garantia"] = self._compra("Computer", i) or None
        except Exception:  # noqa: BLE001 - sem permissão em glpi_infocoms
            pass
        return {"computador": {k: v for k, v in pc.items() if v not in ([], None, {})}}

    def computadores_com_software(self, software, versao=None, instalado=True):
        cond_sw, par_sw = _contem(("sw.name",), software)
        if not cond_sw:
            return {"erro": "informe o nome do programa ou da atualização"}
        if versao:
            c, p = _contem(("sv.name",), versao)
            cond_sw += c
            par_sw += p
        filtro_sw = " AND ".join(cond_sw)
        encontrados = [r["software"] for r in self._q(
            "SELECT DISTINCT sw.name AS software FROM glpi_softwares sw "
            "JOIN glpi_softwareversions sv ON sv.softwares_id = sw.id "
            f"WHERE sw.is_deleted = 0 AND {filtro_sw} ORDER BY sw.name LIMIT 20", par_sw)]
        if not encontrados:
            return {"software": software, "erro": "nenhum programa com esse nome foi encontrado no inventário"}
        tem = ("EXISTS (SELECT 1 FROM glpi_items_softwareversions isv "
               "JOIN glpi_softwareversions sv ON sv.id = isv.softwareversions_id "
               "JOIN glpi_softwares sw ON sw.id = sv.softwares_id "
               f"WHERE isv.itemtype = 'Computer' AND isv.items_id = c.id AND isv.is_deleted = 0 "
               f"AND sw.is_deleted = 0 AND {filtro_sw})")
        if _falso(instalado):
            # só computadores que têm softwares inventariados: sem inventário, não dá para afirmar que falta
            inventariado = ("EXISTS (SELECT 1 FROM glpi_items_softwareversions i2 "
                            "WHERE i2.itemtype = 'Computer' AND i2.items_id = c.id AND i2.is_deleted = 0)")
            sql = f"SELECT {CAMPOS} {DE} WHERE {ATIVOS} AND {inventariado} AND NOT {tem}"
            situacao = "computadores que NÃO têm (considerando só os que têm softwares inventariados)"
        else:
            sql = (f"SELECT {CAMPOS}, (SELECT GROUP_CONCAT(DISTINCT CONCAT(sw.name, ' ', sv.name) SEPARATOR '; ') "
                   "FROM glpi_items_softwareversions isv "
                   "JOIN glpi_softwareversions sv ON sv.id = isv.softwareversions_id "
                   "JOIN glpi_softwares sw ON sw.id = sv.softwares_id "
                   f"WHERE isv.itemtype = 'Computer' AND isv.items_id = c.id AND isv.is_deleted = 0 "
                   f"AND sw.is_deleted = 0 AND {filtro_sw}) AS versao_instalada "
                   f"{DE} WHERE {ATIVOS} AND {tem}")
            par_sw = par_sw + par_sw
            situacao = "computadores que têm"
        linhas = self._q(f"{sql} ORDER BY c.name LIMIT {LIMITE_LINHAS + 1}", par_sw)
        return {"software": software, "versao": versao, "situacao": situacao,
                "programas_que_correspondem": encontrados, "total": len(linhas[:LIMITE_LINHAS]),
                "total_e_minimo": len(linhas) > LIMITE_LINHAS, "computadores": linhas[:LIMITE_LINHAS]}

    def softwares_do_computador(self, computador=None, usuario=None, filtro=None):
        pc, candidatos = self._achar_um(computador, usuario)
        if not pc:
            return self._nao_achou(candidatos, computador, usuario)
        condicoes, parametros = _contem(("sw.name",), filtro) if filtro else ([], [])
        linhas = self._q(
            "SELECT sw.name AS programa, sv.name AS versao, isv.date_install AS instalado_em "
            "FROM glpi_items_softwareversions isv "
            "JOIN glpi_softwareversions sv ON sv.id = isv.softwareversions_id "
            "JOIN glpi_softwares sw ON sw.id = sv.softwares_id "
            "WHERE isv.itemtype = 'Computer' AND isv.items_id = %s AND isv.is_deleted = 0 AND sw.is_deleted = 0 "
            + "".join(f" AND {c}" for c in condicoes) + f" ORDER BY sw.name LIMIT {LIMITE_LINHAS}",
            [pc["id"]] + parametros)
        return {"computador": pc, "filtro": filtro, "total": len(linhas), "softwares": linhas}

    def computadores_sem_inventario(self, dias=30):
        dias = max(_inteiro(dias, 30), 1)
        limite = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d %H:%M:%S")
        linhas = self._q(f"SELECT {CAMPOS} {DE} WHERE {ATIVOS} AND (c.last_inventory_update IS NULL "
                         f"OR c.last_inventory_update < %s) ORDER BY c.last_inventory_update "
                         f"LIMIT {LIMITE_LINHAS + 1}", [limite])
        nunca = [l["computador"] for l in linhas if not l.get("ultimo_inventario")]
        return {"dias": dias, "total": len(linhas[:LIMITE_LINHAS]), "total_e_minimo": len(linhas) > LIMITE_LINHAS,
                "nunca_inventariados": len(nunca),
                "observacao_status": "inclui computadores em estoque/descartados se o status não estiver atualizado",
                "computadores": linhas[:LIMITE_LINHAS]}

    def discos_com_pouco_espaco(self, percentual_livre=10):
        pct = min(max(_inteiro(percentual_livre, 10), 1), 99)
        linhas = self._q(
            f"SELECT {CAMPOS}, d.mountpoint AS disco, d.totalsize AS total_mb, d.freesize AS livre_mb {DE} "
            "JOIN glpi_items_disks d ON d.itemtype = 'Computer' AND d.items_id = c.id AND d.is_deleted = 0 "
            # partições pequenas (recuperação, EFI, ~1 GB) vivem quase cheias e não interessam
            f"WHERE {ATIVOS} AND d.totalsize >= {DISCO_MINIMO_MB} AND d.freesize * 100.0 / d.totalsize < %s "
            f"ORDER BY d.freesize * 100.0 / d.totalsize LIMIT {LIMITE_LINHAS + 1}", [pct])
        for l in linhas:
            total, livre = float(l.pop("total_mb", 0) or 0), float(l.pop("livre_mb", 0) or 0)
            l["disco_total_gb"], l["disco_livre_gb"] = round(total / 1024, 1), round(livre / 1024, 1)
            l["disco_livre_pct"] = round(livre * 100 / total, 1) if total else 0
        return {"percentual_livre_menor_que": pct, "total": len(linhas[:LIMITE_LINHAS]),
                "total_e_minimo": len(linhas) > LIMITE_LINHAS, "computadores": linhas[:LIMITE_LINHAS]}

    def computadores_sem_reiniciar(self, dias=30):
        dias = max(_inteiro(dias, 30), 1)
        limite = (datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d %H:%M:%S")
        # só conta quem enviou inventário DEPOIS do limite: o agente confirmou que a máquina está ligada e
        # que o último boot é antigo. Quem não envia inventário há tempo pode estar desligado (fica à parte).
        base = (f"{DE} WHERE {ATIVOS} AND c.last_boot IS NOT NULL AND c.last_boot < %s "
                "AND c.last_inventory_update >= %s")
        total = self._q(f"SELECT COUNT(*) AS n {base}", [limite, limite])
        linhas = self._q(f"SELECT {CAMPOS}, c.last_boot AS ultimo_boot {base} ORDER BY c.last_boot "
                         f"LIMIT {LIMITE_LINHAS}", [limite, limite])
        parados = self._q(f"SELECT COUNT(*) AS n FROM glpi_computers c WHERE {ATIVOS} AND c.last_boot < %s "
                          "AND (c.last_inventory_update IS NULL OR c.last_inventory_update < %s)", [limite, limite])
        agora = datetime.now()
        for l in linhas:
            boot = _data_hora(l.get("ultimo_boot"))
            if boot:
                l["dias_sem_reiniciar"] = (agora - boot).days
        sem = self._q(f"SELECT COUNT(*) AS n FROM glpi_computers c WHERE {ATIVOS} AND c.last_boot IS NULL")
        return {"dias": dias, "total": total[0].get("n", len(linhas)) if total else len(linhas),
                "sem_ultimo_boot_no_inventario": sem[0].get("n", 0) if sem else 0,
                "fora_da_conta_sem_inventario_recente": parados[0].get("n", 0) if parados else 0,
                "observacao": "a lista só tem computadores que enviaram inventário nos últimos dias (estão ligados) "
                              "e cujo último boot é antigo. 'fora_da_conta_sem_inventario_recente' são computadores "
                              "que não enviam inventário desde antes do limite: podem estar desligados ou fora da "
                              "rede, então não dá para dizer se reiniciaram (veja computadores_sem_inventario)",
                "computadores": linhas}

    def computadores_por_hardware(self, memoria_menor_que_gb=None, memoria_minima_gb=None, processador=None,
                                  local=None, sistema=None, disco_menor_que_gb=None, disco_minimo_gb=None):
        menor, minima = _gb(memoria_menor_que_gb), _gb(memoria_minima_gb)
        disco_menor, disco_minimo = _gb(disco_menor_que_gb), _gb(disco_minimo_gb)
        if menor is None and minima is None and disco_menor is None and disco_minimo is None and not processador:
            return {"erro": "informe a memória, o tamanho do disco ou o processador"}
        condicoes, parametros = [], []
        for campos, valor in ((("l.completename",), local), ((SO,), sistema), ((PROCESSADOR,), processador)):
            if valor:
                c, p = _contem(campos, valor)
                condicoes += c
                parametros += p
        interno = (f"SELECT {CAMPOS}, {MEMORIA_MB} AS memoria_mb, {PROCESSADOR} AS processador, "
                   f"{DISCO_C.format('totalsize')} AS disco_c_mb, {DISCO_C.format('freesize')} AS disco_c_livre_mb {DE} "
                   f"WHERE {ATIVOS}" + "".join(f" AND {c}" for c in condicoes))
        filtro, par_filtro = [], []
        if menor is not None:
            filtro.append("y.memoria_mb < %s")
            par_filtro.append(round(menor * 1024))
        if minima is not None:
            filtro.append("y.memoria_mb >= %s")
            par_filtro.append(round(minima * 1024))
        if disco_menor is not None:
            filtro.append("y.disco_c_mb < %s")
            par_filtro.append(round(disco_menor * 1024))
        if disco_minimo is not None:
            filtro.append("y.disco_c_mb >= %s")
            par_filtro.append(round(disco_minimo * 1024))
        onde = " AND ".join(filtro) or "1 = 1"
        todos = parametros + par_filtro
        total = self._q(f"SELECT COUNT(*) AS n FROM ({interno}) y WHERE {onde}", todos)
        ordem = "y.disco_c_mb" if (disco_menor is not None or disco_minimo is not None) else "y.memoria_mb"
        linhas = self._q(f"SELECT * FROM ({interno}) y WHERE {onde} ORDER BY {ordem}, y.computador "
                         f"LIMIT {LIMITE_LINHAS}", todos)
        for l in linhas:
            for origem, destino in (("memoria_mb", "memoria_gb"), ("disco_c_mb", "disco_c_gb"),
                                    ("disco_c_livre_mb", "disco_c_livre_gb")):
                mb = l.pop(origem, None)
                if mb:
                    l[destino] = round(float(mb) / 1024, 1)
        resultado = {"filtros": {k: v for k, v in dict(memoria_menor_que_gb=menor, memoria_minima_gb=minima,
                                                       disco_menor_que_gb=disco_menor, disco_minimo_gb=disco_minimo,
                                                       processador=processador, local=local, sistema=sistema).items()
                                 if v is not None and v != ""},
                     "total": total[0].get("n", 0) if total else len(linhas), "computadores": linhas}
        if menor is not None or minima is not None:
            # sem memória no inventário: não dá para dizer se atende ao filtro
            sem = self._q(f"SELECT COUNT(*) AS n FROM ({interno}) y WHERE y.memoria_mb IS NULL", parametros)
            resultado["sem_memoria_no_inventario"] = sem[0].get("n", 0) if sem else 0
            resultado["observacao"] = ("computadores sem memória no inventário (agente não enviou) não entram "
                                       "na lista; veja sem_memoria_no_inventario")
        if disco_menor is not None or disco_minimo is not None:
            sem = self._q(f"SELECT COUNT(*) AS n FROM ({interno}) y WHERE y.disco_c_mb IS NULL", parametros)
            resultado["sem_disco_c_no_inventario"] = sem[0].get("n", 0) if sem else 0
        return resultado

    # ---------- garantias ----------

    def garantias(self, tipo=None, nome=None, usuario=None, vencendo_em_dias=None, vencidas=None,
                  comprados_antes_de=None, idade_minima_anos=None):
        tipos, _ = self._alvos(tipo)
        hoje = date.today()
        dias = _inteiro(vencendo_em_dias, None) if vencendo_em_dias not in (None, "") else None
        antes = _data(comprados_antes_de)
        if antes is None and re.fullmatch(r"\s*\d{4}\s*", str(comprados_antes_de or "")):
            antes = date(int(comprados_antes_de), 1, 1)  # "antes de 2020"
        anos = _gb(idade_minima_anos)  # número decimal positivo
        if anos is not None:
            limite_idade = hoje - timedelta(days=round(anos * 365.25))
            antes = min(antes, limite_idade + timedelta(days=1)) if antes else limite_idade + timedelta(days=1)
        por_compra = antes is not None
        linhas = []
        for chave in tipos:
            t = TIPOS[chave]
            condicoes, parametros = [], [t["itemtype"]]
            for campos, valor in ((USUARIO_X, usuario), (("x.name", "x.serial", "x.otherserial"), nome)):
                if valor:
                    c, p = _contem(campos, valor)
                    condicoes += c
                    parametros += p
            linhas += [dict(l, tipo=t["rotulo"], chave_tipo=chave) for l in self._q(
                f"SELECT x.id, x.name AS equipamento, {NOME_USUARIO} AS usuario, ic.id AS ic_id, ic.buy_date AS compra, "
                "ic.warranty_date AS inicio_garantia, ic.warranty_duration AS meses_garantia, "
                "ic.warranty_info AS info_garantia, sp.name AS fornecedor "
                # LEFT JOIN: equipamento sem nenhuma informação financeira também conta como "sem data"
                f"FROM {t['tabela']} x LEFT JOIN glpi_infocoms ic ON ic.itemtype = %s AND ic.items_id = x.id "
                "LEFT JOIN glpi_users u ON u.id = x.users_id LEFT JOIN glpi_suppliers sp ON sp.id = ic.suppliers_id "
                "WHERE x.is_deleted = 0 AND x.is_template = 0" + "".join(f" AND {c}" for c in condicoes)
                + " LIMIT 5000", parametros)]
        saida, sem_informacao, sem_compra = [], 0, 0
        for l in linhas:
            sem_financeiro = l.pop("ic_id", None) is None
            if sem_financeiro and not por_compra and not (nome or usuario):
                sem_informacao += 1  # nem aba Gestão preenchida: só entra na contagem
                continue
            self._fim_garantia(l)
            compra = _data(l.get("compra"))
            if compra:
                l["idade_anos"] = round((hoje - compra).days / 365.25, 1)
            if por_compra:
                if not compra:
                    sem_compra += 1
                    continue
                if compra >= antes:
                    continue
                if dias is None and not _verdadeiro(vencidas):
                    saida.append(l)
                    continue
            fim = _data(l.get("fim_garantia"))
            if not fim and l.get("fim_garantia") != "vitalícia":
                sem_informacao += 1
                if dias is not None or _verdadeiro(vencidas):
                    continue
            if dias is not None and not (fim and hoje <= fim <= hoje + timedelta(days=dias)):
                continue
            if _verdadeiro(vencidas) and not (fim and fim < hoje):
                continue
            saida.append(l)
        if por_compra:
            saida.sort(key=lambda l: l.get("compra") or "9999")
        else:
            saida.sort(key=lambda l: l.get("fim_garantia") or "9999")
        resultado = {"hoje": hoje.isoformat(),
                     "filtro": {k: v for k, v in dict(tipo=tipo, nome=nome, usuario=usuario, vencendo_em_dias=dias,
                                                      vencidas=_verdadeiro(vencidas) or None,
                                                      comprados_antes_de=antes.isoformat() if antes else None,
                                                      idade_minima_anos=anos).items() if v not in (None, "")},
                     "total": len(saida), "sem_data_de_garantia_cadastrada": sem_informacao,
                     "equipamentos": saida[:LIMITE_LINHAS]}
        if por_compra:
            resultado["sem_data_de_compra_cadastrada"] = sem_compra
            resultado["observacao"] = ("só entram equipamentos com data de compra cadastrada no GLPI "
                                       "(Gestão > Informações financeiras)")
        avaliados = len(linhas)
        sem_dado = sem_compra if por_compra else sem_informacao
        if avaliados and not saida and sem_dado >= avaliados * 0.9:
            # quase nada tem a data: "nenhum tem mais de 5 anos" seria enganoso
            resultado["aviso_sem_dados"] = (
                f"{sem_dado} de {avaliados} equipamentos não têm a data de "
                f"{'compra' if por_compra else 'garantia'} cadastrada no GLPI (Gestão > Informações financeiras)")
        return resultado

    # ---------- usuários ----------

    def info_usuario(self, usuario):
        condicoes, parametros = _contem(("u.firstname", "u.realname", "u.name"), usuario)
        if not condicoes:
            return {"erro": "informe o nome ou login do usuário"}
        achados = self._q(f"{SQL_USUARIO} WHERE {' AND '.join(condicoes)} "
                          "ORDER BY u.is_deleted, u.is_active DESC, u.name LIMIT 11", parametros)
        for a in achados:
            a["ativo"] = "sim" if a.get("ativo") else "não"
            a["na_lixeira"] = "sim" if a.get("na_lixeira") else "não"
        if not achados:
            return {"erro": f"nenhum usuário encontrado para '{usuario}'"}
        if len(achados) > 1:
            exato = [a for a in achados if sem_acento(a.get("login", "")) == sem_acento(usuario)
                     or sem_acento(a.get("nome", "")) == sem_acento(usuario)]
            if len(exato) != 1:
                return {"erro": "mais de um usuário corresponde. Pergunte ao técnico qual deles.",
                        "candidatos": achados[:10]}
            achados = exato
        u = achados[0]
        i = u["id"]
        extra = self._q(
            "SELECT u.phone AS telefone, u.phone2 AS telefone2, u.mobile AS celular, u.registration_number AS matricula, "
            "ut.name AS cargo, uc.name AS categoria, u.authtype, u.date_creation AS criado_em, "
            "u.begin_date AS valido_desde, u.end_date AS valido_ate, "
            "TRIM(CONCAT(COALESCE(sup.firstname, ''), ' ', COALESCE(sup.realname, ''))) AS supervisor "
            "FROM glpi_users u LEFT JOIN glpi_usertitles ut ON ut.id = u.usertitles_id "
            "LEFT JOIN glpi_usercategories uc ON uc.id = u.usercategories_id "
            "LEFT JOIN glpi_users sup ON sup.id = u.users_id_supervisor WHERE u.id = %s", [i])
        if extra:
            e = extra[0]
            if "authtype" in e:
                e["autenticacao"] = AUTENTICACAO.get(e.pop("authtype"), "outra")
            u.update(e)
        u["emails"] = [r["email"] + (" (padrão)" if r.get("is_default") else "") for r in self._q(
            "SELECT email, is_default FROM glpi_useremails WHERE users_id = %s ORDER BY is_default DESC", [i])
            if r.get("email")]
        u.pop("email", None)
        u["grupos"] = [r["grupo"] + (" (responsável)" if r.get("is_manager") else "") for r in self._q(
            "SELECT g.completename AS grupo, gu.is_manager FROM glpi_groups_users gu "
            "JOIN glpi_groups g ON g.id = gu.groups_id WHERE gu.users_id = %s ORDER BY g.completename", [i])
            if r.get("grupo")]
        u["perfis"] = [r["name"] for r in self._q(
            "SELECT DISTINCT p.name FROM glpi_profiles_users pu JOIN glpi_profiles p ON p.id = pu.profiles_id "
            "WHERE pu.users_id = %s ORDER BY p.name", [i]) if r.get("name")]
        equipamentos = []
        for chave, t in TIPOS.items():
            equipamentos += [f"{t['rotulo']}: {r['name']}" for r in self._q(
                f"SELECT name FROM {t['tabela']} WHERE users_id = %s AND is_deleted = 0 AND is_template = 0 "
                "ORDER BY name LIMIT 50", [i]) if r.get("name")]
        try:
            equipamentos += [f"{r['label']}: {r['name']}" for r in self._q(
                "SELECT d.label, x.name FROM glpi_assets_assets x JOIN glpi_assets_assetdefinitions d "
                "ON d.id = x.assets_assetdefinitions_id AND d.is_active = 1 "
                "WHERE x.users_id = %s AND x.is_deleted = 0 AND x.is_template = 0", [i]) if r.get("name")]
        except Exception:  # noqa: BLE001
            pass
        u["equipamentos"] = equipamentos
        n = self._q("SELECT COUNT(DISTINCT t.id) AS n FROM glpi_tickets_users tu JOIN glpi_tickets t "
                    "ON t.id = tu.tickets_id WHERE tu.users_id = %s AND tu.type = 1 AND t.status < 5 "
                    "AND t.is_deleted = 0", [i])
        u["chamados_abertos"] = n[0].get("n", 0) if n else 0
        return {"usuario": {k: v for k, v in u.items() if v not in ([], None)}}

    def listar_usuarios(self, grupo=None, perfil=None, local=None, cargo=None, ativo=None, sem_login_ha_dias=None):
        condicoes, parametros = ["u.is_deleted = 0"], []
        if grupo:
            c, p = _contem(("g2.completename",), grupo)
            condicoes.append("EXISTS (SELECT 1 FROM glpi_groups_users gu JOIN glpi_groups g2 ON g2.id = gu.groups_id "
                             f"WHERE gu.users_id = u.id AND {' AND '.join(c)})")
            parametros += p
        if perfil:
            c, p = _contem(("p.name",), perfil)
            condicoes.append("EXISTS (SELECT 1 FROM glpi_profiles_users pu JOIN glpi_profiles p ON p.id = pu.profiles_id "
                             f"WHERE pu.users_id = u.id AND {' AND '.join(c)})")
            parametros += p
        if local:
            c, p = _contem(("l.completename",), local)
            condicoes += c
            parametros += p
        if cargo:
            c, p = _contem(("ut.name",), cargo)
            condicoes.append(f"EXISTS (SELECT 1 FROM glpi_usertitles ut WHERE ut.id = u.usertitles_id AND {' AND '.join(c)})")
            parametros += p
        if ativo is not None and ativo != "":
            condicoes.append("u.is_active = 0" if _falso(ativo) else "u.is_active = 1")
        if sem_login_ha_dias not in (None, ""):
            dias = max(_inteiro(sem_login_ha_dias, 90), 1)
            condicoes.append("(u.last_login IS NULL OR u.last_login < %s)")
            parametros.append((datetime.now() - timedelta(days=dias)).strftime("%Y-%m-%d %H:%M:%S"))
        if len(condicoes) == 1:
            return {"erro": "informe pelo menos um filtro (grupo, perfil, local, cargo, ativo ou dias sem login)"}
        linhas = self._q(f"{SQL_USUARIO} WHERE {' AND '.join(condicoes)} ORDER BY u.realname, u.firstname "
                         f"LIMIT {LIMITE_LINHAS + 1}", parametros)
        for l in linhas:
            l["ativo"] = "sim" if l.get("ativo") else "não"
            l.pop("na_lixeira", None)
            if not str(l.get("nome") or "").strip():
                l["nome"] = l.get("login") or "(sem nome)"  # contas como "glpi": sem nome, a IA pulava a linha
            if not l.get("ultimo_login_glpi"):
                l["ultimo_login_glpi"] = "nunca entrou"
        mais = len(linhas) > LIMITE_LINHAS
        linhas = linhas[:LIMITE_LINHAS]
        resultado = {"filtros": {k: v for k, v in dict(grupo=grupo, perfil=perfil, local=local, cargo=cargo, ativo=ativo,
                                                       sem_login_ha_dias=sem_login_ha_dias).items() if v not in (None, "")},
                     "total": len(linhas), "total_e_minimo": mais,
                     "ativos": sum(1 for l in linhas if l["ativo"] == "sim"),
                     "inativos": sum(1 for l in linhas if l["ativo"] != "sim"),
                     "usuarios": linhas}
        if sem_login_ha_dias not in (None, ""):
            # sem isto a IA achava que só os inativos estavam "sem entrar" (confundia "ativo" com login)
            nunca = sum(1 for l in linhas if l["ultimo_login_glpi"] == "nunca entrou")
            resultado["resumo"] = (
                f"TODOS os {len(linhas)} usuários desta lista estão há mais de {dias} dias sem entrar no GLPI "
                f"({nunca} nunca entraram). O campo \"ativo\" diz só se a conta está habilitada, não tem relação com o login.")
        return resultado

    # ---------- chamados ----------

    def _achar_equipamento(self, nome):
        """Equipamento de qualquer tipo pelo nome, série ou patrimônio: (linha, candidatos)."""
        exatos = self._equipamentos(list(TIPOS), [], ["(x.name = %s OR x.serial = %s OR x.otherserial = %s)"],
                                    [nome] * 3, limite=3)
        if len(exatos) == 1:
            return exatos[0], []
        c, p = _contem(("x.name", "x.serial", "x.otherserial"), nome)
        achados = self._equipamentos(list(TIPOS), [], c, p, limite=11)
        return (achados[0], []) if len(achados) == 1 else (None, achados)

    def chamados_de(self, usuario=None, equipamento=None, computador=None, apenas_abertos=True):
        abertos = not _falso(apenas_abertos)
        filtro_status = " AND t.status < 5" if abertos else ""
        equipamento = equipamento or computador
        if equipamento:
            item, candidatos = self._achar_equipamento(equipamento)
            if not item:
                return self._nao_achou(candidatos, equipamento, None)
            sql = ("SELECT t.id, t.name AS titulo, t.status, t.date AS aberto_em, t.solvedate AS solucionado_em "
                   "FROM glpi_items_tickets it JOIN glpi_tickets t ON t.id = it.tickets_id "
                   f"WHERE it.itemtype = %s AND it.items_id = %s AND t.is_deleted = 0{filtro_status} "
                   "ORDER BY t.date DESC LIMIT 30")
            linhas = self._q(sql, [TIPOS[item["chave_tipo"]]["itemtype"], item["id"]])
            sobre = {"equipamento": item["equipamento"], "tipo": item["tipo"]}
        elif usuario:
            condicoes, parametros = _contem(("u.firstname", "u.realname", "u.name"), usuario)
            sql = ("SELECT DISTINCT t.id, t.name AS titulo, t.status, t.date AS aberto_em, "
                   f"t.solvedate AS solucionado_em, {NOME_USUARIO} AS requerente "
                   "FROM glpi_tickets_users tu JOIN glpi_tickets t ON t.id = tu.tickets_id "
                   "JOIN glpi_users u ON u.id = tu.users_id "
                   f"WHERE tu.type = 1 AND t.is_deleted = 0{filtro_status} AND {' AND '.join(condicoes)} "
                   "ORDER BY t.date DESC LIMIT 30")
            linhas, sobre = self._q(sql, parametros), {"usuario": usuario}
        else:
            return {"erro": "informe o usuário ou o equipamento"}
        for l in linhas:
            l["status"] = STATUS_CHAMADO.get(l.get("status"), l.get("status"))
        return {**sobre, "apenas_abertos": abertos, "total": len(linhas), "chamados": linhas}

    # ---------- estatísticas de chamados ----------

    def _filtro_chamados(self, data_inicio=None, data_fim=None, contar_por_data="abertura", categoria=None,
                         tecnico=None, grupo_tecnico=None, requerente=None, status=None, tipo=None, origem=None,
                         local=None, sem_atribuicao=None, prioridade=None, texto=None, equipamento=None):
        """WHERE comum à contagem e à lista de chamados (alias t, c = categoria, l = local, rt = origem).
        Se o equipamento pedido não existir (ou for ambíguo), devolve {"nao_achou": resposta pronta}."""
        item = None
        if equipamento:
            item, candidatos = self._achar_equipamento(equipamento)
            if not item:
                return {"nao_achou": self._nao_achou(candidatos, equipamento, None)}
        por_solucao = sem_acento(contar_por_data or "").startswith(("solu", "resol", "fech"))
        campo = "t.solvedate" if por_solucao else "t.date"
        inicio, fim = _data(data_inicio), _data(data_fim)
        if inicio and not fim:
            fim = date.today()
        if inicio and fim and fim < inicio:
            inicio, fim = fim, inicio
        condicoes, parametros = ["t.is_deleted = 0"], []
        if inicio:
            condicoes.append(f"{campo} >= %s")
            parametros.append(f"{inicio.isoformat()} 00:00:00")
        if fim:
            condicoes.append(f"{campo} < %s")
            parametros.append(f"{(fim + timedelta(days=1)).isoformat()} 00:00:00")
        if por_solucao:
            condicoes.append("t.solvedate IS NOT NULL")

        def pessoa(tabela_tipo, valor, campos_nome, juncao):
            c, p = _contem(campos_nome, valor)
            condicoes.append(f"EXISTS ({juncao} AND {' AND '.join(c)})")
            parametros.extend(p)

        if categoria:
            c, p = _contem(("c.completename",), categoria)
            condicoes += c
            parametros += p
        if tecnico:
            pessoa(2, tecnico, ("u2.firstname", "u2.realname", "u2.name"),
                   "SELECT 1 FROM glpi_tickets_users tu JOIN glpi_users u2 ON u2.id = tu.users_id "
                   "WHERE tu.tickets_id = t.id AND tu.type = 2")
        if requerente:
            pessoa(1, requerente, ("u3.firstname", "u3.realname", "u3.name"),
                   "SELECT 1 FROM glpi_tickets_users tr JOIN glpi_users u3 ON u3.id = tr.users_id "
                   "WHERE tr.tickets_id = t.id AND tr.type = 1")
        if grupo_tecnico:
            pessoa(2, grupo_tecnico, ("g2.completename",),
                   "SELECT 1 FROM glpi_groups_tickets gt JOIN glpi_groups g2 ON g2.id = gt.groups_id "
                   "WHERE gt.tickets_id = t.id AND gt.type = 2")
        agora = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        filtro_status = sem_acento(status or "").strip()
        if filtro_status:
            grupos_status = {"abert": "t.status < 5", "nov": "t.status = 1", "em atend": "t.status IN (2, 3)",
                             "atend": "t.status IN (2, 3)", "pend": "t.status = 4", "soluc": "t.status = 5",
                             "fech": "t.status = 6", "resolv": "t.status IN (5, 6)"}
            if filtro_status.startswith("atras"):
                condicoes.append("(t.time_to_resolve IS NOT NULL AND ((t.solvedate IS NULL AND t.time_to_resolve < %s) "
                                 "OR t.solvedate > t.time_to_resolve))")
                parametros.append(agora)
            else:
                condicao = next((v for k, v in grupos_status.items() if filtro_status.startswith(k)), None)
                if condicao:
                    condicoes.append(condicao)
        if tipo:
            condicoes.append("t.type = 1" if sem_acento(tipo).startswith("incid") else "t.type = 2")
        for campos, valor in ((("rt.name",), origem), (("l.completename",), local), (("t.name",), texto)):
            if valor:
                c, p = _contem(campos, valor)
                condicoes += c
                parametros += p
        if _verdadeiro(sem_atribuicao):
            condicoes.append("NOT EXISTS (SELECT 1 FROM glpi_tickets_users ta WHERE ta.tickets_id = t.id AND ta.type = 2)")
            condicoes.append("NOT EXISTS (SELECT 1 FROM glpi_groups_tickets ga WHERE ga.tickets_id = t.id AND ga.type = 2)")
        nivel = _prioridade(prioridade)
        if nivel:
            condicoes.append(f"t.priority {nivel[0]} %s")
            parametros.append(nivel[1])
        if item:
            condicoes.append("EXISTS (SELECT 1 FROM glpi_items_tickets it WHERE it.tickets_id = t.id "
                             "AND it.itemtype = %s AND it.items_id = %s)")
            parametros += [TIPOS[item["chave_tipo"]]["itemtype"], item["id"]]
        filtros = {k: v for k, v in dict(categoria=categoria, tecnico=tecnico, grupo_tecnico=grupo_tecnico,
                                         requerente=requerente, status=status, tipo=tipo, origem=origem, local=local,
                                         sem_atribuicao=True if _verdadeiro(sem_atribuicao) else None,
                                         prioridade=prioridade, texto_no_titulo=texto,
                                         equipamento=f"{item['equipamento']} ({item['tipo']})" if item else None
                                         ).items() if v}
        return {"condicoes": condicoes, "parametros": parametros, "inicio": inicio, "fim": fim,
                "por_solucao": por_solucao, "agora": agora, "filtros": filtros}

    def estatisticas_chamados(self, data_inicio=None, data_fim=None, contar_por_data="abertura", categoria=None,
                              tecnico=None, grupo_tecnico=None, requerente=None, status=None, tipo=None, origem=None,
                              local=None, agrupar_por=None, sem_atribuicao=None, prioridade=None, texto=None,
                              equipamento=None):
        f = self._filtro_chamados(data_inicio, data_fim, contar_por_data, categoria, tecnico, grupo_tecnico,
                                  requerente, status, tipo, origem, local, sem_atribuicao, prioridade, texto,
                                  equipamento)
        if "nao_achou" in f:
            return f["nao_achou"]
        condicoes, parametros, inicio, fim = f["condicoes"], f["parametros"], f["inicio"], f["fim"]
        por_solucao, agora = f["por_solucao"], f["agora"]
        linhas = self._q(
            "SELECT t.id, t.name AS titulo, t.date AS aberto_em, t.solvedate AS solucionado_em, t.status, t.type, "
            "t.priority, t.time_to_resolve AS prazo, t.solve_delay_stat AS tempo_solucao_s, "
            "c.completename AS categoria, l.completename AS local, rt.name AS origem "
            "FROM glpi_tickets t LEFT JOIN glpi_itilcategories c ON c.id = t.itilcategories_id "
            "LEFT JOIN glpi_locations l ON l.id = t.locations_id "
            "LEFT JOIN glpi_requesttypes rt ON rt.id = t.requesttypes_id "
            f"WHERE {' AND '.join(condicoes)} ORDER BY t.date DESC LIMIT 200000", parametros)

        def horas(l):
            if not l.get("solucionado_em"):
                return None
            segundos = _inteiro(l.get("tempo_solucao_s"), 0)
            if segundos <= 0:
                a, s = _data_hora(l.get("aberto_em")), _data_hora(l.get("solucionado_em"))
                segundos = (s - a).total_seconds() if a and s else 0
            return segundos / 3600 if segundos > 0 else None

        def atrasado(l):
            prazo = l.get("prazo")
            if not prazo:
                return None
            return (l.get("solucionado_em") or agora) > prazo

        def resumo(grupo):
            tempos = sorted(h for h in (horas(l) for l in grupo) if h is not None)
            saida = {"quantidade": len(grupo), "abertos": sum(1 for l in grupo if _inteiro(l.get("status"), 0) < 5)}
            if tempos:
                saida["tempo_medio_solucao_horas"] = round(sum(tempos) / len(tempos), 1)
                saida["tempo_mediano_solucao_horas"] = round(tempos[len(tempos) // 2], 1)
                for nome in ("medio", "mediano"):
                    h = saida[f"tempo_{nome}_solucao_horas"]
                    if h >= 48:  # o modelo erra a conta: já vai em dias
                        saida[f"tempo_{nome}_solucao_dias"] = round(h / 24, 1)
            return saida

        geral = resumo(linhas)
        por_status, por_tipo = {}, {}
        for l in linhas:
            rotulo = STATUS_CHAMADO.get(_inteiro(l.get("status"), 0), str(l.get("status")))
            por_status[rotulo] = por_status.get(rotulo, 0) + 1
            rotulo = TIPO_CHAMADO.get(_inteiro(l.get("type"), 0), "Outro")
            por_tipo[rotulo] = por_tipo.get(rotulo, 0) + 1
        com_prazo = [l for l in linhas if l.get("prazo")]
        atrasados = sum(1 for l in com_prazo if atrasado(l))
        resultado = {
            "periodo": {"inicio": inicio.isoformat() if inicio else "início do histórico",
                        "fim": fim.isoformat() if fim else date.today().isoformat(),
                        "contado_pela_data_de": "solução" if por_solucao else "abertura"},
            "filtros": f["filtros"],
            "total": len(linhas), "por_status": por_status, "por_tipo": por_tipo,
            "sla": {"com_prazo_definido": len(com_prazo), "fora_do_prazo": atrasados,
                    "dentro_do_prazo": len(com_prazo) - atrasados},
            **{k: v for k, v in geral.items() if k.startswith("tempo")},
        }
        if not linhas:
            resultado.update(self._pessoas_inexistentes(tecnico, requerente))

        if agrupar_por:
            chave = sem_acento(agrupar_por).strip().replace(" ", "_")
            grupos = {}
            if chave in ("tecnico", "grupo_tecnico", "requerente"):
                nomes = self._nomes_por_chamado(chave, [l["id"] for l in linhas])
                vazio = {"tecnico": "(sem técnico)", "grupo_tecnico": "(sem grupo)", "requerente": "(sem requerente)"}[chave]
                for l in linhas:
                    for nome in nomes.get(l["id"]) or [vazio]:
                        grupos.setdefault(nome, []).append(l)
                if chave != "requerente":
                    resultado["observacao_grupos"] = "chamados com mais de um técnico/grupo contam para cada um"
            else:
                def valor(l):
                    if chave == "status":
                        return STATUS_CHAMADO.get(_inteiro(l.get("status"), 0), "?")
                    if chave == "tipo":
                        return TIPO_CHAMADO.get(_inteiro(l.get("type"), 0), "Outro")
                    if chave == "prioridade":
                        return PRIORIDADE.get(_inteiro(l.get("priority"), 0), "?")
                    referencia = l.get("solucionado_em" if por_solucao else "aberto_em") or ""
                    if chave == "mes":
                        return referencia[:7]
                    if chave == "dia":
                        return referencia[:10]
                    if chave == "dia_semana":
                        d = _data(referencia)
                        return DIAS_SEMANA[d.weekday()] if d else "?"
                    return l.get(chave) or "(não informado)"
                for l in linhas:
                    grupos.setdefault(valor(l), []).append(l)
            lista = [{"grupo": g, **resumo(itens)} for g, itens in grupos.items()]
            if chave in ("mes", "dia"):
                lista.sort(key=lambda g: g["grupo"])
            elif chave == "dia_semana":
                lista.sort(key=lambda g: DIAS_SEMANA.index(g["grupo"]) if g["grupo"] in DIAS_SEMANA else 9)
            else:
                lista.sort(key=lambda g: -g["quantidade"])
            resultado["agrupado_por"] = agrupar_por
            resultado["grupos"] = lista[:60]
            if len(lista) > 60:
                resultado["observacao_grupos"] = f"mostrando os 60 maiores de {len(lista)} grupos"

        exemplos = []
        for l in linhas[:15]:
            exemplos.append({"id": l["id"], "titulo": l.get("titulo", ""), "aberto_em": l.get("aberto_em", ""),
                             "status": STATUS_CHAMADO.get(_inteiro(l.get("status"), 0), ""),
                             "categoria": l.get("categoria", "")})
        resultado["chamados"] = exemplos
        resultado["observacao_chamados"] = ("'chamados' são só exemplos (os mais recentes), não a lista completa; "
                                            "para listar, use listar_chamados")
        return resultado

    def listar_chamados(self, data_inicio=None, data_fim=None, contar_por_data="abertura", categoria=None,
                        tecnico=None, grupo_tecnico=None, requerente=None, status=None, tipo=None, origem=None,
                        local=None, sem_atribuicao=None, prioridade=None, texto=None, ordenar="mais_recentes",
                        equipamento=None):
        f = self._filtro_chamados(data_inicio, data_fim, contar_por_data, categoria, tecnico, grupo_tecnico,
                                  requerente, status, tipo, origem, local, sem_atribuicao, prioridade, texto,
                                  equipamento)
        if "nao_achou" in f:
            return f["nao_achou"]
        if len(f["condicoes"]) == 1 and not f["inicio"]:
            # sem nenhum filtro, mostra os abertos (e não o histórico inteiro)
            f["condicoes"].append("t.status < 5")
            f["filtros"]["status"] = "abertos (padrão, nenhum filtro informado)"
        elif sem_acento(status or "").startswith("atras") and not f["inicio"]:
            # "quais chamados estão atrasados" = os em aberto fora do prazo, não os que atrasaram anos atrás
            f["condicoes"].append("t.status < 5")
            f["filtros"]["status"] = "atrasados ainda em aberto"
        ordem = {"mais_antigos": "t.date ASC", "prazo": "CASE WHEN t.time_to_resolve IS NULL THEN 1 ELSE 0 END, "
                 "t.time_to_resolve ASC"}.get(sem_acento(ordenar or "").strip(), "t.date DESC")
        juncoes = ("FROM glpi_tickets t LEFT JOIN glpi_itilcategories c ON c.id = t.itilcategories_id "
                   "LEFT JOIN glpi_locations l ON l.id = t.locations_id "
                   "LEFT JOIN glpi_requesttypes rt ON rt.id = t.requesttypes_id "
                   f"WHERE {' AND '.join(f['condicoes'])}")
        total = self._q(f"SELECT COUNT(*) AS n {juncoes}", f["parametros"])
        linhas = self._q(
            "SELECT t.id, t.name AS titulo, t.status, t.priority, t.type, t.date AS aberto_em, "
            "t.solvedate AS solucionado_em, t.time_to_resolve AS prazo, c.completename AS categoria, "
            f"l.completename AS local {juncoes} ORDER BY {ordem} LIMIT {LIMITE_LISTA_CHAMADOS}", f["parametros"])
        ids = [l["id"] for l in linhas]
        tecnicos = self._nomes_por_chamado("tecnico", ids)
        grupos = self._nomes_por_chamado("grupo_tecnico", ids)
        requerentes = self._nomes_por_chamado("requerente", ids)
        for l in linhas:
            l["status"] = STATUS_CHAMADO.get(_inteiro(l.get("status"), 0), l.get("status"))
            l["prioridade"] = PRIORIDADE.get(_inteiro(l.pop("priority", 0), 0), "")
            l["tipo"] = TIPO_CHAMADO.get(_inteiro(l.pop("type", 0), 0), "")
            l["tecnicos"] = tecnicos.get(l["id"]) or ["(sem técnico)"]
            l["grupos"] = grupos.get(l["id"]) or None
            l["requerentes"] = requerentes.get(l["id"]) or None
            if l.get("prazo"):
                l["atrasado"] = "sim" if (l.get("solucionado_em") or f["agora"]) > l["prazo"] else "não"
            for k in [k for k, v in l.items() if v is None]:
                l.pop(k)
        n = total[0].get("n", len(linhas)) if total else len(linhas)
        resultado = {"periodo": {"inicio": f["inicio"].isoformat() if f["inicio"] else "início do histórico",
                                 "fim": f["fim"].isoformat() if f["fim"] else date.today().isoformat(),
                                 "contado_pela_data_de": "solução" if f["por_solucao"] else "abertura"},
                     "filtros": f["filtros"], "ordem": ordenar or "mais_recentes", "total": n, "chamados": linhas}
        if n > len(linhas):
            resultado["observacao"] = (f"mostrando {len(linhas)} de {n}; para ver todos, use a busca de chamados "
                                       "do GLPI com os mesmos filtros")
        if not n:
            resultado.update(self._pessoas_inexistentes(tecnico, requerente))
        if status and not n:
            # "pendentes" no dia a dia costuma ser "em aberto"; no GLPI é um status específico. Mostra quantos
            # abertos existem em cada status com os mesmos filtros, para a IA não dizer "não há" à toa.
            g = self._filtro_chamados(data_inicio, data_fim, contar_por_data, categoria, tecnico, grupo_tecnico,
                                      requerente, None, tipo, origem, local, sem_atribuicao, prioridade, texto,
                                      equipamento)
            juncoes_g = juncoes.replace(f"WHERE {' AND '.join(f['condicoes'])}",
                                        f"WHERE {' AND '.join(g['condicoes'] + ['t.status < 5'])}")
            contagem = self._q(f"SELECT t.status, COUNT(*) AS n {juncoes_g} GROUP BY t.status", g["parametros"])
            resultado["abertos_por_status_mesmos_filtros"] = {
                STATUS_CHAMADO.get(_inteiro(l.get("status"), 0), str(l.get("status"))): l.get("n", 0) for l in contagem}
        return resultado

    def _pessoas_inexistentes(self, tecnico=None, requerente=None) -> dict:
        """Quando a consulta volta vazia: avisa se o nome pedido não existe no GLPI (erro de digitação etc.)."""
        avisos = {}
        for chave, valor in (("tecnico", tecnico), ("requerente", requerente)):
            if not valor:
                continue
            c, p = _contem(("u.firstname", "u.realname", "u.name"), valor)
            if c and not self._q(f"SELECT u.id FROM glpi_users u WHERE {' AND '.join(c)} LIMIT 1", p):
                avisos[f"aviso_{chave}"] = (f"nenhum usuário do GLPI tem o nome '{valor}': confira a grafia "
                                            "ou use parte do nome/login")
        return avisos

    def _nomes_por_chamado(self, chave, ids) -> dict:
        if chave == "grupo_tecnico":
            sql = ("SELECT gt.tickets_id AS chamado, g.completename AS nome FROM glpi_groups_tickets gt "
                   "JOIN glpi_groups g ON g.id = gt.groups_id WHERE gt.type = 2 AND gt.tickets_id IN ({})")
        else:
            sql = (f"SELECT tu.tickets_id AS chamado, {NOME_USUARIO} AS nome FROM glpi_tickets_users tu "
                   f"JOIN glpi_users u ON u.id = tu.users_id WHERE tu.type = {2 if chave == 'tecnico' else 1} "
                   "AND tu.tickets_id IN ({})")
        nomes = {}
        for i in range(0, len(ids), 1000):
            lote = ", ".join(str(int(x)) for x in ids[i:i + 1000])
            for r in self._q(sql.format(lote)):
                if r.get("nome"):
                    nomes.setdefault(r["chamado"], [])
                    if r["nome"] not in nomes[r["chamado"]]:
                        nomes[r["chamado"]].append(r["nome"])
        return nomes

    # ---------- execução de uma chamada vinda do modelo ----------

    def executar(self, nome: str, argumentos) -> dict:
        if nome not in NOMES:
            return {"erro": f"ferramenta desconhecida: {nome}"}
        if isinstance(argumentos, str):
            try:
                argumentos = json.loads(argumentos or "{}")
            except ValueError:
                argumentos = {}
        permitidos = next(f["function"]["parameters"]["properties"] for f in FERRAMENTAS
                          if f["function"]["name"] == nome)
        if nome == "chamados_de":
            permitidos = {**permitidos, "computador": None}
        argumentos = {k: v for k, v in (argumentos or {}).items() if v not in (None, "")}
        ignorados = sorted(k for k in argumentos if k not in permitidos)
        argumentos = {k: v for k, v in argumentos.items() if k in permitidos}
        try:
            resultado = getattr(self, nome)(**argumentos)
        except Exception as e:  # noqa: BLE001
            log.exception("Falha na consulta de inventário %s %s", nome, argumentos)
            return {"erro": f"falha ao consultar o GLPI: {e}"}
        if ignorados and isinstance(resultado, dict):
            # o modelo inventou um filtro que esta consulta não tem: a IA precisa avisar, e não fingir que filtrou
            resultado["aviso_filtros_ignorados"] = (f"estes filtros não existem nesta consulta e NÃO foram aplicados: "
                                                    f"{', '.join(ignorados)}")
        return resultado


_RESOLVEU = re.compile(r"\b(resolv|solucion|fech|finaliz|conclu|atendeu|atenderam)\w*")
_ABRIU = re.compile(r"\b(abert|abri|abriu|abrimos|abriram|entrou|entraram)\w*")


def ajustar_argumentos(nome: str, argumentos, pergunta: str) -> dict:
    """Correções determinísticas do que o modelo pequeno costuma errar na escolha dos filtros."""
    if isinstance(argumentos, str):
        try:
            argumentos = json.loads(argumentos or "{}")
        except ValueError:
            argumentos = {}
    argumentos = dict(argumentos or {})
    texto = sem_acento(pergunta or "").lower()
    if nome in ("estatisticas_chamados", "listar_chamados") and (argumentos.get("data_inicio") or argumentos.get("data_fim")):
        # "quantos o Pedro resolveu em novembro" = data de solução, não de abertura
        if _RESOLVEU.search(texto) and not _ABRIU.search(texto):
            argumentos["contar_por_data"] = "solucao"
    if nome in ("garantias", "contar_equipamentos", "buscar_equipamentos") and not argumentos.get("tipo") \
            and re.search(r"\b(computador|computadores|notebooks?|desktops?|pcs?)\b", texto) \
            and not re.search(r"\b(equipamentos?|monitor|monitores|impressoras?|telefones?)\b", texto):
        # "quais computadores têm mais de 5 anos" sem tipo contaria monitores, telefones...
        argumentos["tipo"] = "computador"
    return argumentos


def conectar(cfg):
    """Inventario ligado ao MySQL do GLPI. Cada consulta tem limite de 10 s no servidor."""
    import glpi

    conn = glpi.conectar(cfg)
    with conn.cursor() as cur:
        cur.execute("SET SESSION MAX_EXECUTION_TIME = 10000")

    def consultar(sql, parametros):
        with conn.cursor() as cur:
            cur.execute(sql, parametros)
            return cur.fetchall()

    inv = Inventario(consultar)
    inv.fechar = conn.close
    return inv


# tabelas usadas e o teste de permissão de cada uma (glpi_users só com as colunas liberadas)
COLUNAS_USUARIO = ("id, name, firstname, realname, is_active, is_deleted, phone, phone2, mobile, registration_number, "
                   "locations_id, usertitles_id, usercategories_id, groups_id, users_id_supervisor, last_login, "
                   "date_creation, begin_date, end_date, authtype")
TABELAS = {t: f"SELECT 1 FROM {t} LIMIT 1" for t in (
    "glpi_computers", "glpi_monitors", "glpi_phones", "glpi_printers", "glpi_peripherals", "glpi_networkequipments",
    "glpi_computermodels", "glpi_computertypes", "glpi_monitormodels", "glpi_monitortypes", "glpi_phonemodels",
    "glpi_phonetypes", "glpi_printermodels", "glpi_printertypes", "glpi_peripheralmodels", "glpi_peripheraltypes",
    "glpi_networkequipmentmodels", "glpi_networkequipmenttypes", "glpi_assets_assets", "glpi_assets_assetdefinitions",
    "glpi_assets_assetmodels", "glpi_assets_assettypes", "glpi_locations", "glpi_states", "glpi_manufacturers",
    "glpi_items_operatingsystems", "glpi_operatingsystems", "glpi_operatingsystemversions",
    "glpi_softwares", "glpi_softwareversions", "glpi_items_softwareversions", "glpi_items_devicememories",
    "glpi_items_deviceprocessors", "glpi_deviceprocessors", "glpi_items_disks", "glpi_ipaddresses",
    "glpi_networkports", "glpi_items_tickets", "glpi_tickets_users", "glpi_useremails", "glpi_groups",
    "glpi_groups_users", "glpi_profiles", "glpi_profiles_users", "glpi_usertitles", "glpi_usercategories",
    "glpi_infocoms", "glpi_suppliers", "glpi_tickets", "glpi_itilcategories", "glpi_groups_tickets",
    "glpi_requesttypes")}
TABELAS["glpi_users"] = f"SELECT {COLUNAS_USUARIO} FROM glpi_users LIMIT 1"


def sem_permissao(consultar) -> list[str]:
    faltando = []
    for tabela, sql in TABELAS.items():
        try:
            consultar(sql, [])
        except Exception:  # noqa: BLE001
            faltando.append(tabela if tabela != "glpi_users" else "glpi_users (colunas)")
    return faltando


# ---------- apresentação ----------

# Em listas com mais de 3 itens, estes campos só ocupam a memória do modelo (que é pequena e, cheia, faz a
# IA repetir itens, esquecer o total e demorar). Eles continuam nos cartões abaixo da resposta.
OCULTOS_EM_LISTA = {"id", "chave_tipo", "classe", "login", "ultimo_login", "fabricante", "modelo", "serial",
                    "patrimonio", "ultimo_inventario", "inicio_garantia", "meses_garantia", "info_garantia",
                    "garantia_vigente", "uuid"}
# ...a não ser que a pergunta trate deles: ferramenta ou filtro usado -> campos que ficam
MANTER_EM_LISTA = {"computadores_sem_inventario": {"ultimo_inventario"}, "modelo": {"modelo", "fabricante"},
                   "serial": {"serial", "patrimonio"}, "usuario": {"login"}}
LISTAS_DE_ITENS = ("computadores", "equipamentos", "usuarios")


def _enxuto(item, ocultos):
    if not isinstance(item, dict):
        return item
    return {k: v for k, v in item.items() if k not in ocultos and v not in (None, "", [], {})}


ORCAMENTO_CARACTERES = 6500  # tamanho máximo do JSON de UMA consulta (~2000 tokens)
MAX_CHAMADOS_PARA_MODELO = 15


def para_modelo(resultado: dict, maximo: int, ferramenta: str = "", argumentos: dict | None = None,
                orcamento: int = ORCAMENTO_CARACTERES) -> str:
    """Texto (JSON) que o modelo lê. Listas longas são cortadas (o total continua informado) até caber no
    orçamento; nos itens das listas ficam só os campos que interessam à pergunta."""
    copia = dict(resultado)
    if ferramenta == "estatisticas_chamados":
        # os exemplos servem para os cartões abaixo da resposta; para o modelo só atrapalham a contagem
        copia.pop("chamados", None)
        copia.pop("observacao_chamados", None)
    manter = set(MANTER_EM_LISTA.get(ferramenta, set()))
    for filtro, valor in (argumentos or {}).items():
        if valor not in (None, "", False):
            manter |= MANTER_EM_LISTA.get(filtro, set())
    cortavel = None
    for chave in ("computadores", "equipamentos", "softwares", "chamados", "grupos", "usuarios"):
        lista = copia.get(chave)
        if not isinstance(lista, list):
            continue
        if chave == "grupos" and "agrupado_por" in resultado:
            continue  # estatísticas: os grupos já vêm limitados e o modelo precisa de todos
        cortavel = cortavel or chave
        # cada chamado vira uma linha longa na resposta: 15 já é bastante para ler e escreve 2x mais rápido
        limite = min(maximo, MAX_CHAMADOS_PARA_MODELO) if chave == "chamados" else maximo
        if len(lista) > limite:
            lista = lista[:limite]
        if len(lista) > 3:
            ocultos = (OCULTOS_EM_LISTA - manter) if chave in LISTAS_DE_ITENS else set()
            if chave == "chamados":
                ocultos = {"local"} - manter
            lista = [_enxuto(i, ocultos) for i in lista]
            if chave == "chamados":
                for i in lista:  # chamados com 6 requerentes: os 2 primeiros bastam
                    if isinstance(i.get("requerentes"), list) and len(i["requerentes"]) > 2:
                        i["requerentes"] = i["requerentes"][:2] + [f"+{len(i['requerentes']) - 2}"]
        copia[chave] = lista
    total = resultado.get("total") or len(resultado.get(cortavel) or [])

    def texto():
        if cortavel and len(copia[cortavel]) < total:
            copia["observacao"] = (f"mostrando só os primeiros {len(copia[cortavel])} de {total}; "
                                   "a lista completa está nos cartões abaixo da resposta")
        return json.dumps(copia, ensure_ascii=False, default=str)

    saida = texto()
    while cortavel and len(saida) > orcamento and len(copia[cortavel]) > 5:
        atual = len(copia[cortavel])
        copia[cortavel] = copia[cortavel][:max(5, min(atual - 1, atual * orcamento // len(saida)))]
        saida = texto()
    return saida


def _link(url_glpi, item) -> str:
    if item.get("chave_tipo") == "personalizado":
        return f"{url_glpi}/front/asset/asset.form.php?class={item.get('classe', '')}&id={item['id']}"
    return f"{url_glpi}/front/{PAGINA.get(item.get('chave_tipo'), 'computer')}.form.php?id={item['id']}"


SUFIXO = {"disco_livre_pct": "%", "memoria_gb": " GB", "disco_c_gb": " GB", "disco_c_livre_gb": " GB",
          "idade_anos": " anos"}


def fontes(resultados: list[dict], url_glpi: str, maximo: int = 30) -> list[dict]:
    """Cartões abaixo da resposta: equipamentos, usuários e chamados encontrados, com link para o GLPI."""
    saida, vistos = [], set()
    rotulos = (("Usuário", "usuario"), ("Último login", "ultimo_login"), ("Modelo", "modelo"),
               ("Categoria", "categoria"), ("Série", "serial"), ("Patrimônio", "patrimonio"), ("Sistema", "sistema"),
               ("Linha", "linha"), ("Memória", "memoria_gb"), ("Processador", "processador"),
               ("Disco C:", "disco_c_gb"), ("Livre no C:", "disco_c_livre_gb"), ("IP", "ips"),
               ("Local", "local"), ("Status", "status"),
               ("Versão instalada", "versao_instalada"), ("Disco livre", "disco_livre_pct"),
               ("Último boot", "ultimo_boot"), ("Dias sem reiniciar", "dias_sem_reiniciar"),
               ("Compra", "compra"), ("Idade", "idade_anos"), ("Fim da garantia", "fim_garantia"),
               ("Fornecedor", "fornecedor"))

    def cartao_equipamento(item, rotulo):
        chave = (item.get("chave_tipo", "computador"), item.get("id"))
        if item.get("id") is None or chave in vistos:
            return
        vistos.add(chave)
        detalhes = []
        for r, campo in rotulos:
            valor = item.get(campo)
            if valor not in (None, "", []):
                valor = ", ".join(valor) if isinstance(valor, list) else valor
                detalhes.append(f"{r}: {valor}{SUFIXO.get(campo, '')}")
        saida.append({"referencia": rotulo, "tipo": "equipamento",
                      "titulo": item.get("equipamento") or item.get("computador", ""),
                      "link": _link(url_glpi, item),
                      "categoria": " · ".join(x for x in (item.get("usuario"), item.get("modelo")) if x),
                      "data": (item.get("ultimo_inventario") or "")[:10], "similaridade": None,
                      "palavras_chave": False, "sem_solucao": False, "problema": "", "solucao": "\n".join(detalhes)})

    def cartao_usuario(u):
        if u.get("id") is None or ("u", u["id"]) in vistos:
            return
        vistos.add(("u", u["id"]))
        detalhes = [f"{r}: {', '.join(v) if isinstance(v, list) else v}" for r, v in (
            ("Login", u.get("login")), ("Ativo", u.get("ativo")), ("E-mail", u.get("emails") or u.get("email")),
            ("Telefone", u.get("telefone")), ("Celular", u.get("celular")), ("Cargo", u.get("cargo")),
            ("Grupos", u.get("grupos") or u.get("grupo_padrao")), ("Perfis", u.get("perfis")),
            ("Local", u.get("local")), ("Equipamentos", u.get("equipamentos"))) if v]
        saida.append({"referencia": "Usuário", "tipo": "usuario", "titulo": u.get("nome") or u.get("login", ""),
                      "link": f"{url_glpi}/front/user.form.php?id={u['id']}",
                      "categoria": "Ativo" if u.get("ativo") == "sim" else "Inativo",
                      "data": (u.get("ultimo_login_glpi") or "")[:10], "similaridade": None,
                      "palavras_chave": False, "sem_solucao": False, "problema": "", "solucao": "\n".join(detalhes)})

    for r in resultados:
        if isinstance(r.get("computador"), dict):
            cartao_equipamento(r["computador"], "Computador")
        if isinstance(r.get("usuario"), dict):
            cartao_usuario(r["usuario"])
        for u in r.get("usuarios", []):
            cartao_usuario(u)
        for item in r.get("computadores", []) + r.get("equipamentos", []):
            cartao_equipamento(item, item.get("tipo") or "Computador")
        for c in r.get("candidatos", []):
            if "login" in c and "nome" in c and "equipamento" not in c and "computador" not in c:
                cartao_usuario(c)
            else:
                cartao_equipamento(c, c.get("tipo") or "Computador")
        for t in r.get("chamados", []):
            if ("t", t["id"]) not in vistos:
                vistos.add(("t", t["id"]))
                detalhes = [f"{r}: {', '.join(v) if isinstance(v, list) else v}" for r, v in (
                    ("Técnico", t.get("tecnicos")), ("Grupo", t.get("grupos")), ("Requerente", t.get("requerentes")),
                    ("Prioridade", t.get("prioridade")), ("Categoria", t.get("categoria")),
                    ("Prazo", t.get("prazo")), ("Atrasado", t.get("atrasado"))) if v]
                saida.append({"referencia": f"#{t['id']}", "tipo": "chamado", "titulo": t.get("titulo", ""),
                              "link": f"{url_glpi}/front/ticket.form.php?id={t['id']}",
                              "categoria": t.get("status", ""), "data": (t.get("aberto_em") or "")[:10],
                              "similaridade": None, "palavras_chave": False, "sem_solucao": False,
                              "problema": "", "solucao": "\n".join(detalhes)})
    return saida[:maximo]
