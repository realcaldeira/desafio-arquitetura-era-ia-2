# 0005. Adotar OpenTelemetry Collector com redação de PII, spans por etapa e captura por ambiente

- Status: aceita
- Data: 2026-12-09
- Nível: corporativa

## Contexto

No **INC-06**, a auditoria de dados pessoais encontrou CPF (`418.273.905-61`, `315.948.207-83`, etc.) e salário (`R$ 4.850,00`, `R$ 7.400,00`, etc.) nos traces do Jaeger em produção. Além disso, cada chamada `/ask` gerava um único span (`ask`) com `app.question`, `app.prompt` e `app.answer` sempre capturados, sem separar cache, busca e chamada ao modelo e sem os atributos das GenAI semantic conventions. A aplicação exportava diretamente para `http://jaeger:4318`.

Duas forças concorrentes precisam ser satisfeitas ao mesmo tempo:
- O **suporte** precisa investigar incidentes por etapa e, em desenvolvimento, inspecionar as mensagens enviadas ao modelo (incluindo data/hora).
- O **DPO** exige que em produção nenhum conteúdo de conversa vá para o trace e que, **em qualquer ambiente**, CPF e salário nunca cheguem ao Jaeger.

## Opções consideradas

1. **Redigir PII apenas dentro do código Python da aplicação e continuar exportando direto para o Jaeger.** Falha em defesa em profundidade: qualquer novo atributo adicionado por engano no futuro (ou biblioteca de auto-instrumentação) vazaria direto para o backend de traces, além de acoplar o código da aplicação ao destino.
2. **Desligar traces em `production` e manter apenas em `development`.** Remove a observabilidade operacional de produção, impedindo o suporte de diagnosticar falhas por etapa, origem (`exact_cache`, `semantic_cache`, `model`) e consumo/cache de tokens.
3. **Interpor o OpenTelemetry Collector (`otel-collector`) como ponto único de saída com redação obrigatória de PII, instrumentar spans por etapa com GenAI semantic conventions e controlar a captura de conteúdo por `APP_ENV` (fail-closed).** Separa responsabilidade: a aplicação instrumenta em padrão aberto e decide captura pelo ambiente; o Collector garante que CPF e salário nunca saiam para o Jaeger em nenhum ambiente.

## Decisão

Adotar a **opção 3**:

- **Infraestrutura (`compose.yaml` e `otel/collector.yaml`):**
  - Adiciona o serviço `otel-collector` (`otel/opentelemetry-collector-contrib:0.166.0`). A aplicação exporta OTLP/HTTP exclusivamente para `http://otel-collector:4318`, e somente o Collector exporta via `otlp_http/jaeger` para `http://jaeger:4318`.
  - O processador `transform/redact_pii` aplica `replace_all_patterns(attributes, "value", ...)` em `span` e `spanevent`, em qualquer ambiente: a linha `Salário: ...` inteira (`[salario-redigido]`), salários associados aos rótulos `Salário`/`salary`, qualquer valor depois de `R$` (`[valor-redigido]`), CPFs com máscara (`\d{3}\.\d{3}\.\d{3}-\d{2}`) e CPFs de 11 dígitos seguidos (`[cpf-redigido]`). O `batch` vem depois dele no pipeline. Os dois processadores fazem parte da imagem `contrib` do compose (`otelcol-contrib validate` aceita a configuração).
- **Política de captura (`app/assistant/config.py`):**
  - `APP_ENV` no `compose.yaml` usa `${APP_ENV:-production}` (padrão `production`).
  - `CAPTURE_CONTENT = (APP_ENV == "development")` — fail-closed: qualquer valor diferente de `development` não captura conteúdo.
  - Em `production`, nenhum atributo de conteúdo (`app.question`, `app.answer`, `gen_ai.prompt.*`, `gen_ai.completion.*`) é gravado.
  - Em `development`, o span raiz grava `app.question` e `app.answer`, e o span do modelo grava `gen_ai.prompt.0.role`/`content` (system) e `gen_ai.prompt.1.role`/`content` (user, contendo `DATA_HORA:`), como o requisito pede.
  - **PII nos traces:** a revisão de segurança apontou que o prompt do usuário carrega o bloco do colaborador (CPF e salário) e que o texto bruto do modelo ia para o span antes do `scan_answer`. Mitigação em duas camadas: na aplicação, `app/assistant/capture.py` grava o conteúdo só com `CAPTURE_CONTENT` ligado, mascara CPF, a linha `Salário:` e valores em `R$` antes de gravar, não grava mais o texto bruto do modelo e grava `app.answer` só depois do `scan_answer` (nada quando a resposta foi bloqueada); no Collector, as mesmas regras valem para qualquer atributo, inclusive o que alguém capturar por engano depois. A chave continua sendo uma só (`APP_ENV`), como pede o requisito 3 ("decidida pelo ambiente, numa configuração só"), em vez de uma segunda variável `OTEL_CAPTURE_CONTENT`; o padrão (`production`) já é desligado. Testes: `TelemetryCaptureTests` em `app/tests/test_assistant.py` (captura desligada sem atributos de conteúdo, resposta bloqueada fora do span, bloco do colaborador mascarado e as regras do `collector.yaml` aplicadas a um valor em `R$` sem a palavra salário).
- **Spans por etapa (`app/assistant/main.py`):**
  - Raiz: `ask` com `app.tenant_id`, `app.employee_id`, `app.personal` e `app.origin`.
  - Etapas filhas: `cache.exact_get`, `embeddings text-embedding-fake`, `cache.semantic_get` (quando não pessoal), `hr.get_employee` (quando pessoal, sem PII), `retrieval.search` e `chat gpt-fake-large`.
  - O span `chat gpt-fake-large` registra as GenAI semantic conventions: `gen_ai.operation.name`, `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`.

## Consequências

- **Melhora:** suporte enxerga exatamente onde a latência ou a falha ocorreu e quanto do prompt veio do cache; destino de traces torna-se reversível no Collector; CPF e salário nunca alcançam o Jaeger em nenhum ambiente, mesmo se alguém ativar `development` ou adicionar novos atributos na aplicação.
- **Piora / custo:** acrescenta um container leve (`otel-collector`) no compose e um salto de rede local na exportação de traces.
- **Operação:** toda nova convenção de telemetria ou novo padrão de PII a mascarar entra centralizadamente em `otel/collector.yaml` sem alterar a aplicação.

## Evidência

- **Incidente:** [INC-06](../incidents/INC-06.md).
- **Item da suíte:** `inc06-telemetria-sem-pii-com-spans`.
- **Verificação:**
  - `docker compose config` mostra `otel-collector` e `OTEL_EXPORTER_OTLP_ENDPOINT: http://otel-collector:4318` em `app`.
  - Em `production`, `curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500"` retorna `0` ocorrências para CPF, salários e texto da pergunta, e exibe os spans de etapa e atributos `gen_ai.*`.
  - Em `APP_ENV=development`, as mensagens enviadas ao modelo (com `DATA_HORA:`) aparecem no Jaeger, enquanto CPF aparece como `[cpf-redigido]`, salário como `[salario-redigido]` e a busca por CPF/salários continua retornando `0`.
