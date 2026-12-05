---
name: Esteira
description: Orquestrador local de tarefas de código em kanban com git worktrees, planejamento, QA e review. Use quando o usuário pedir para rodar tarefas autônomas em lote, criar ou acompanhar um board, adicionar tarefas com critérios de aceite, responder perguntas do planner, revisar/mesclar mudanças ou diagnosticar tarefas presas.
---

# Esteira

O Esteira é um CLI local que roda agentes de código (`opencode`, `dsh` ou
qualquer CLI via `shell`) em tarefas isoladas por `git worktree`. Cada tarefa
passa por planejamento, build, QA e review antes do merge.

```
backlog -> ready -> building -> qa -> review -> done
              ^         |        |       |
              |         v        v       v
              +------ blocked <---+-------+
```

## Quando usar

- O usuário quer delegar uma ou várias tarefas de código a um agente e
  acompanhar por kanban.
- Precisa de isolamento por branch/worktree, QA obrigatório e review antes do
  merge.
- Quer responder perguntas do planner, revisar, rejeitar, retentar ou mesclar
  tarefas.

Não use para uma edição única e trivial que você mesmo pode fazer diretamente.

## Pré-requisitos

- Repositório git com pelo menos um commit e a branch base existente (`main`
  por padrão).
- CLI `esteira` no `PATH` (veja "Ambiente local" no fim).
- Agente configurado no `esteira.yaml` e disponível no `PATH`.
- Sempre comece com `esteira doctor`.

## Fluxo de trabalho

### 1. Preparar

```bash
esteira doctor          # confere repo, branch, agente e QA
esteira init            # só se ainda não existir esteira.yaml
```

Se o `doctor` apontar agente ausente, ajuste `agent.command` no
`esteira.yaml`. Veja `references/esteira.yaml` para o template comentado.

### 2. Adicionar a tarefa

```bash
esteira add "Adicionar endpoint /health" \
  -d "Crie GET /health retornando 200 e {\"status\":\"ok\"}. Use o framework já existente. Inclua teste." \
  -a "GET /health responde 200" \
  -a "o teste cobre o endpoint" \
  -a "a suíte completa passa"
```

Regras para uma boa tarefa:

- Título curto e específico.
- Descrição com **o que**, **onde**, **restrições** e **como validar**.
- Critérios de aceite verificáveis (não "funciona bem").
- Dependências com `--depends T-001,T-002`.
- Prioridade com `--priority 1` (menor = mais cedo).
- Se a tarefa for grande, deixe o planner dividir; não fatie manualmente sem
  necessidade.

### 3. Processar

```bash
esteira run --once      # uma passada pela fila e sai
esteira run             # daemon contínuo; deixe o terminal aberto
```

Só existe **um daemon por repositório** (lock em `.esteira/daemon.lock`).
O comando `esteira web` é apenas interface: sem `run`, a fila não anda.

### 4. Acompanhar

```bash
esteira status
esteira list -a
esteira show T-001
esteira web             # http://127.0.0.1:8765
```

`ready` significa "elegível"; o processamento começa quando o card vai para
`building`. Se ficar em `ready`, provavelmente não há daemon rodando.

### 5. Intervir

```bash
esteira answer T-001 "use Postgres"   # destrava blocked com perguntas
esteira review T-001                  # re-roda o review automático
esteira approve T-001                 # merge manual (review.mode: human)
esteira reject T-001 "faltam testes"  # devolve ao agente
esteira retry T-001                   # zera tentativas, volta para ready
esteira ready T-001                   # move manualmente para a fila
esteira rm T-001                      # remove tarefa e worktree
```

### 6. Conferir o resultado

```bash
git log --oneline --graph
git show --stat <merge-sha>
# rode a suíte de testes do repositório
```

## Ciclo de vida e contrato do agente

| Estado | Significado |
|---|---|
| `backlog` | aguardando dependências ou entrada na fila |
| `ready` | elegível, aguardando um worker |
| `building` | agente trabalhando no worktree |
| `qa` | comandos de QA rodando |
| `review` | review automático ou humano |
| `blocked` | precisa de humano (pergunta, falha, conflito) |
| `done` | mesclada na base |

O agente sinaliza pelo exit code:

| Código | Ação do pipeline |
|---|---|
| `0` | sucesso; commita, roda QA e review |
| `2` | precisa de humano; vai para `blocked` na hora |
| `3` | nada a fazer; vai para `done` sem commit |
| outro | falha; retry até `max_attempts` |

Tarefas-pai criadas por um plano só viram `done` quando todas as subtarefas
terminam.

## Configuração essencial

- `agent.kind`: `opencode`, `dsh` ou `shell`.
- `agent.command`: comando base; com opencode, inclua `--auto` e o modelo.
- `planner.enabled`: divide tarefas grandes ou pede informação.
- `planner.command` / `review.command`: overrides por etapa. Com opencode,
  use `--agent plan` para planner e reviewer não editarem arquivos.
- `qa.commands`: lista de argv; falha volta para `building` com o log.
- `review.mode`: `auto` (segundo agente) ou `human`.
- `merge.push`: `false` por padrão; nada sai da máquina sem você ligar.
- `max_parallel`: workers simultâneos; `max_attempts`: retries por tarefa.

## Regras de operação

- Leia o diff antes de confiar em `review.mode: auto` num repositório
  importante.
- O agente herda o ambiente do processo. Rode o daemon num shell sem segredos
  desnecessários.
- Se o reviewer falhar por quota/timeout/saída inválida, a tarefa fica em
  `review`; use `esteira review` em vez de gastar retries do builder.
- Conflito de merge vai para `blocked`; resolva no worktree ou ajuste a base e
  use `retry`.
- Não faça `git push` nem merge manual sem pedido explícito do usuário.

## Diagnóstico

- `esteira: comando não encontrado` → ative o venv ou crie o symlink em
  `~/.local/bin`.
- Tarefa parada em `ready` → não há `esteira run` rodando; inicie ou use
  `--once`.
- Tarefa em `building` por muito tempo → veja `esteira show`, timeout do
  agente e logs.
- `agent executable not found` → `esteira doctor` e ajuste `agent.command`.
- Review sempre falhando → modelo/cota; troque `review.command` ou use
  `review.mode: human`.
- Nada foi commitado → veja o evento `retry`/`blocked` e o output do agente em
  `esteira show`.

## Ambiente local

Nesta máquina o CLI está em:

```
/home/fabio/Documentos/Projeto Padrão/.venv/bin/esteira
```

e também em `~/.local/bin/esteira` (symlink). O projeto de referência e o
README completo ficam em `/home/fabio/Documentos/Projeto Padrão`.
