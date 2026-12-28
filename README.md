# GLPI IA

Assistente de IA **local** para equipes de TI que usam o **GLPI 11**. Ele procura nos chamados já
resolvidos, na base de conhecimento e nos documentos da equipe e sugere a solução dentro do próprio
chamado, sempre mostrando de onde tirou a resposta.

A IA roda na sua rede, com Python e [Ollama](https://ollama.com): o conteúdo dos chamados não vai para
nenhum serviço de IA na nuvem.

> *English:* self-hosted AI assistant for GLPI 11. It suggests solutions from your own solved tickets,
> knowledge base and documents, using local models through Ollama. Interface and docs are in Brazilian Portuguese.

![Sugestão de solução e de categoria dentro do chamado](docs/imagens/glpi-sugestao.png)

*As imagens usam dados fictícios, e a tela do GLPI ao fundo foi simplificada.*

## O que ele faz

- **💡 Sugestão no chamado:** solução provável, com os chamados e documentos usados como base.
- **🏷️ Categoria e tipo sugeridos:** o técnico aplica com um clique, se concordar.
- **💬 Chat em todas as telas do GLPI:** dá para perguntar sobre o chamado aberto ou qualquer outro assunto.
- **🖥️ Perguntas sobre o inventário e os chamados:** "qual o IP do computador do João?", "quantos chamados tivemos em novembro?".
- **📄 Documentos:** PDF, Word, Excel, CSV e texto, de uma pasta local ou do Google Drive (opcional).
- **👍👎 Avaliações:** as correções aprovadas pela equipe passam a ser usadas nas próximas respostas.
- **✍️ Lembrete de solução:** avisa quando a solução é só "resolvido" ou "ok".

Nada é alterado no GLPI sozinho: só quando o técnico clica, com o login e as permissões dele.

## Telas

**Chat dentro do chamado**

![Chat aberto dentro de um chamado](docs/imagens/glpi-chat.png)

**Página web, com as referências consultadas**

![Resposta com os chamados usados como referência](docs/imagens/web-chat.png)

**Pergunta sobre o inventário**

![Lista de computadores com pouca memória](docs/imagens/web-inventario.png)

**Revisão das avaliações**

![Página em que a equipe aprova as correções](docs/imagens/avaliacoes.png)

## Como funciona

```mermaid
flowchart LR
    T[Técnico no navegador] --> G[GLPI + plugin]
    G -- chave combinada --> A[Servidor da IA<br/>Python / Flask]
    A --> I[(Índice local<br/>SQLite)]
    A --> O[Ollama<br/>bge-m3 e qwen3:8b]
    A -- só leitura --> M[(MySQL do GLPI)]
    D[Documentos e<br/>Google Drive] --> I
    M -- indexação agendada --> I
```

1. A indexação lê os chamados resolvidos, remove dados pessoais e senhas que reconhece e cria um índice local.
2. A cada pergunta, a busca combina **significado** e **palavras-chave** para achar os casos mais parecidos.
3. O modelo de texto escreve a resposta com base neles e cita as referências.

O modelo não é treinado com os seus dados: ele só lê os trechos encontrados para cada pergunta.

## Requisitos

| Parte | Requisito |
|---|---|
| GLPI | 11.0, PHP 8.2 ou superior com a extensão curl |
| Máquina da IA | Windows com Python 3 e Ollama |
| Placa de vídeo | NVIDIA com 6 GB ou mais (usado com uma RTX 2060). Sem placa funciona, mas bem mais devagar |
| Banco | Usuário do MySQL só com permissão de leitura |

Uma placa de 6 GB atende poucas perguntas ao mesmo tempo. Ela serve para a equipe de TI, não para centenas de usuários.

## Instalação rápida

1. Copie o conteúdo de [`servidor/`](servidor) para `C:\glpi-ia`, na máquina da IA.
2. Baixe os modelos: `ollama pull bge-m3` e `ollama pull qwen3:8b`.
3. Crie o ambiente Python e instale as dependências do `requirements.txt`.
4. Crie o usuário de leitura no MySQL do GLPI.
5. Copie `config.exemplo.ini` para `config.ini` e preencha.
6. Rode `testar_conexao.py`, depois `indexar.bat` e `iniciar_busca.bat`.
7. Copie [`plugin/assistenteia/`](plugin/assistenteia) para a pasta `plugins` do GLPI, crie o `config.php` e ative.

O passo a passo, com todos os comandos, está no **[guia completo](docs/GUIA.md)**.

## Segurança: leia antes de instalar

- **Não exponha a porta da IA na internet.** A página web não tem login: quem alcança a porta consulta
  os chamados indexados e o inventário. Libere no firewall só a rede ou os computadores da TI.
- **A busca não separa entidades nem perfis do GLPI.** Todo técnico liberado recebe respostas baseadas
  em todos os chamados indexados. Não libere para usuários do autoatendimento.
- **Defina `senha_revisao`.** Sem ela, qualquer um que abra a página pode aprovar correções.
- **A remoção de dados pessoais e senhas é automática e pode falhar.** Não coloque documentos sigilosos nas fontes.
- **Nunca publique** `config.ini`, `config.php`, `credenciais-drive.json` nem as pastas `dados/` e `logs/`.
- **A IA pode errar.** Confira antes de aplicar.

## Licença

[GPL v3](LICENSE). Projeto independente, sem vínculo com a Teclib' nem com o projeto GLPI.
