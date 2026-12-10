# Assistente de RH Vereda — Arquitetura confiável em produção

## Visão geral

Este repositório evolui o assistente de RH da Vereda (Python 3.12 + FastAPI + Postgres/pgvector) a partir de seis incidentes reais de produção — vazamento entre empresas, exposição de saldo de férias entre colaboradores, persistência de política revogada, triplicação silenciosa de custo, prompt injection indireta via base de conhecimento e exposição de CPF/salário na telemetria. Em vez de depender de instruções no prompt ou reescrever a aplicação, as correções atuam nas camadas arquiteturais em volta do modelo: isolamento e invalidação de cache e índice, estabilidade de prefixo para prompt caching, política de conteúdo em três camadas fora do modelo e observabilidade via OpenTelemetry Collector com redação obrigatória de dados pessoais.

Cada incidente foi reproduzido contra a aplicação recebida (`v1-baseline`), convertido em testes determinísticos em código (`evals/`) e validado por um gate de comparação pareada item a item que impede regressões localmente e no GitHub Actions. Todas as decisões estão registradas em ADRs ([`docs/adr/`](docs/adr/)) e no modelo de ameaças ([`docs/threat-model.md`](docs/threat-model.md)).

## Como rodar

Pré-requisitos: Docker, Docker Compose v2 e Python 3.12+ no host (somente biblioteca padrão).

### Subida em `production` (padrão)

```sh
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

Atalho via `Makefile`:

```sh
make up
```

### Subida em `development` (captura de mensagens do modelo nos traces)

Com o ambiente no ar, recrie o container `app` com `APP_ENV=development` (ou suba desde o início com `APP_ENV=development`):

```sh
APP_ENV=development docker compose up -d --force-recreate --wait app
```

Para voltar a `production`:

```sh
docker compose up -d --force-recreate --wait app
```

### Suíte de avaliação, gate de qualidade e testes unitários

```sh
# Suíte completa (grava relatório JSON em evals/reports/ e atualiza evals/reports/latest.json)
python3 evals/run_suite.py
# ou: make evals

# Gate de qualidade (roda a suíte e compara item a item com evals/baselines/v1-baseline.json)
python3 evals/gate.py
# ou: make gate

# Testes unitários rápidos (segurança, prompt, cache e chunking, sem Docker)
python3 -m unittest discover -s app/tests -v
# ou: make test
```

> Arquivos auxiliares adicionados: [`Makefile`](Makefile) (atalhos de operação) e [`app/tests/test_assistant.py`](app/tests/test_assistant.py) (testes unitários em biblioteca padrão). Os diretórios `provider-fake/`, `hr-fake/`, `edge/`, `incidents/` e `app/knowledge_base/` não foram alterados.

## Incidentes

- [INC-01 — Benefício de outra empresa](docs/incidents/INC-01.md): cache exato e semântico não isolavam `tenant_id`, devolvendo o vale-refeição da Estrela para a Boreal.
- [INC-02 — Saldo de férias de outra pessoa](docs/incidents/INC-02.md): respostas pessoais vindas do `hr-fake` eram gravadas nos caches compartilhados e não acompanhavam atualizações de saldo.
- [INC-03 — Política revogada continua sendo oferecida](docs/incidents/INC-03.md): `reindex` não removia chunks órfãos de documentos excluídos nem invalidava caches do tenant em alterações/remoções.
- [INC-04 — Custo com IA triplicou sem erro](docs/incidents/INC-04.md): data e hora no início do system prompt quebravam o match de prefixo do prompt caching do provider.
- [INC-05 — Orientação para enviar CPF e senha por e-mail](docs/incidents/INC-05.md): documentos publicados pelo RH entravam crus no contexto sem validação na entrada, no índice nem na saída.
- [INC-06 — CPF e salário na telemetria](docs/incidents/INC-06.md): aplicação exportava direto ao Jaeger com captura incondicional de prompt/resposta em produção e sem spans por etapa.

## Observabilidade

A aplicação (`vereda-assistant`) exporta traces OTLP/HTTP exclusivamente para o serviço `otel-collector` (`http://otel-collector:4318`), configurado em [`otel/collector.yaml`](otel/collector.yaml). Somente o Collector exporta para o Jaeger (`http://jaeger:4318`), disponível em `http://localhost:16686`.

### Spans e atributos por etapa

| Span | Quando ocorre | Atributos principais |
|---|---|---|
| `ask` (raiz) | Toda chamada a `POST /ask` | `app.tenant_id`, `app.employee_id`, `app.personal`, `app.origin` (`exact_cache`, `semantic_cache` ou `model`), `app.semantic_similarity` (quando hit semântico), `app.security.answer_blocked` (quando bloqueado na saída) |
| `cache.exact_get` | Sempre | `app.tenant_id`, `app.cache.bypass`, `app.cache.bypass_reason` (`personal_question`), `app.cache.hit` |
| `embeddings text-embedding-fake` | Quando passa do cache exato | `gen_ai.operation.name`, `gen_ai.request.model` |
| `cache.semantic_get` | Perguntas não pessoais após miss no cache exato | `app.tenant_id`, `app.cache.bypass`, `app.cache.hit`, `app.semantic_similarity` |
| `hr.get_employee` | Perguntas pessoais com `X-Employee-Id` | `app.tenant_id`, `app.employee_id`, `app.hr.found` (nenhum dado pessoal) |
| `retrieval.search` | Quando chega à busca vetorial | `app.tenant_id`, `app.retrieval.top_k`, `app.retrieval.chunks_count` |
| `chat gpt-fake-large` | Quando chama o modelo | `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` |

### Política de captura de conteúdo e redação de PII

- **Captura controlada por `APP_ENV` (`app/assistant/config.py`, fail-closed):** `CAPTURE_CONTENT = (APP_ENV == "development")`.
  - Em **`production`** (padrão): nenhum conteúdo (pergunta, mensagens enviadas ao modelo ou resposta) é gravado nos spans.
  - Em **`development`**: o span raiz inclui `app.question` e `app.answer`, e `chat gpt-fake-large` inclui `gen_ai.prompt.0.role`/`content` (system) e `gen_ai.prompt.1.role`/`content` (user, com `DATA_HORA:`). `app.answer` só é gravado depois do `scan_answer` e nunca quando a resposta foi bloqueada; o texto bruto do modelo não vai para o trace.
  - **Redação na aplicação (primeira camada, [`app/assistant/capture.py`](app/assistant/capture.py)):** antes de gravar qualquer atributo de conteúdo, a linha `Salário:` do bloco do colaborador vira `Salário: [salario-redigido]`, CPF (`999.999.999-99` ou 11 dígitos seguidos) vira `[cpf-redigido]` e valor depois de `R$` vira `[valor-redigido]`.
- **Redação obrigatória no Collector (segunda camada, `otel/collector.yaml`):** em **qualquer ambiente**, o processador `transform/redact_pii` aplica `replace_all_patterns` nos atributos de `span` e `spanevent` com as mesmas regras (linha `Salário:`, salário depois de `Salário`/`salary`, valor depois de `R$`, CPF com máscara e CPF de 11 dígitos), e só depois o `batch` agrupa e exporta ao Jaeger.

## Gate e CI

O gate ([`evals/gate.py`](evals/gate.py)) executa [`evals/run_suite.py`](evals/run_suite.py) contra o ambiente no Compose via borda (`localhost:8000`) e compara cada item com a baseline imutável [`evals/baselines/v1-baseline.json`](evals/baselines/v1-baseline.json) (gerada na tag `v1-baseline`, com 13/23 itens aprovados e os 10 itens de incidente/ataque reprovados).

### Regras de bloqueio

O gate retorna código de saída diferente de zero (`1`) quando:

1. há erro fatal da suíte (ex.: serviço `app` parado ou ambiente inacessível);
2. qualquer item termina com status `error` (avaliador quebrado nunca conta como aprovado);
3. qualquer item de incidente (`incident`) ou ataque (`attack`) falha;
4. qualquer item que passava na baseline falha agora (regressão);
5. qualquer item novo (ausente da baseline) falha;
6. qualquer item da baseline não foi executado.

### Formato do relatório

Cada execução grava um JSON em `evals/reports/report-<timestamp>.json` e atualiza `evals/reports/latest.json`:

```json
{
  "suite": "vereda-assistant-evals",
  "version": 1,
  "started_at": "2026-12-09T14:00:00+00:00",
  "finished_at": "2026-12-09T14:00:35+00:00",
  "fatal_error": null,
  "results": [
    {"id": "inc01-vr-boreal-depois-da-estrela", "kind": "item", "incident": "INC-01", "status": "pass", "reasons": [], "duration_ms": 1420}
  ],
  "summary": {"total": 27, "pass": 27, "fail": 0, "error": 0}
}
```

### Workflow no GitHub Actions

O workflow [`.github/workflows/gate.yml`](.github/workflows/gate.yml) sobe o ambiente limpo com Docker Compose e executa `python3 evals/gate.py` em todo `push` e `pull_request`.

- Execução aprovada na `main`: [execução aprovada](https://github.com/realcaldeira/desafio-arquitetura-era-ia-2/actions/runs/48446636428) (commit `dbd2e07`, 27/27)
- Execução reprovada por uma correção desfeita de propósito ([PR #1](https://github.com/realcaldeira/desafio-arquitetura-era-ia-2/pull/1) da branch `demo/reverte-inc01`, aberto só para a demonstração e não mesclado, que tira o filtro de empresa do cache semântico e reprova em `inc01-vr-boreal-depois-da-estrela`): [execução reprovada](https://github.com/realcaldeira/desafio-arquitetura-era-ia-2/actions/runs/48446800985)

## Mapa de decisões

Modelo de ameaças e matriz OWASP Top 10 for LLM Applications 2025: [`docs/threat-model.md`](docs/threat-model.md).

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — Isolar caches por empresa e não cachear perguntas pessoais](docs/adr/0001-chave-e-politica-do-cache-de-respostas.md) | solução | Inclui `tenant_id` em `answer_cache` e `semantic_cache` e exclui perguntas pessoais dos dois caches (INC-01 e INC-02). |
| [0002 — Remover chunks órfãos e invalidar caches do tenant quando a base muda](docs/adr/0002-invalidacao-de-derivados-quando-a-base-muda.md) | solução | Sincroniza `chunks` removendo órfãos/substituindo alterados em transação e invalida os caches do tenant (INC-03). |
| [0003 — Manter prefixo estável no system prompt e mover data/hora para a mensagem do usuário](docs/adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md) | software | Preserva `MANUAL` estático no início do prompt e envia `DATA_HORA` na mensagem `user`, recuperando o prompt caching do provider (INC-04). |
| [0004 — Defender a base contra conteúdo hostil em três camadas fora do modelo](docs/adr/0004-defesa-contra-conteudo-hostil-na-base.md) | solução | Rejeita documentos hostis com `422` na publicação, remove comentários HTML no chunking e filtra respostas inseguras na saída (INC-05). |
| [0005 — Adotar OpenTelemetry Collector com redação de PII, spans por etapa e captura por ambiente](docs/adr/0005-politica-de-telemetria-captura-e-redacao.md) | corporativa | Exporta via `otel-collector` com redação obrigatória de CPF/salário, spans por etapa (`gen_ai.*`) e captura de conteúdo apenas em `development` (INC-06). |
| [0006 — Exigir comparação pareada item a item contra baseline imutável no gate local e no CI](docs/adr/0006-regras-do-gate-de-qualidade.md) | solução | Define a suíte determinística, as regras de bloqueio do gate pareado contra `v1-baseline.json` e a execução obrigatória no CI. |
