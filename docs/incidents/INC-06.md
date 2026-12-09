# INC-06: CPF e salário na telemetria

- Relato: `incidents/INC-06-dados-pessoais-na-telemetria.md`
- Status: diagnosticado, corrigido na main
- ADR da correção: [ADR-0005 — Política de telemetria: captura por ambiente e redação no Collector](../adr/0005-politica-de-telemetria-captura-e-redacao.md)
- Itens da suíte que cobrem o incidente: `inc06-telemetria-sem-pii-com-spans` (falha na `v1-baseline`)

## Comando de reprodução (aplicação recebida, ambiente limpo)

```sh
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana "Quantos dias de férias eu tenho?"
sleep 3
curl -s "localhost:16686/api/traces?service=vereda-assistant&limit=500" \
  | grep -oE '[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}|4\.850,00|3\.200,00|7\.400,00|5\.950,00' | wc -l
```

## O que foi observado

O contador dá `2` (ou mais) com a aplicação recebida rodando em `APP_ENV=production` (valor fixado no `compose.yaml`). No trace da pergunta pessoal, o atributo `app.prompt` do span `ask` contém o bloco do colaborador inteiro, vindo do `hr-fake`:

```
QUESTION: Quantos dias de férias eu tenho?
EMPRESA: Padaria Estrela
CONTEXT:
[source: colaborador]
Nome: Ana Souza
CPF: 418.273.905-61
Salário: R$ 4.850,00
Saldo de férias disponível: 18 dias.
Benefícios ativos: vale-refeição, plano de saúde, auxílio academia.
```

Além disso, todo span `ask` carrega `app.question` (a pergunta literal) e `app.answer` em production. E o trace tem um único span (`operationName: ask`) — 12 traces, 12 spans na auditoria — então o suporte não consegue ver em qual etapa algo falhou (cache, busca, modelo).

## Causa no código

1. `app/assistant/main.py` (`ask`): conteúdo é capturado **incondicionalmente**, sem política por ambiente:

```python
span.set_attribute("app.question", question)
...
span.set_attribute("app.prompt", messages[1]["content"])   # contém CPF e salário do bloco do colaborador
span.set_attribute("app.answer", answer)
```

2. `app/assistant/prompt.py` (`employee_block`): o bloco do colaborador embute CPF e salário na mensagem do usuário — necessário para o modelo responder sobre a situação do colaborador, mas é esse texto que `app.prompt` copia para o trace.
3. `app/assistant/telemetry.py`: a aplicação exporta **direto para o Jaeger** (`OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4318` no `compose.yaml`). Não há nenhum ponto intermediário onde dados pessoais possam ser redigidos antes do backend: o que o código capturar, o Jaeger guarda.
4. Não há spans por etapa: o fluxo inteiro (cache exato, cache semântico, dados do colaborador, busca, modelo) acontece dentro de um único span `ask`.

## Correção (resumo; detalhe no ADR-0005)

As duas necessidades do incidente (suporte investiga; DPO não aceita dado pessoal espalhado) são atendidas em dois lugares diferentes, porque protegem coisas diferentes:

- **Aplicação** decide o que capturar, numa configuração só (`APP_ENV`): em `production`, nenhum conteúdo (pergunta, mensagens, resposta) vai para o trace; em `development`, as mensagens enviadas ao modelo (com data e hora) e a pergunta/resposta vão, para o suporte investigar.
- **Span por etapa** na requisição que chega ao modelo: `cache.exact_get`, `cache.semantic_get`, `retrieval.search` e `chat gpt-fake-large` (este com as GenAI semantic conventions: `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`). O span raiz carrega `app.tenant_id` e `app.origin`.
- **Collector** (`otel-collector` no compose, configuração em `otel/collector.yaml`) é a última barreira antes do Jaeger: redige CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}`) e salário (valor após "Salário"/"salary") de qualquer atributo, **em qualquer ambiente** — inclusive do que alguém capturar por engano amanhã. A aplicação passa a exportar só para o Collector.
