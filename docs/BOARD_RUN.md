# Board: mostrar o que uma rodada (`rite run`) está fazendo

## Contexto

O board já tem um painel de rodada, mas ele só muda quando um passo **termina**. Na rodada real em
`GT3-PC-ENHANCED` (fase 1 de `tracado-ideal-windows`) o primeiro passo leva mais de uma hora, e durante
todo esse tempo o painel mostra só `rite run · running · 0 step(s), $0.00`. Não dá para saber qual
passo roda, há quanto tempo, se está parado, o que já gastou nem quanto falta para o teto.

Causas, no código:

- O diário só recebe o evento `step` no fim do passo ([rite_lib/run.py](rite_lib/run.py), laço de `run()`).
  Não existe evento de início de passo.
- O passo roda com `subprocess.run(... --output-format json)` em `run_step`: a saída só existe quando
  a sessão acaba. Nada do que acontece dentro dela é visível.
- `Board.run` ([rite_lib/board.py:106](rite_lib/board.py#L106)) repassa 6 campos por passo; o diário guarda muito mais
  (`why`, `phase`, `turns`, `usage`, `denied`, `audit`, `check_errors`, `verify`, `weak_criteria`,
  `stashed`) e os eventos `decision`, `verify`, `control`, `note`, `second-review` nem são lidos.
- O que a rodada devolve no fim (`look_at`, `dropped`, `worktree`) só sai no JSON do terminal.

Objetivo: com o board aberto, responder sem ir ao terminal: **o que roda agora, há quanto tempo, o que
já fez, quanto gastou e quanto pode gastar, o que vem depois, e por que parou**.

O board continua somente leitura.

## Etapa 1 — Mostrar o que o diário já sabe (sem mexer na execução do passo)

Baixo risco: só eventos novos no diário e mais campos no painel.

**Diário** ([rite_lib/run.py](rite_lib/run.py)):

- Evento `start` passa a levar os limites em vigor e onde a rodada trabalha: `max_steps`, `budget_usd`,
  `phase_budget_usd`, `step_timeout_s`, `pid`, `worktree` (caminho e ramo, quando há) e `repos`
  (caminhos efetivos, já com `RITE_REPOS` aplicado: o processo do board não herda essa variável).
- Evento novo `step-start`, antes de `run_step`: `n`, `command`, `args`, `phase`, `why`, `prompt`,
  `model`, `heads` (HEAD de cada repositório, que o laço já calcula).
- Registro do passo ganha o que o laço já tem em mãos e hoje descarta: `closed` (itens que viraram
  `done` no passo: `done_before` já existe), `opened` (fixes novos: `fixes_before` já existe) e
  `decisions` (IDs perguntados no passo).
- Função nova `advice(stop) -> str`: uma linha "o que fazer agora" por motivo de parada (hoje esse
  texto só existe em [commands/_run.body.md](commands/_run.body.md)); usada também por `render()`.

**Board** ([rite_lib/board.py](rite_lib/board.py), [rite_lib/board.html](rite_lib/board.html)):

- `Board.run` devolve: limites e checkout do `start`; `current` (o `step-start` sem `step`
  correspondente); passos com todos os campos; `events` (decisões, verificações, critérios fracos,
  achados descartados, segunda revisão) em ordem; depois da parada, `advice`, `look_at`
  (`risk.cycle_risk` + `run.weak_criteria`, já existentes) e `dropped` (`run.notes`).
- `Board.runs`: rodadas anteriores do ciclo, resumidas (data, passos, custo, motivo da parada).
- Painel novo:
  - **Cabeçalho**: estado, tempo decorrido contando no navegador, fase, checkout (ramo, commits à
    frente), `pid`.
  - **Barras**: gasto / teto, passos / máximo, tempo do passo atual / `step_timeout_s` (sem limite, `0` ou `-1`: só o tempo decorrido).
  - **Passo atual**: comando, motivo, há quanto tempo.
  - **Passos concluídos**: uma linha por passo, que abre para mostrar itens fechados e abertos (com
    link), turnos, tokens, negações, auditoria, veredito de cada verificação, critérios fracos,
    arquivos postos em stash, fim do texto do relatório.
  - **Linha do tempo** dos eventos da rodada.
  - **Parada**: motivo, detalhe, `advice`, "vale olhar" e achados descartados.
  - **Rodadas anteriores**, recolhidas.
- Lista de ciclos: selo `running` com passo atual e custo no cartão do ciclo.
- Tabelas de tarefas e fixes: item em andamento no passo atual marcado; nota de risco na tarefa.

## Etapa 2 — Atividade ao vivo dentro do passo

**Execução do passo** (`run_step`): trocar `--output-format json` por `--output-format stream-json
--verbose` e ler a saída linha a linha (`subprocess.Popen` + thread leitora), em vez de esperar o fim.

- A última linha (`type: result`) traz os mesmos campos de hoje (`total_cost_usd`, `num_turns`,
  `usage`, `permission_denials`, `is_error`, `result`): `_parse_output` já lê a última linha JSON.
- Tempo limite passa a ser do condutor: ao estourar, encerra o grupo de processos (sessão e filhos).
- Arquivo de estado ao vivo `run-<ciclo>.live.json` na pasta do diário, reescrito de forma atômica no
  máximo uma vez por segundo:
  - `session_id`, `turns`, tokens de entrada e saída somados, `last_output_at`;
  - `activity`: últimas 15 ações (ferramenta + resumo curto: comando Bash cortado em 120 caracteres,
    caminho do arquivo em Read/Edit/Write, descrição em Agent);
  - `agents`: subagentes abertos agora (chamada Agent sem resultado), com descrição e há quanto tempo;
  - `text`: última fala curta do modelo;
  - `denied`: negações vistas até aqui.
- Fluxo bruto do passo guardado em `run-<ciclo>/step-<rodada>-<n>.jsonl` (fora do git), para olhar
  depois; ficam as últimas 5 rodadas.
- Chave nova `[run].live = true`; `false` volta ao comportamento de hoje.
- A conferir antes de implementar: formato exato do `stream-json` na versão instalada (`claude -p
  "oi" --output-format stream-json --verbose`), em especial mensagens de subagente.

**Board**:

- Rota leve `/api/run?folder=` (só rodada + ao vivo) e evento SSE próprio `run`. Hoje qualquer mudança
  manda a página recarregar o ciclo inteiro; com arquivo mudando a cada segundo isso não serve.
  `Board.snapshot` separa a impressão digital dos arquivos de estado da dos arquivos de rodada.
- Cartão do passo atual ganha: feed de atividade, subagentes ativos, turnos e tokens, e **aviso de
  silêncio** ("sem saída há 6 min") em amarelo quando `last_output_at` envelhece.
- **Commits do passo**: `git log <heads>..HEAD` em cada repositório do `start.repos`, calculado no
  board quando o estado muda (hash curto e assunto).
- Atividade só é servida em endereço local; com `--host` externo fica oculta, salvo
  `rite serve --show-activity` (comandos podem citar caminhos e dados do projeto).

## Etapa 3 — Contexto e aviso

- **Trilho da fase**: executar → revisar → consertar → revisar fase, com o ponto atual destacado e o
  próximo passo previsto (`run.next_step`, que já existe e não custa nada).
- **Previsão**: custo estimado do que falta (`run.estimate`, já existe) ao lado do gasto real.
- **Rodada em worktree**: enquanto não houver `--land`, o estado dos itens no checkout principal está
  atrasado. O board lê o ciclo do worktree indicado no `start` e avisa "mostrando o ramo da rodada,
  N commits ainda não trazidos" — também quando o ramo não está à frente mas a pasta do ciclo ali tem
  mudança sem commit (um passo que iniciou uma tarefa ou fix), avisando que o `--land` não traz isso.
- **Aviso no navegador**: título da aba muda e notificação do navegador (com permissão) quando a
  rodada para ou entra decisão na fila.

## Fora deste projeto

- Responder decisões pelo board (ele é somente leitura; `/rite:decide` segue sendo o caminho).
- Parar ou iniciar rodada pelo board.
- Parada automática por silêncio (`idle_timeout_s`): só o aviso visual entra agora.

## Defeitos achados hoje, a corrigir junto

- `rite serve --restart` encerra também o shell que o lançou: casa processos pelo texto da linha de
  comando ([rite_lib/boardproc.py](rite_lib/boardproc.py)); deve exigir que o processo seja o servidor.
- `rite permissions` lista trechos que não são comando (`[Graphics] RacingLine=off`, `require … >0`):
  o primeiro code span de um critério só entra se começar por algo executável.

## Arquivos

- Alterados: [rite_lib/run.py](rite_lib/run.py), [rite_lib/board.py](rite_lib/board.py), [rite_lib/board.html](rite_lib/board.html),
  [rite_lib/config.py](rite_lib/config.py) (`[run].live`), [rite_lib/cli.py](rite_lib/cli.py) (`--show-activity`),
  [rite_lib/boardproc.py](rite_lib/boardproc.py), [tests/fake_claude.py](tests/fake_claude.py) (emitir `stream-json`),
  [tests/test_run.py](tests/test_run.py), [tests/test_board.py](tests/test_board.py), [docs/RUN.md](docs/RUN.md),
  [docs/CONFIG.md](docs/CONFIG.md), [templates/rite.toml](templates/rite.toml), CHANGELOG.
- Reaproveitado: `run.read_journal`, `run.next_step`, `run.estimate`, `run.notes`,
  `run.weak_criteria`, `run.worktree_info`, `risk.cycle_risk`, `gitutil.run`.

## Verificação

- Unitários com o `claude` falso: `step-start` no diário antes do passo; `Board.run` com passo em
  curso; arquivo ao vivo sendo atualizado durante um passo lento do falso; tempo limite mata o grupo;
  `live = false` igual a hoje; `/api/run` e evento `run`; atividade oculta fora de endereço local.
- `python -m unittest discover tests` e `python tools/build_commands.py --check`.
- No navegador (Playwright, como na entrega do painel atual): rodada falsa lenta, conferir cada bloco
  do painel e ausência de erro no console.
- Real: `python tests/e2e/run_driver.py --budget 2.5` com o board aberto, e uma rodada em
  `GT3-PC-ENHANCED` acompanhada pelo board.

## Entrega

Uma etapa por commit (com testes), push a cada commit. Este documento pode ir para
`docs/BOARD_RUN.md` no primeiro commit, se quiser o projeto versionado no repositório.
