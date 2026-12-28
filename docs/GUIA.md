# GLPI IA – guia completo

Lê os chamados **solucionados/fechados** e a **base de conhecimento** do GLPI (MySQL, só leitura),
limpa o HTML, remove dados pessoais (e-mails, CPF, CNPJ, telefones, senhas digitadas com "senha:")
e cria um índice de busca. Uma página web interna funciona como um **chat**: a cada mensagem, a
IA procura chamados parecidos e responde com base neles, citando os chamados com link para o GLPI.

Tudo roda localmente e é gratuito: Python + Ollama (modelos `bge-m3` e `qwen3:8b`). Nenhum dado sai
da rede.

## Arquivos

| Arquivo | Função |
|---|---|
| `config.exemplo.ini` | Modelo de configuração (copiar para `config.ini`) |
| `testar_conexao.py` | Testa o MySQL do GLPI e o Ollama |
| `indexar.py` / `indexar.bat` | Lê o GLPI e atualiza o índice (incremental) |
| `app.py` / `iniciar_busca.bat` | Página de busca (porta definida em `config.ini`) |
| `ia.py` | Monta o pedido e conversa com o modelo de texto no Ollama |
| `documentos.py` | Lê os documentos de processos da pasta `documentos\` |
| `drive.py` | Lê os documentos de processos direto do Google Drive |
| `classificacao.py` | Sugestão de categoria e tipo (incidente/requisição) para o painel 💡 do plugin, pela votação dos chamados parecidos |
| `contar_drive.py` | Mostra de quais pastas do Drive vêm os trechos indexados (para achar pastas que deixam a indexação lenta) |
| `inventario.py` | Perguntas sobre equipamentos, usuários, softwares, atualizações, garantias e números de chamados (consultas prontas ao GLPI) |
| `avaliacoes.py` | 👍/👎 das respostas, correções e respostas validadas pela equipe |
| `historico.py` | Histórico de uso: cada pergunta numa linha de `logs\uso\uso-AAAA-MM.csv` |
| `templates/` | Páginas do chat (`index.html`) e das avaliações (`avaliacoes.html`) |
| `plugin/assistenteia/` | Plugin do GLPI (fora da pasta `servidor`): vai para o **servidor do GLPI**, não para a máquina da IA |
| `documentos/` | Pasta onde ficam os documentos de processos (PDF, Word, Excel...) |
| `criar_tarefas.ps1` | Cria as tarefas automáticas no Agendador de Tarefas |
| `dados/` | Índice local e avaliações (criados automaticamente; **não apague**: as avaliações e respostas validadas ficam em `dados\avaliacoes.sqlite`) |
| `logs/` | Logs da indexação e da página; em `logs\uso\`, o histórico de uso |

---

## Instalação (máquina Windows com placa NVIDIA)

Abra o **PowerShell** e siga na ordem.

### 1. Copiar a pasta
Copie o conteúdo da pasta `servidor` para `C:\glpi-ia` (no SSD, não no HDD).

### 2. Instalar o Ollama
Baixe o instalador para Windows no site oficial, **ollama.com**, e instale.
Depois baixe o modelo de busca (~1,2 GB):

```powershell
ollama pull bge-m3
```

### 3. Criar o ambiente Python e instalar as dependências

```powershell
cd C:\glpi-ia
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

### 4. Criar o usuário de leitura no MySQL do GLPI
No servidor do GLPI, entre no MySQL como administrador (`sudo mysql`). Troque `IP-DA-IA` pelo IP da
máquina da IA, a senha e, se for outro, o nome do banco (`glpi`):

```sql
CREATE USER 'glpi_ia'@'IP-DA-IA' IDENTIFIED BY 'UMA-SENHA-FORTE';
GRANT SELECT ON glpi.glpi_tickets TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_itilcategories TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_itilsolutions TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_itilfollowups TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_knowbaseitems TO 'glpi_ia'@'IP-DA-IA';
```

O usuário só lê. O MySQL precisa aceitar conexões da rede interna (`bind-address`), com a porta 3306
liberada **só** para o IP da IA. Para as perguntas sobre inventário, libere também as tabelas da seção
"Liberar as tabelas do inventário no MySQL".

### 5. Configurar

```powershell
copy config.exemplo.ini config.ini
notepad config.ini
```

Preencha pelo menos `host` (IP do servidor GLPI), `banco`, a `senha` do usuário `glpi_ia` (passo 4) e a
`url` do seu GLPI.
O `config.ini` guarda a senha: deixe a pasta acessível só para administradores.

### 6. Testar as conexões

```powershell
.\.venv\Scripts\python testar_conexao.py
```

Ele mostra quantos chamados resolvidos e soluções existem. Se algo falhar, a mensagem diz o quê.

### 7. Primeira indexação

```powershell
.\indexar.bat
```

A primeira vez processa todo o histórico. Na CPU, conte com algo em torno de 15–40 minutos para
cada 10 mil chamados. Para acelerar só esta primeira vez, mude `usar_gpu = sim` no `config.ini`
e volte para `nao` depois. As próximas execuções só processam o que mudou e levam segundos.

Sempre que trocar `usar_gpu`, rode `ollama stop bge-m3` antes de indexar. O Ollama mantém o
modelo no modo (CPU ou GPU) em que foi carregado até ser descarregado.

### 8. Abrir a página de busca

```powershell
.\iniciar_busca.bat
```

Acesse `http://localhost:8090` na própria máquina. Para os outros computadores da TI acessarem,
libere a porta no firewall do Windows (PowerShell **como administrador**):

```powershell
New-NetFirewallRule -DisplayName "GLPI IA - Busca" -Direction Inbound -Protocol TCP -LocalPort 8090 -RemoteAddress LocalSubnet -Action Allow
```

Depois acesse `http://IP_DA_MAQUINA:8090`.

---

## Deixar rodando sozinho (Agendador de Tarefas)

Rode o script abaixo no PowerShell **como administrador**, dentro de `C:\glpi-ia`. Ele pede a
senha do usuário que instalou o Ollama, que é quem vai executar as tarefas:

```powershell
powershell -ExecutionPolicy Bypass -File .\criar_tarefas.ps1
```

Ele cria, na pasta **GLPI IA** do Agendador de Tarefas:

| Tarefa | Quando roda | O que faz |
|---|---|---|
| Ollama | Ao iniciar o Windows, mesmo sem ninguém logado | `ollama serve` |
| Busca | 1 minuto após iniciar o Windows; reinicia sozinha se cair | `iniciar_busca.bat` |
| Indexar | Todo dia às 12:00 e às 19:00 | `indexar.bat` |

Para mudar os horários, edite `$HorariosIndexacao` no início do script e rode-o de novo.
O script também tira o Ollama da inicialização do login (guarda o atalho em
`Ollama.lnk.backup`), para não abrir duas cópias quando alguém entrar na máquina.

Para começar a usar sem reiniciar, feche a janela da página de busca, se estiver aberta, e rode:

```powershell
Start-ScheduledTask -TaskPath "\GLPI IA\" -TaskName "Busca"
```

Para parar uma indexação em andamento:

```powershell
Stop-ScheduledTask -TaskPath "\GLPI IA\" -TaskName "Indexar"
```

**Reiniciar a página** (depois de atualizar arquivos ou mudar o `config.ini`): as tarefas ficam na
pasta **GLPI IA** do Agendador, por isso o `-TaskPath` é obrigatório. Sem ele, o Windows responde
"O sistema não pode encontrar o arquivo especificado".

```powershell
Stop-ScheduledTask -TaskPath "\GLPI IA\" -TaskName "Busca"
Start-ScheduledTask -TaskPath "\GLPI IA\" -TaskName "Busca"
```

---

## Como a busca funciona

- **Limpeza:** além de remover dados pessoais, tira saudações com nome ("Bom dia, Antônio!"),
  despedidas e linhas como "Ok". Soluções vazias ("resolvido", "feito") são descartadas, e
  chamados sem nada aproveitável ficam fora do índice.
- **Dados que nunca entram:** e-mails, CPF, CNPJ, telefones, **números de AnyDesk** ("AnyDesk:
  123456789", "123 456 789") e **senhas** viram `[e-mail]`, `[anydesk]`, `[senha removida]` etc. Senhas
  são reconhecidas também em frases como "Senha alterada: Empresa2021", "senha alterada para Abc@2025" e
  "troca de senha no próximo acesso: abc042022". IPs, números de pedido, NF e códigos de rotina ficam.
  Tudo o que vai para a IA passa de novo por esse filtro, e ela tem a regra de nunca repetir AnyDesk,
  telefones, senhas, patrimônios ou e-mails dos chamados (ela chegou a dar o AnyDesk de um usuário
  como se fosse o contato da TI).
- **Chamados de formulário:** chamados abertos pelos formulários do GLPI ("1) Selecione a empresa…
  2) Tipo do Incidente…") têm muito texto fixo, igual em todos, e o problema numa frase no fim. Para
  a busca por significado, o texto fixo é retirado: ficam o que a pessoa escreveu ("Descreva o
  Incidente: …") e as respostas curtas como contexto (módulo, rotina, tipo). AnyDesk, patrimônio, nome,
  e-mail, datas e anexos ficam de fora. A descrição completa continua guardada e aparece normalmente.
- **Busca híbrida:** cada pergunta é procurada de duas formas e os resultados são combinados:
  - **por significado**, comparando a pergunta com o *problema* (título, categoria e descrição);
  - **por palavras-chave** em todo o chamado, inclusive na solução. Ignora acentos e palavras como
    "como", "resolver" e "problema", aceita variações (etiqueta/etiquetas) e procura códigos de
    erro e modelos (0x0000011b, ZD220) exatamente.
- **Prioridade:** artigos da base de conhecimento sobem um pouco. Chamados sem solução registrada
  descem e aparecem com o selo "sem solução registrada".
- **Vaga garantida para documentos:** como há muito mais chamados que documentos, num assunto
  comum (ex.: ativação do Windows) os chamados parecidos ocupavam todas as vagas. Agora até 2
  documentos, artigos ou respostas validadas têm lugar garantido, no lugar dos últimos chamados, mas só
  os que estão **quase tão parecidos quanto o melhor chamado** (no máximo 0,05 abaixo). Documentos do
  mesmo assunto sem relação com a pergunta (ex.: documentos de integração do ERP) ficam de fora.
  Se já houver 2 documentos na lista, nenhum chamado é retirado.

## Conversa com a IA

A página é um chat. O técnico descreve o problema, e a IA responde primeiro, em passos, citando
os chamados usados (#1234 e KB 12 viram links para o GLPI). Abaixo de cada resposta fica
"Referências consultadas", com os chamados e documentos que ela leu, e os botões 👍/👎.

Dá para continuar a conversa ("não resolveu", "e se der erro X?"). A cada mensagem, a IA **busca
de novo nos chamados**, usando a mensagem atual mais as duas anteriores do técnico, e relê as
últimas mensagens da conversa (`historico_mensagens`). Para mudar de assunto, use **Nova
conversa**: assim o assunto anterior não atrapalha a busca.

**Instalação:**

1. Baixe o modelo de texto (~5,2 GB):
   ```powershell
   ollama pull qwen3:8b
   ```
2. No `config.ini`, copie a seção `[ia]` do `config.exemplo.ini`. Se já tinha copiado antes, confira
   se ficou `modelo = qwen3:8b`, `chamados_contexto = 6` e `contexto_tokens = 6144`. Sem a seção,
   valem esses mesmos padrões.
3. Teste: `.\.venv\Scripts\python testar_conexao.py` (o item 3 testa o modelo de texto).
4. Reinicie a página:
    ```powershell
    Stop-ScheduledTask -TaskPath "\GLPI IA\" -TaskName "Busca"
    Start-ScheduledTask -TaskPath "\GLPI IA\" -TaskName "Busca"
    ```

**Uso da GPU:** o `qwen3:8b` ocupa quase toda a VRAM da RTX 2060 (6 GB). Ele carrega na primeira
pergunta e libera a VRAM 15 minutos depois da última (`manter_carregado`). A primeira resposta
depois de um tempo parado demora alguns segundos a mais, enquanto o modelo carrega. A busca
(`bge-m3`) continua na CPU.

Durante uma resposta, rode `ollama ps`:
- **`100% GPU`:** ótimo.
- **Parte em CPU** (ex.: `15%/85% CPU/GPU`): funciona, só que mais devagar. Para caber melhor, ative
  a compressão de memória do Ollama (PowerShell como administrador) e reinicie o Ollama, ou a
  máquina:
  ```powershell
  [Environment]::SetEnvironmentVariable("OLLAMA_FLASH_ATTENTION", "1", "Machine")
  [Environment]::SetEnvironmentVariable("OLLAMA_KV_CACHE_TYPE", "q8_0", "Machine")
  ```
  Na RTX 2060 (6 GB) isso baixou de `34%/66%` para `27%/73%` e deixou as respostas cerca de 28%
  mais rápidas. Não chega a 100% GPU porque o Windows e a tela também usam a memória da placa.
- **Ainda lento:** volte para um modelo menor, por exemplo `ollama pull gemma3:4b` e
  `modelo = gemma3:4b`.

**Outros modelos:** para trocar, baixe com `ollama pull NOME`, mude `modelo =` no `config.ini` e
reinicie a página. Para voltar, faça o mesmo com o anterior.

| Modelo | Memória | Comparado ao qwen3:8b |
|---|---|---|
| `qwen3:4b` | ~3 GB, cabe na GPU | mais rápido; erra mais nas perguntas complexas |
| `qwen3:8b` (padrão) | ~5 GB, enche a RTX 2060 | bom português e boa escolha das consultas |
| `qwen3:30b-a3b` | ~20 GB (5 na GPU, ~15 na RAM) | MoE: usa só ~3B por palavra, então roda razoavelmente mesmo com parte na CPU; tende a acertar mais. Precisa de ~17 GB de RAM livre e deixa a CPU ocupada enquanto responde |
| `qwen3:14b` | ~10 GB | melhor que o 8b, mas metade na CPU deixa as respostas em minutos; ideal só com placa de 12 GB ou mais |

**API (para integrações):**
- `POST /api/conversar/json` com `{"mensagens": [{"role": "user", "content": "..."}, ...]}`
  retorna `{"resposta": "...", "modo": "chamados" ou "inventario", "fontes": [...]}`.
- `GET /api/responder?q=texto` faz uma pergunta avulsa, sem conversa.
- `POST /api/avaliar` grava um 👍/👎 (ver "Avaliações e respostas validadas").
- `POST /api/sugestao` com `{"chamado": 123}` gera a sugestão de um chamado. Só é aceito com a chave
  do plugin (ver "Plugin do GLPI").

## Avaliações e respostas validadas

Abaixo de cada resposta aparece **"Esta resposta ajudou? 👍 👎"**. No 👎 abre um campo opcional para o
técnico escrever o que estava errado ou a resposta certa. Dá para trocar o voto enquanto a avaliação
não foi revisada.

**Como a IA melhora com isso.** O modelo não é retreinado: o que melhora é o material que ele recebe.
1. **Respostas validadas.** Na página **Avaliações** (link no topo do chat), alguém da equipe revisa
    os 👎 e as correções. Ao clicar em **Aprovar e usar nas respostas**, a pergunta e a resposta certa
    entram **na hora** na busca, como uma referência do tipo "resposta validada pela equipe". Ela tem
    prioridade sobre os chamados antigos, e a IA a cita como "resposta validada nº X". Uma resposta
    com 👍 também pode ser aprovada, se for boa como referência.

2. **Diagnóstico.** A página mostra a taxa de 👍 nos últimos 30 dias e por semana. Os 👎 mostram onde a
    IA erra:

    - faltou procedimento → crie um artigo na base de conhecimento ou um documento;
    - trouxe chamados errados → ajuste `similaridade_minima`;
    - pergunta de inventário ou números que foi para o lugar errado → ajuste das consultas.

**Página Avaliações** (`http://<máquina>:<porta>/avaliacoes`):

| Aba | O que mostra |
|---|---|
| A revisar | 👎 ainda não revisados |
| Com correção | Avaliações em que o técnico escreveu a resposta certa |
| 👍 | Respostas que ajudaram |
| Validadas | Respostas em uso na busca. Dá para **Editar** ou **Tirar da busca** |
| Arquivadas | Revisadas e não usadas, ou tiradas da busca |

Ao aprovar, revise o texto. Escreva a pergunta como alguém faria ("Impressora Zebra não imprime
etiqueta") e a resposta completa, **sem senhas nem dados pessoais**: ela aparece para todos no chat.

Respostas de **inventário e números de chamados** podem ser avaliadas, mas não viram referência,
porque esses dados mudam todo dia. O 👎 nelas serve para mostrar onde ajustar as consultas.

**Senha da revisão (recomendado).** Por padrão, qualquer um que abra a página pode aprovar. Para
restringir, defina uma senha no `config.ini` e reinicie a tarefa **Busca** (ver "Reiniciar a página"):

```ini
[avaliacoes]
senha_revisao = uma-senha-forte
```

O 👍/👎 no chat continua liberado para todos. Quem entra com a senha fica conectado por 30 dias
naquele navegador (botão **Sair** na página).

Senha errada mostra **"Senha incorreta"**. Para conferir ou trocar a senha:
- veja a linha `senha_revisao` no `config.ini`;
- não coloque aspas nem comentário (`; ...`) na mesma linha, porque eles passam a fazer parte da senha;
- depois de trocar, reinicie a tarefa **Busca**, porque a senha só é lida quando a página inicia.

**Onde fica salvo:** tudo fica em `dados\avaliacoes.sqlite`, na máquina da IA, e nada sai da rede.
As respostas validadas também ficam no índice de busca. A indexação automática as mantém, e um
`indexar.py --tudo` as recria. Inclua a pasta `dados\` no backup da máquina.

## Histórico de uso (quem perguntou o quê)

Cada pergunta feita à IA vira uma linha num arquivo CSV, um arquivo por mês:

```
C:\glpi-ia\logs\uso\uso-2026-12.csv
```

O arquivo fica **só na máquina da IA**. A página da IA não mostra essa pasta, e quem usa o chat não
tem acesso a ela. Para ver o histórico, entre na máquina (direto ou por acesso remoto) e abra o
arquivo no Excel com dois cliques. Ele já abre com acentos e colunas certas.

| Coluna | O que tem |
|---|---|
| `data_hora` | Quando a pergunta foi feita |
| `origem` | **GLPI** (plugin), **Página** (página da IA) ou **API** (bot/integrações) |
| `usuario` | Pelo GLPI, o **login do GLPI** do técnico; pela página ou pela API, o **IP** do computador |
| `acao` | `chat`, `sugestao` (botão 💡 no chamado) ou `pergunta avulsa` |
| `chamado` | Nº do chamado aberto no GLPI, quando houver |
| `modo` | `chamados` (busca nos chamados e documentos) ou `inventario` (consultas ao GLPI) |
| `pergunta` | A pergunta do técnico (a última mensagem da conversa) |
| `referencias` | Chamados, artigos, documentos e respostas validadas usados na resposta |
| `segundos` | Tempo até a resposta terminar |
| `resposta` | O texto que a IA respondeu |
| `erro` | Preenchido quando a resposta falhou |

Pela página da IA não há login, por isso ela registra o IP. Para saber quem é, procure o IP no
inventário do GLPI ou no DHCP.

**Dica:** no Excel, use **Dados → Filtro** para filtrar por técnico, por origem ou por período. Linhas
com `referencias` vazio são perguntas sem nada parecido encontrado nos chamados e documentos, e mostram
bons assuntos para documentar.

**Arquivo aberto no Excel:** enquanto o arquivo do mês atual está aberto no Excel, o Windows o trava,
e as perguntas desse intervalo não são gravadas (a IA responde normalmente). Para não perder linhas,
abra uma **cópia** do arquivo, ou feche o Excel logo depois de consultar.

**Configuração** (`config.ini`; depois de mudar, reinicie a tarefa **Busca**, ver "Reiniciar a página"):

```ini
[historico]
ativado = sim
; meses guardados; os arquivos mais antigos são apagados sozinhos na virada do mês
manter_meses = 12
; nao = grava só a pergunta, sem o texto da resposta
guardar_resposta = sim
```

Sem a seção `[historico]`, vale o padrão acima, com o histórico ligado.

**Restringir a pasta (opcional).** Se mais pessoas entram nessa máquina, deixe a pasta só para os
administradores, o sistema e o usuário que roda as tarefas (o mesmo informado no `criar_tarefas.ps1`).
Entre na máquina **com esse usuário**, abra o PowerShell **como administrador** e rode:

```powershell
New-Item -ItemType Directory -Force C:\glpi-ia\logs\uso
icacls C:\glpi-ia\logs\uso /inheritance:r /grant:r "*S-1-5-32-544:(OI)(CI)F" "*S-1-5-18:(OI)(CI)F" "$env:USERDOMAIN\$env:USERNAME:(OI)(CI)F"
```

Os códigos `S-1-5-32-544` e `S-1-5-18` são os grupos **Administradores** e **SYSTEM**, e funcionam
com o Windows em qualquer idioma. Depois, faça uma pergunta no chat e confira se a linha apareceu no
arquivo do mês. Se não aparecer, veja o erro em `C:\glpi-ia\logs\app.log`.

## Plugin do GLPI: chat e sugestão dentro do GLPI

O plugin **Assistente IA** (pasta `plugin/assistenteia` do repositório)
coloca a IA dentro do próprio GLPI, **só para técnicos** (interface padrão). Quem usa o portal de
autoatendimento não vê nada.

- **💬 em todas as telas** (canto inferior direito): abre o mesmo chat da página da IA, com 👍/👎.
  Dentro de um chamado, a caixa **"usar o chamado #N"** vem marcada, e a IA lê o chamado. Dá para
  perguntar, por exemplo, "o que já foi feito nesse chamado?" ou "tem algo parecido?".
- **💡 dentro de um chamado:** só aparece quando o técnico clica. A IA lê o chamado (descrição e
  acompanhamentos, inclusive os privados), busca os casos parecidos e escreve a **solução provável**,
  em quais referências se baseou e uma **categoria sugerida**. Botões:
  - **Adicionar como acompanhamento privado:** abre o texto para revisar e grava no chamado como
    acompanhamento **privado**, em nome do técnico logado, com o título "💡 Sugestão da IA";
  - **Copiar**, **Gerar de novo** e 👍/👎. As avaliações vão para a mesma página de Avaliações, com o
    login do técnico.
- **🏷️ Categoria e tipo sugeridos** (no topo do painel 💡). A IA olha os 6 chamados resolvidos mais
  parecidos e faz uma "votação" da categoria e do tipo (incidente/requisição) que a equipe usou neles.
  - **Só categorias válidas:** ativas e que valem para o tipo sugerido.
  - **Só com confiança alta ou média:** na média, aparece "confira antes de aplicar". Com confiança
    baixa, não sugere nada.
  - **Aplicar no chamado:** troca a categoria e o tipo. Nada é aplicado sozinho: quem clica é o técnico,
    e o GLPI faz a alteração com o login e as permissões dele. Só aparece para quem pode alterar o
    chamado. A categoria também precisa estar disponível na entidade do chamado.
  - **Quando já confere:** se a categoria e o tipo atuais já batem com a sugestão, aparece só um aviso,
    sem botão.
  - **Acerto medido** (teste com 182 chamados de um GLPI real): tipo certo em 86%, categoria exata em 71%, e 83%
    com confiança alta.
  - **Desligar:** `sugerir_categoria = nao` na seção `[plugin_glpi]` do `config.ini`, depois reinicie a
    tarefa Busca.
- **✍️ Lembrete de solução bem escrita.** Ao gravar a **solução** de um chamado com um texto vazio de
  conteúdo, aparece um aviso pedindo para descrever o que foi feito.
  - **Quando aparece:** texto com menos de 20 letras e números (ex.: "ok", "Troca de toner"), ou feito
    só de palavras genéricas (ex.: "Resolvido.", "Atendido conforme solicitado", "Feito com sucesso").
  - **É só um aviso:** **Cancelar** volta para completar a solução e **OK** grava assim mesmo. Não
    bloqueia o fechamento.
  - **Por que existe:** a IA e os colegas aprendem com as soluções dos chamados, e "resolvido" não
    ensina nada.
  - **Onde vale:** só no formulário de solução (acompanhamentos e tarefas não), e só para técnicos
    liberados no plugin.
  - **Ajustar ou desligar:** no `config.php` do plugin, no servidor do GLPI.
    `'lembrete_solucao' => false` desliga; `'lembrete_minimo_caracteres' => 20` muda o tamanho mínimo.

**Segurança.** O GLPI é acessado pela internet, mas a máquina da IA continua fechada na rede interna.
O navegador fala só com o GLPI, e o plugin:

1. confere se quem está logado é técnico;
2. confere, pelas permissões do próprio GLPI, se ele pode ver aquele chamado;
3. só então repassa o pedido para a IA, do servidor do GLPI para a máquina da IA.

Pedidos que leem um chamado só são aceitos pela IA com uma **chave combinada** entre os dois lados.
Por isso, ninguém consegue ler chamados pela porta da IA, mesmo de dentro da rede.

Nos comandos abaixo, troque `IP-DA-IA` pelo IP da máquina da IA. A porta usada é a **8090**, a `porta` da seção
`[servidor]` do `config.ini`. Se mudar essa porta, troque-a também nos comandos e no `config.php`
do plugin.

### Instalar o plugin

**1. Criar a chave combinada** (na máquina da IA, PowerShell):

```powershell
cd C:\glpi-ia
.\.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(32))"
```

Copie o texto que aparecer. No `C:\glpi-ia\config.ini`, antes de `[servidor]`, acrescente:

```ini
[plugin_glpi]
chave = COLE-AQUI-A-CHAVE
```

Depois reinicie a página (ver "Reiniciar a página").

**2. Testar o acesso do servidor do GLPI à IA** (no servidor do GLPI, como root):

```bash
curl -sS -i http://IP-DA-IA:8090/saude
```

Tem que aparecer `HTTP/1.1 200 OK` e uma linha com `"chamados"`. Se der `Connection refused` ou
demorar e dar timeout, libere a porta no Firewall do Windows da máquina da IA (PowerShell como
administrador), trocando `IP-DO-GLPI` pelo IP interno do servidor do GLPI:

```powershell
New-NetFirewallRule -DisplayName "GLPI IA - servidor GLPI" -Direction Inbound -Protocol TCP -LocalPort 8090 -RemoteAddress IP-DO-GLPI -Action Allow
```

**3. Copiar o plugin para o servidor do GLPI.** Envie a pasta `assistenteia` (por exemplo, com o
WinSCP) para dentro da pasta `plugins` do GLPI. Neste guia, o GLPI fica em
`/var/www/html/glpi`, e o plugin vai em **`/var/www/html/glpi/plugins/assistenteia`**. Em
outro servidor, descubra a pasta com
`find / -type d -path "*/plugins" -path "*glpi*" 2>/dev/null`.

```bash
cd /var/www/html/glpi/plugins/assistenteia
cp config.exemplo.php config.php
nano config.php
```

No `config.php`, preencha `url` (`http://IP-DA-IA:8090`) e `chave` (a mesma do passo 1).
Depois acerte o dono e as permissões:

```bash
chown -R www-data:www-data /var/www/html/glpi/plugins/assistenteia
chmod 640 /var/www/html/glpi/plugins/assistenteia/config.php
```

O `config.php` não é servido pelo GLPI: só a pasta `public` e os arquivos de `ajax` ficam
acessíveis pelo navegador.

**4. Ativar.** No GLPI: **Configurar → Plugins**. Em **Assistente IA**, clique em **Instalar** e depois
em **Ativar**. Se aparecer "Copie config.exemplo.php para config.php", o passo 3 não foi concluído.

**5. Testar.** Recarregue o GLPI (Ctrl+F5). O 💬 aparece no canto. Abra um chamado e clique em 💡.
Se aparecer "A IA não está acessível a partir do GLPI", volte ao passo 2. Para outros erros, veja o
log do GLPI. Ele fica em `files/_log` dentro da pasta do GLPI, a não ser que a pasta `files` tenha
sido movida na instalação:

```bash
tail -n 50 /var/www/html/glpi/files/_log/php-errors.log
```

**Se a resposta aparecer de uma vez, no fim, em vez de aos poucos:** é o servidor web segurando a
resposta. Funciona do mesmo jeito, mas, para ver o texto sendo escrito, desligue a retenção para o
plugin. No Nginx com PHP-FPM, por exemplo, use `fastcgi_buffering off;` no bloco do PHP.

**Atualizar o plugin:** copie os arquivos novos por cima, sem apagar o `config.php`, e recarregue
o GLPI com Ctrl+F5.

### Liberar só para alguns usuários (fase de testes)

No `config.php` do plugin, a linha `usuarios` define quem pode usar o plugin. Use o **login do
GLPI**, o nome de usuário com que a pessoa entra no GLPI, e não o nome completo:

```bash
nano /var/www/html/glpi/plugins/assistenteia/config.php
```

```php
    'usuarios' => ['seu.login'],                 // só você
    'usuarios' => ['seu.login', 'colega.ti'],    // você e um colega
    'usuarios' => [],                            // todos os técnicos
```

Deixe **uma** linha `usuarios` só, antes do `];` final. Cada login vai entre aspas simples, separado
por vírgula, sem diferença entre maiúsculas e minúsculas. Salve (Ctrl+O, Enter, Ctrl+X). A mudança
vale no próximo carregamento de página, sem reiniciar nada. Quem não está na lista não vê os botões,
e o plugin recusa os pedidos dessa pessoa.

Se o `config.php` foi criado antes desta opção existir, acrescente a linha `'usuarios' => [...],`
logo abaixo da linha `'chave'`. Sem a linha, vale "todos os técnicos".

Para conferir se o arquivo ficou certo (deve aparecer `No syntax errors detected`):

```bash
php -l /var/www/html/glpi/plugins/assistenteia/config.php
```

O arquivo deve começar exatamente com `<?php` na primeira linha, sem linha em branco ou espaço
antes. Para conferir a primeira linha:

```bash
head -c 20 /var/www/html/glpi/plugins/assistenteia/config.php | od -c | head -2
```

O resultado deve começar com `<   ?   p   h   p`. Se aparecer `\n` ou espaço antes, apague essa
linha no nano. Nas versões antigas do plugin, isso causava o erro "Unexpected end of JSON input" no
chat e na sugestão. A versão atual ignora a linha extra, mas é melhor deixar o arquivo limpo.

**Nome do autor e outros dados do plugin** (o que aparece em **Configurar → Plugins**): ficam no
`setup.php`, na função `plugin_version_assistenteia()`, nos campos `name` (nome), `author` (autor),
`version` (versão) e `homepage` (site). Depois de editar, recarregue a página de plugins.

## Documentos de processos

Além do GLPI, a IA consulta documentos colocados na pasta **`C:\glpi-ia\documentos`**. Subpastas
viram categorias, por exemplo `documentos\Infraestrutura\Backup.pdf`.

| Formato | Situação |
|---|---|
| PDF, Word `.docx`, Excel `.xlsx`, `.csv`, `.txt`, `.md` | Lidos direto |
| Google Docs | Baixe como `.docx` ou PDF (Arquivo → Fazer download) |
| Google Sheets | Baixe como `.xlsx` (Arquivo → Fazer download) |
| Word antigo `.doc` / Excel antigo `.xls` | Abra e salve como `.docx` / `.xlsx` |
| PDF escaneado (imagem, sem texto selecionável) | Não é lido. O log avisa |

Como funciona:
- Cada documento é dividido em trechos de cerca de 1.200 caracteres. A IA lê só os trechos
  relacionados à pergunta e cita o documento pelo nome. Na lista de referências, o link abre o
  arquivo original.
- Se houver um documento de processo sobre o assunto, a IA segue o documento e usa os chamados
  como complemento.
- A pasta é lida a cada indexação. Para incluir, alterar ou remover um documento, basta mexer na
  pasta: na próxima indexação (12:00 e 19:00), ou rodando `.\indexar.bat`, o índice se ajusta.
- Senhas escritas como "senha: ..." são removidas. E-mails e telefones são mantidos, porque
  documentos costumam ter contatos de suporte. Para remover também, use `anonimizar = sim` na seção
  `[documentos]` do `config.ini`.
- **Não coloque** documentos com senhas, dados de clientes ou informações que nem toda a equipe de
  TI possa ver: quem usa o chat consegue abrir os arquivos citados.

## Documentos do Google Drive

A IA também lê documentos direto de pastas do Google Drive, tanto do "Meu Drive" quanto de Drives
compartilhados. Os arquivos continuam no Drive: só o texto extraído vai para o índice local, como
acontece com os chamados. Na lista de referências, o link abre o documento no próprio Drive.

| Formato no Drive | Situação |
|---|---|
| Google Docs, Google Sheets, Google Slides | Lidos direto |
| PDF, `.docx`, `.xlsx`, `.csv`, `.txt`, `.md` | Lidos direto |
| `.doc`, `.xls`, `.pptx` antigos | Não lidos. Abra no Drive e salve como Google Docs/Sheets ou PDF |
| PDF escaneado (imagem) | Não é lido. O log avisa |

O acesso é feito por uma **conta de serviço**: um usuário técnico do Google Cloud que só enxerga as
pastas compartilhadas com ele, e só para leitura. É gratuito e não pede cartão.

### Passo 1: criar o projeto no Google Cloud
1. Acesse **console.cloud.google.com** com a sua conta da empresa (não use Gmail pessoal).
2. No seletor de projetos, no topo, clique em **Novo projeto**. Nome: `glpi-ia`. Em
   **Organização**, deixe o domínio da empresa. Clique em **Criar** e selecione o projeto.
3. Menu **APIs e serviços → Biblioteca**, procure **Google Drive API** e clique em **Ativar**.
4. Menu **IAM e administrador → IAM → Permitir acesso**: adicione outro administrador ou um grupo da
   TI como **Proprietário**, para o projeto não depender de uma só pessoa.

### Passo 2: criar a conta de serviço e a chave
1. Menu **IAM e administrador → Contas de serviço → Criar conta de serviço**.
2. Nome: `glpi-ia-drive`. Clique em **Criar e continuar**. Não precisa dar nenhum papel: clique em
   **Continuar** e **Concluir**.
3. Clique na conta criada → aba **Chaves** → **Adicionar chave → Criar nova chave → JSON → Criar**.
   Um arquivo `.json` é baixado.
4. Renomeie para `credenciais-drive.json` e mova para `C:\glpi-ia`. Apague a cópia de Downloads.
5. Copie o **e-mail** da conta, algo como `glpi-ia-drive@glpi-ia-123456.iam.gserviceaccount.com`.

Se aparecer *"A criação de chaves de conta de serviço está desativada"*, a organização bloqueia
chaves por padrão. Como administrador: **IAM e administrador → Políticas da organização**, procure
**Disable service account key creation** (`iam.disableServiceAccountKeyCreation`), clique em
**Gerenciar política**, escolha **Substituir a política do recurso pai** e defina **Desativado**
somente para o projeto `glpi-ia`. Talvez você precise se dar o papel **Administrador de políticas da
organização** na organização antes.

**A chave é uma senha.** Quem tiver o arquivo lê as pastas compartilhadas com a conta. Deixe a pasta
`C:\glpi-ia` acessível só para administradores. Se a chave vazar, apague-a na aba **Chaves** e crie
outra.

### Passo 3: compartilhar as pastas com a conta de serviço
Sempre como **Leitor**, e desmarque **Notificar pessoas**:

| Onde está | Como compartilhar |
|---|---|
| Pasta no "Meu Drive" | Botão direito na pasta → **Compartilhar** → cole o e-mail da conta |
| Drive compartilhado inteiro | Abra o Drive compartilhado → **Gerenciar membros** → cole o e-mail |
| Uma pasta de um Drive compartilhado | Botão direito na pasta → **Compartilhar** → cole o e-mail |
| Um arquivo avulso (com `pastas = *`) | Botão direito no arquivo → **Compartilhar** → cole o e-mail |

As subpastas entram automaticamente. **Atalhos** também são seguidos: dá para criar uma pasta
"Base IA" com atalhos para documentos espalhados e compartilhar só ela.

Se o Drive avisar que **não é permitido compartilhar fora da organização**, é porque o e-mail da conta
de serviço é de fora do domínio. No **Admin Console**: **Apps → Google Workspace → Drive e Documentos
→ Configurações de compartilhamento**, permita o compartilhamento externo, se quiser só para a
unidade organizacional de quem vai compartilhar. Em Drives compartilhados, confira também nas
configurações do próprio Drive a opção que permite pessoas de fora da organização.

### Passo 4: configurar e testar
1. Instale as bibliotecas novas:
   ```powershell
   cd C:\glpi-ia
   .\.venv\Scripts\pip install -r requirements.txt
   ```
2. No `config.ini`, copie a seção `[drive]` do `config.exemplo.ini` e preencha:
   ```ini
   [drive]
   ativado = sim
   credenciais =
   pastas = *
   anonimizar =
   ```
   Com `pastas = *`, a IA lê **tudo o que foi compartilhado com a conta de serviço**: arquivos
   avulsos, pastas e Drives compartilhados. Para incluir um documento novo, basta compartilhá-lo
   com o e-mail da conta; para tirar, remova o compartilhamento. A mudança vale na próxima indexação.

   Para limitar a algumas pastas, troque o `*` pelos links delas, separados por vírgula. Também vale
   só o ID, que é o código depois de `folders/`.
3. Teste: `.\.venv\Scripts\python testar_conexao.py`. O item 5 mostra o e-mail da conta, cada pasta e
   quantos arquivos serão lidos. Se uma pasta falhar, ela não foi compartilhada com esse e-mail.
4. Indexe: `.\indexar.bat`.

### Como funciona
- A cada indexação (12:00 e 19:00), a pasta é percorrida. Só arquivos **novos ou alterados** são
  baixados e relidos; os demais vêm do cache em `dados\drive_cache.json`. Arquivo apagado no Drive
  sai do índice.
- Arquivos sem texto (só imagens, PDF escaneado) ou com defeito também ficam no cache e não são
  baixados de novo, a menos que sejam alterados no Drive. Erros do próprio Google (ex.: "Internal
  Error") são tentados de novo na indexação seguinte.
- O cache é gravado a cada 20 arquivos lidos: se a indexação for interrompida (limite de 3 horas
  da tarefa, máquina reiniciada), a próxima continua de onde parou.
- Documentos Word feitos em modelos com caixas de texto ou campos de formulário também são lidos.
- Caracteres quebrados que alguns PDFs devolvem viram "�" e não param mais a indexação. Os avisos
  "Ignoring wrong pointing object" (PDF fora do padrão, mas legível) não aparecem mais no log.
- Se o Drive estiver inacessível (internet fora, chave apagada, pasta descompartilhada), os
  documentos da última indexação são mantidos e o log `logs\indexar.log` mostra o erro.
- O link abre o documento no Drive com o login de quem clicou. Quem não tiver acesso ao arquivo
  verá "Solicitar acesso", mas o trecho usado pela IA aparece no chat para todos. Por isso, **não
  compartilhe com a conta** pastas com senhas, dados de clientes ou informações restritas.
- A pasta local `documentos\` continua funcionando junto. Dá para usar as duas.

**Indexação com muito mais itens que o normal** (ex.: centenas de milhares "para processar"): alguma
pasta grande foi compartilhada com a conta de serviço. Para ver de onde vêm os trechos:

```powershell
cd C:\glpi-ia
.venv\Scripts\python.exe contar_drive.py
```

Tire do compartilhamento as pastas que não ajudam a resolver chamados (pacotes de atualização,
backups, planilhas de dados), **ou** deixe-as de fora pelo `config.ini`, sem mexer no Drive:

```ini
[drive]
; nome da pasta, em qualquer nível, separados por vírgula (aceita * e ?)
ignorar_pastas = Atualizações do ERP, Evidências
; nome do arquivo (aceita * e ?)
ignorar_arquivos = export*.txt
; arquivos que viram mais trechos que isso ficam fora do índice (0 = sem limite)
max_trechos_arquivo = 1000
```

- Pastas e arquivos ignorados somem do índice na próxima indexação e não são mais baixados.
- `max_trechos_arquivo` (padrão 1000, mesmo sem escrever no `config.ini`) tira do índice exportações
  de dados enormes (logs, listas de usuários, layouts). Um procedimento comum vira menos de 50 trechos.
  O log da indexação lista os arquivos que ficaram de fora por isso.
- Se o Google recusar por excesso de pedidos (`userRateLimitExceeded` no log), a IA tenta de novo
  sozinha, esperando até cerca de 1 minuto. Se ainda assim falhar, mantém os documentos da última
  indexação, já sem as pastas ignoradas. Nesse caso, espere uns 10 minutos e rode de novo.

**Documento novo não aparece nas respostas:**
1. Abra `http://IP-DA-IA:8090/saude`. `ultima_indexacao` precisa ser **depois** de quando o
   arquivo foi colocado no Drive, e `arquivos` mostra quantos documentos estão no índice.
2. Se a data estiver velha, a tarefa **Indexar** não está terminando. Veja quando rodou e o
   resultado (0 = ok; 267009 = ainda rodando; 267014 = encerrada antes de terminar, pelo limite de 3 horas ou à mão):
   ```powershell
   Get-ScheduledTaskInfo -TaskPath "\GLPI IA\" -TaskName "Indexar" | Format-List LastRunTime, LastTaskResult, NextRunTime
   ```
   e o fim do log: `Get-Content C:\glpi-ia\logs\indexar.log -Tail 40`. Para indexar na hora:
   `.\indexar.bat` dentro de `C:\glpi-ia`.
3. No log, a linha de arquivos ignorados mostra documentos que não puderam ser lidos (formato não
   suportado ou PDF escaneado, só imagem, sem texto).
4. O arquivo precisa estar **dentro** de uma pasta configurada em `[drive] pastas` (ou `pastas = *`)
   e compartilhado com o e-mail da conta de serviço.

## Perguntas sobre o inventário

No mesmo chat, a IA responde sobre o inventário e os usuários do GLPI, por exemplo:

| Assunto | Exemplos |
|---|---|
| Equipamentos de alguém | "Quais equipamentos são do João Silva?" (computador, monitores, telefone, periféricos, ativos personalizados), "qual o ramal da Maria?" |
| Busca de equipamentos | "De quem é o monitor patrimônio PAT-0102?", "quais impressoras tem na Expedição?", "qual o IP da Zebra da Expedição?", "liste os switches", "quem está com o IP 192.168.0.50?", "o que tem na faixa 192.168.1.?", "me leva ao computador do João" (o cartão abaixo da resposta abre o equipamento no GLPI) |
| Ficha de um computador | "Qual o IP do PC-FIN-01?", "quanta memória tem o computador do João?" (também processador, discos, MAC, último boot, compra e garantia) |
| Memória, processador e disco | "Algum computador tem menos de 8 GB de memória?", "quais PCs têm 16 GB ou mais?", "quem tem processador i3?", "computadores com HD/SSD menor que 256 GB", "Core i5 com menos de 8 GB no Financeiro". O disco considerado é o **C:**. Mostra memória, processador e disco de cada um, e avisa quantos computadores estão sem o dado no inventário |
| Programas e atualizações | "Quais computadores têm a KB5034441?", "quais **não** têm?", "quem tem o AnyDesk?", "o que está instalado no PC-FIN-01?" |
| Usuários | "O João está ativo?", "qual o e-mail da Maria?", "de quais grupos o Pedro faz parte?", "quais usuários estão inativos?", "quem tem perfil Super-Admin?", "quem não entra no GLPI há 90 dias?" |
| Garantia | "Quais equipamentos têm garantia vencendo nos próximos 60 dias?", "quais notebooks estão fora da garantia?", "quando foi comprado o PC-FIN-01?", "computadores comprados antes de 2020", "quais PCs têm mais de 5 anos?" |
| Saúde do parque | "Quais computadores não enviam inventário há 30 dias?", "quem está com menos de 10% livre no disco?", "quais computadores estão sem reiniciar há 30 dias?" |
| Contagens | "Quantos equipamentos temos de cada tipo?", "quantos computadores por sistema operacional?", "quantos monitores de cada modelo?" |
| Chamados abertos por alguém | "Quais chamados o João abriu?", "histórico de chamados da impressora IMPRESSORA-01" |
| Lista de chamados | "Quais os chamados pendentes do João?" (João = técnico), "liste os chamados sem atribuição", "chamados atrasados", "chamados da categoria Rede esta semana", "chamados abertos de prioridade alta ou maior", "chamados com impressora no título", "os 10 chamados abertos mais antigos", "tem chamado aberto para o PC-FIN-01?" |
| Números de chamados | "Quantos chamados tivemos em novembro de 2026?", "quantidade de chamados por categoria este mês", "quantos chamados o técnico Pedro resolveu em outubro?", "quantos chamados estão atrasados?", "tempo médio de solução por técnico no ano", "chamados por mês em 2026" |

### Números de chamados (estatísticas)

Perguntas de **quantidade** ("quantos", "por categoria", "por técnico", "por mês", "atrasados",
"tempo médio") são respondidas com uma **contagem direta no MySQL**, não pelos chamados parecidos
da busca. Por isso o número bate com o GLPI.

- **Período:** a IA converte "novembro de 2026", "este mês", "mês passado", "semana passada" etc. em
  datas. "Hoje", "ontem", "esta semana", "semana passada", "últimos 7/30 dias", "este mês", "mês
  passado", "este ano" e "ano passado" chegam à IA **já calculados**, porque o modelo errava a conta.
  A semana vai de segunda a domingo. A resposta sempre diz o período usado. Mês sem ano = o mais recente.
- **Data usada:** por padrão conta os chamados **abertos** no período. Para "quantos o Pedro
  **resolveu**/solucionou/fechou em novembro", conta pela data de **solução**. Essa troca é feita
  pelo programa, não pelo modelo, porque o modelo às vezes esquecia.
- **Equipamento:** "tem chamado aberto para o PC-FIN-01?" ou, depois de perguntar pelo computador de
  alguém, "tem chamado aberto para esse computador?" filtram pelos chamados ligados ao equipamento
  (aba Itens do chamado). Se o equipamento não existir, a IA avisa em vez de listar todos.
- Se o modelo tentar usar um filtro que a consulta não tem, o filtro não é aplicado e a IA avisa,
  em vez de responder como se tivesse filtrado.
- **Filtros:** categoria (inclui as subcategorias), técnico, grupo técnico, requerente, status
  (abertos, novos, em atendimento, pendentes, solucionados, fechados, atrasados), tipo (incidente ou
  requisição), origem (e-mail, telefone...) e local.
- **Agrupar por:** categoria, técnico, grupo técnico, requerente, status, tipo, prioridade, origem,
  local, mês, dia ou dia da semana.
- **Junto com o total:** situação, tipo, prazo (SLA: dentro e fora) e tempo médio/mediano de solução
  em horas (em dias quando passa de 48 horas). Se a média for muito maior que a mediana, a IA mostra
  as duas: poucos chamados que ficaram abertos por meses puxam a média para cima.
- Se o técnico ou o requerente citado não existir no GLPI (nome digitado errado), a IA avisa, em vez
  de responder só "não há chamados".
- Chamados na lixeira não entram. Um chamado com dois técnicos conta para cada um deles no
  agrupamento por técnico.
- Abaixo da resposta aparecem só alguns chamados de exemplo (os mais recentes), com link.
- Também filtra por **sem atribuição** (sem técnico e sem grupo), **prioridade** ("alta" ou "alta ou
  maior") e **palavra no título**.

### Lista de chamados

Para **ver quais** são os chamados ("quais", "liste", "mostre"), a IA usa os mesmos filtros da
contagem e devolve a lista: nº, título, status, prioridade, técnico, grupo, requerente, datas e prazo
(com "atrasado" sim/não). Cada **#número** na resposta é um link para o chamado no GLPI, e os cartões
abaixo da resposta trazem o técnico, a prioridade e o prazo.

- Sem nenhum filtro, mostra os chamados **abertos**.
- "Chamados atrasados" sem período = os **em aberto** que já passaram do prazo. Com período ("que
  atrasaram em novembro"), entram também os já solucionados fora do prazo.
- Ordem: mais recentes (padrão), **mais antigos** ("os abertos há mais tempo") ou **prazo** ("os que
  vencem primeiro").
- Lista até 100 chamados. A resposta mostra os **15** primeiros (cada chamado vira uma linha longa,
  e 30 levavam quase 3 minutos para escrever) e os cartões abaixo mostram até 30. A resposta sempre
  diz o total. Para ver todos, use a busca de chamados do próprio GLPI.
- "Chamados do João", "pendentes do João" e "atribuídos ao João" buscam pelo **técnico**. Só
  "chamados que o João **abriu**/solicitou" busca pelo requerente. Se a resposta vier trocada, deixe
  claro na pergunta ("onde o João é o técnico").
- "Pendentes" sem mais detalhes vale como **em aberto** (novo, em atendimento ou pendente). Para só o
  status Pendente do GLPI, pergunte "com status Pendente". Se não houver nenhum no status pedido, a
  IA diz quantos estão abertos em cada status.

Tipos de equipamento cobertos: computadores, monitores, telefones, impressoras, periféricos,
equipamentos de rede e os **ativos personalizados** do GLPI 11 (Configurar → Ativos). Num tipo
personalizado, use o nome dele na pergunta, por exemplo "quais celulares corporativos...".

**Como funciona:**
1. Se a mensagem fala de equipamento, software, KB, IP, usuário, garantia etc., a IA primeiro decide
   se é um pedido de **dados** do GLPI ou um **problema** para resolver. "O computador do João não
   liga" continua indo para os chamados.
2. Para pedidos de dados, ela escolhe uma ou mais das **consultas prontas** do `inventario.py` e
   preenche os parâmetros. A IA não escreve SQL: as consultas são fixas, só de leitura, com limite
   de linhas e de 10 segundos no MySQL.
3. A consulta roda **na hora** no GLPI. Os dados são os do cadastro e do último inventário de cada
   equipamento. Abaixo da resposta, as referências trazem cartões com a ficha resumida e o link para
   o equipamento ou usuário no GLPI.

Essas perguntas levam alguns segundos a mais, por causa da etapa de decisão. Mensagens que não
falam desses assuntos não passam por essa etapa.

**Memória do modelo:** a "memória" de trabalho do modelo (6144 tokens na RTX 2060) é pequena. Quando
ela enche, o começo das instruções é cortado, e a IA repete itens, esquece o total, escolhe a
consulta errada ou demora minutos. Por isso:
- na etapa de decisão, a IA recebe só as consultas do assunto da pergunta (chamados, usuários ou
  equipamentos), e não as 15;
- nas listas longas, a IA lê só nome, usuário e o dado pedido. Modelo, série, login etc. continuam
  nos cartões abaixo da resposta;
- se o resultado ainda for grande, a IA lê menos itens, a resposta diz quantos está mostrando e a
  lista completa (até 30) fica nos cartões;
- nas conversas longas, a IA relê só o começo das respostas anteriores.

**Limites:**
- A garantia depende de a aba **Gestão** (compra e garantia) estar preenchida no GLPI. A IA avisa
  quantos equipamentos não têm garantia cadastrada.
- "Último login" de um equipamento é o último usuário que entrou nele, segundo o agente de
  inventário. O "último acesso ao GLPI" de um usuário é o login no portal, não no Windows.
- Monitores e periféricos não têm data de inventário no GLPI.
- "Sem reiniciar" lista só computadores **ligados**: os que enviaram inventário dentro do período e
  cujo último boot é mais antigo que ele. Os que pararam de enviar inventário aparecem à parte, como
  "sem inventário recente", porque podem estar desligados ou fora da rede. Para ver esses, pergunte
  "quais computadores não enviam inventário há X dias".
- O tamanho do disco considera só o **C:**.
- "Pouco espaço em disco" ignora discos com menos de 10 GB (partições de recuperação e EFI, que
  vivem quase cheias).
- Idade e "comprados antes de" dependem da **data de compra** na aba Gestão do GLPI. A IA avisa
  quantos equipamentos não têm essa data, contando também os que não têm nada na aba Gestão. Se
  quase nenhum tiver a data, a IA diz que **não dá para responder**, em vez de dizer
  "nenhum computador tem mais de 5 anos".
- Quando a pergunta fala em "computadores" ou "notebooks", só computadores entram na conta, mesmo que
  o modelo esqueça de pedir o tipo.
- Em listas de usuários, contas sem nome (como a conta "glpi") aparecem pelo login, e a resposta
  diz quantos estão ativos e inativos.
- Em "usuários que não entram há N dias", **todos** da lista estão sem entrar (inclusive os que nunca
  entraram). "Ativo" ali só diz se a conta está habilitada.

### Liberar as tabelas do inventário no MySQL

No servidor do GLPI (Ubuntu), entre no MySQL como administrador:

```bash
sudo mysql
```

E rode:

```sql
GRANT SELECT ON glpi.glpi_computers TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_locations TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_states TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_computermodels TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_computertypes TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_manufacturers TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_items_operatingsystems TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_operatingsystems TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_operatingsystemversions TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_softwares TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_softwareversions TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_items_softwareversions TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_items_devicememories TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_items_deviceprocessors TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_deviceprocessors TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_items_disks TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_ipaddresses TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_networkports TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_items_tickets TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_tickets_users TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_monitors TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_monitormodels TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_monitortypes TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_phones TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_phonemodels TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_phonetypes TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_printers TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_printermodels TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_printertypes TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_peripherals TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_peripheralmodels TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_peripheraltypes TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_networkequipments TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_networkequipmentmodels TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_networkequipmenttypes TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_assets_assets TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_assets_assetdefinitions TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_assets_assetmodels TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_assets_assettypes TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_useremails TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_groups TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_groups_users TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_profiles TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_profiles_users TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_usertitles TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_usercategories TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_infocoms TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_suppliers TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_tickets TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_itilcategories TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_groups_tickets TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT ON glpi.glpi_requesttypes TO 'glpi_ia'@'IP-DA-IA';
GRANT SELECT (id, name, firstname, realname, is_active, is_deleted, phone, phone2, mobile, registration_number, locations_id, usertitles_id, usercategories_id, groups_id, users_id_supervisor, last_login, date_creation, begin_date, end_date, authtype) ON glpi.glpi_users TO 'glpi_ia'@'IP-DA-IA';
EXIT;
```

A tabela de usuários é liberada **só nas colunas de cadastro**: nome, login, ativo, telefones,
matrícula, cargo, local, grupo, supervisor, último acesso e tipo de autenticação. A IA **não**
consegue ler senhas (hash), tokens de API, tokens de recuperação de senha nem 2FA. Os e-mails ficam
em outra tabela (`glpi_useremails`).

Se o usuário `glpi_ia` foi criado com outro host (o que aparece depois do `@` em
`SHOW GRANTS FOR 'glpi_ia'@'...';`), use esse mesmo host nos comandos. Pode rodar a lista inteira de
novo sem problema: o MySQL ignora permissões que já existem.

### Testar e ativar
1. Teste: `.\.venv\Scripts\python testar_conexao.py`. O item 6 mostra quantos equipamentos de cada
   tipo e quantos usuários ativos existem, ou quais tabelas ainda estão sem permissão.
2. Reinicie a tarefa **Busca** (ver "Reiniciar a página").

Para desligar, use `ativado = nao` na seção `[inventario]` do `config.ini`.

## Ajustes úteis (`config.ini`)

- `similaridade_minima`: se aparecerem resultados sem relação, aumente (ex.: 0.55). Se não aparecer
  nada para perguntas que deveriam ter resposta, diminua (ex.: 0.35).
- `resultados`: quantos chamados mostrar por busca.
- `data_inicial`: ignora chamados muito antigos (ex.: `2022-01-01`), útil se o histórico antigo
  for de sistemas que já não existem.
- `incluir_privados`: inclui acompanhamentos privados. Como só a TI usa, pode ser útil, mas eles
  podem conter informações sensíveis.
- `resposta_tokens` (seção `[ia]`, padrão 1200): teto do tamanho de cada resposta, umas 40 linhas.
  Se uma resposta se perder e começar a repetir, ela para aí, em vez de rodar por minutos até dar erro.
- `contexto_tokens` (seção `[ia]`): a "memória" do modelo, 6144 na RTX 2060. Se a placa for trocada
  por uma com mais memória, 8192 ou mais dá mais folga para listas longas e conversas compridas.

Depois de mudar `data_inicial` ou `incluir_privados`, rode `.\indexar.bat --tudo` para refazer o
índice.

## API

`GET http://IP-DA-IA:8090/api/buscar?q=texto&n=5` retorna os resultados em JSON.
`GET /saude` retorna quantos documentos estão indexados e quando foi a última indexação.
`POST /api/conversar/json` com `{"mensagens": [{"role": "user", "content": "pergunta"}]}` devolve a
resposta da IA, o modo (`inventario` ou `chamados`), as referências e, em `consultas`, quais
consultas prontas do inventário a IA escolheu e com quais filtros. Isso ajuda a entender uma
resposta errada.
