# Esteira

Orquestrador local de agentes de código em formato kanban: cada tarefa roda
isolada num `git worktree`, passa por planejamento, QA e revisão, e só então é
mesclada na branch principal.

```
backlog -> ready -> building -> qa -> review -> done
              ^         |        |       |
              |         v        v       v
              +------ blocked <---+-------+
```

## Por que existe

Ferramentas como o Forgeo rodam o agente direto na `main` e não isolam nada.
O Esteira faz o oposto:

- **isolamento real** — uma branch e um `git worktree` por tarefa;
- **planejamento** — o agente pode quebrar a tarefa em subtarefas com
  dependências (DAG) ou pedir informação antes de começar;
- **QA obrigatório** — os comandos de teste/lint configurados rodam no
  worktree e uma falha volta a tarefa para `building` com o log anexado;
- **revisão por um segundo agente** — o diff é avaliado antes do merge;
  revisão humana é opcional (`review.mode: human`);
- **autonomia** — daemon com N workers, retry limitado, lock por tarefa,
  notificações apenas quando precisa de você;
- **agnóstico de agente** — `opencode`, `dsh` ou qualquer CLI via
  `agent.kind: shell`.

## Instalação

Requisitos: Python 3.11+, git, e o CLI do agente escolhido no `PATH`. O
repositório precisa ter pelo menos um commit e a branch base (`main` por
padrão) já criada.

```bash
uv venv
uv pip install -e ".[dev]"
# ou, sem instalar:
python -m esteira --help
```

Para chamar `esteira` de qualquer diretório sem ativar o venv:

```bash
ln -sf "$PWD/.venv/bin/esteira" ~/.local/bin/esteira
```

### Skill do OpenCode

O projeto inclui uma skill em `.opencode/skills/esteira/SKILL.md` com o fluxo
de uso, contrato do agente, diagnóstico e um template comentado de
`esteira.yaml`. Para deixá-la disponível em qualquer repositório, registre o
diretório no config global do OpenCode (`~/.config/opencode/opencode.json`):

```jsonc
{
  "skills": ["/caminho/para/esteira/.opencode/skills"]
}
```

Alternativa: criar um link em `~/.config/opencode/skills/esteira` apontando
para `.opencode/skills/esteira`.

Depois o agente pode carregá-la com `@esteira` (ou automaticamente quando a
tarefa envolver orquestração/kanban). O ID da skill é `esteira`.

## Uso rápido

Dentro de um repositório git:

```bash
esteira init                 # cria esteira.yaml e .esteira/
esteira doctor               # confere repo, branch e agente
esteira add "Adicionar endpoint /health" \
  -d "Retorna 200 com {status: ok}" \
  -a "GET /health responde 200" \
  -a "teste cobre o endpoint"

esteira run                  # daemon (Ctrl+C para sair)
esteira run --once           # processa a fila uma vez
esteira web                  # kanban em http://127.0.0.1:8765
```

Em outro terminal:

```bash
esteira status               # contagens e próximas tarefas
esteira list                 # fila
esteira show T-001           # detalhe + eventos
esteira answer T-001 "use Postgres"   # destrava tarefa blocked
esteira approve T-001        # merge manual em review.mode: human
esteira review T-001         # re-roda o review automático num card em review
esteira reject T-001 "faltam testes"
esteira retry T-001
```

## Configuração (`esteira.yaml`)

```yaml
repo: .
base_branch: main
state_dir: .esteira
poll_seconds: 5
max_parallel: 1
max_attempts: 3

agent:
  kind: opencode             # opencode | dsh | shell
  command: null              # ex.: "opencode run" ou "dsh headless"
  timeout_seconds: 1800

planner:
  enabled: true
  max_subtasks: 8
  timeout_seconds: 300
  command: null              # override, ex.: "opencode run --agent plan"

qa:
  commands:
    - ["python", "-m", "pytest", "-q"]
    - ["ruff", "check", "src", "tests"]
  timeout_seconds: 900
  required: true

review:
  mode: auto                 # auto | human
  max_rounds: 1
  timeout_seconds: 600
  command: null              # override, ex.: "opencode run --agent plan"

merge:
  strategy: merge            # merge | squash
  push: false
  remote: origin

notify:
  desktop: true
  webhook: null              # POST JSON para um endpoint (Slack, ntfy, ...)
```

O `esteira init` detecta comandos de QA para Python, Node, Rust e Go. Edite
`esteira.yaml` para ajustar.

### Agentes

| `agent.kind` | Comando padrão | Observação |
|---|---|---|
| `opencode` | `opencode run <prompt>` | prompt como argumento |
| `dsh` | `dsh headless <prompt>` | DeepSeek Harness headless |
| `shell` | `agent.command` | `{prompt}` é substituído; o prompt também vai em `$ESTEIRA_PROMPT` e no stdin |

`planner.command` e `review.command` sobrescrevem o comando só naquelas etapas.
Com opencode, por exemplo, vale usar `--agent plan` no planner e no reviewer
para que eles não editem arquivos:

```yaml
agent:
  kind: opencode
  command: opencode run --auto
planner:
  command: opencode run --agent plan --auto
review:
  command: opencode run --agent plan --auto
```

Se o app desktop do OpenCode estiver instalado mas `opencode` não estiver no
`PATH`, aponte o comando para o CLI empacotado:

```yaml
agent:
  kind: opencode
  command: "~/.config/ai.opencode.desktop/cli/2.4.4-x64/opencode-cli run --auto --model opencode/<modelo>"
```

Modelos gratuitos têm cota apertada e podem falhar no meio do review. Nesse
caso a tarefa fica em `review` e `esteira review T-001` (ou o botão *Retry
automatic review* na UI) roda só o review de novo, sem refazer o build.

Se o reviewer falhar por infraestrutura (quota, timeout, saída sem JSON), a
tarefa fica em `review` para um humano decidir, em vez de gastar tentativas do
builder. Rejeições de código de verdade voltam para `building`.

Num retry, se o agente não produzir mudanças novas mas a branch já tiver um
commit (por exemplo, o QA falhou e o worktree foi mantido), o pipeline valida e
revisa esse commit em vez de descartá-lo.

Todo agente recebe o prompt no argv (exceto `shell`, que também recebe stdin) e
roda com o worktree da tarefa como diretório de trabalho. O processo é iniciado
em um novo *process group* e o grupo inteiro é morto no timeout.

Contrato de saída:

| Código | Significado |
|---|---|
| `0` | sucesso; o pipeline commita, roda QA e revisa |
| `2` | o agente precisa de uma decisão humana → tarefa vai para `blocked` na hora |
| `3` | nenhuma mudança era necessária → tarefa vai para `done` sem commit |
| outro | falha → retry com o log anexado, até `max_attempts` |

## Como o pipeline decide

1. **Promoção**: tarefa em `backlog` cujas dependências estão `done` vira
   `ready`.
2. **Claim atômico**: `ready -> building` só acontece se ninguém pegou antes
   (UPDATE condicional no SQLite).
3. **Planejamento** (primeira tentativa): o agente responde JSON com
   `single`, `plan` (2–8 subtarefas com dependências) ou `questions`. Perguntas
   levam a tarefa para `blocked`; o worktree é descartado.
4. **Build**: o agente implementa; o pipeline commita o resultado.
   O `esteira init` adiciona padrões de lixo (`__pycache__/`, `.venv/`,
   `node_modules/`, caches…) ao `.git/info/exclude` local do repositório, para
   que testes rodados pelo agente não entrem no commit.
5. **QA**: comandos configurados rodam no worktree. Falha → retry com o log no
   prompt; ao esgotar `max_attempts`, `blocked`.
6. **Review**: `auto` chama o segundo agente com o diff; `human` espera
   aprovação na UI/CLI.
7. **Merge**: `git merge --no-ff` na branch base, worktree removido, tarefa
   `done`. Conflito de merge → `blocked`.

Tarefas-pai (resultado de um `plan`) só viram `done` quando todas as subtarefas
terminam.

## Segurança e limites

- O servidor web escuta em `127.0.0.1` por padrão. Não exponha sem colocar
  autenticação na frente.
- O agente herda o ambiente do processo. Rode o daemon num shell sem segredos
  desnecessários, ou use `agent.kind: shell` com um wrapper que limpe o env.
- `merge.push` é `false` por padrão: nada sai da máquina sem você ligar.
- Isto é um MVP. Leia o diff antes de confiar em `review.mode: auto` num repo
  que importa.

## Desenvolvimento

```bash
uv sync --extra dev      # cria/atualiza .venv a partir do uv.lock
uv run pytest -q
uv run ruff check esteira tests
```

O `uv.lock` é versionado para instalações reproduzíveis. O CI roda a mesma
suíte em Python 3.11, 3.12 e 3.13.

Estrutura:

```
esteira/
  models.py        Task, Status, Plan
  db.py            SQLite (WAL) + eventos
  state.py         máquina de estados
  config.py        esteira.yaml
  worktree.py      git worktree + merge
  agents.py        adapters opencode/dsh/shell
  planner.py       decomposição e perguntas
  qa.py            gates
  review.py        revisão por agente
  orchestrator.py  o pipeline
  actions.py       ações humanas (answer/approve/reject/...)
  web.py           FastAPI + kanban
  cli.py           linha de comando
tests/             pytest
```
