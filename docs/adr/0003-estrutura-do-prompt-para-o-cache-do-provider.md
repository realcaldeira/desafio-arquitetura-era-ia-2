# 0003. Manter prefixo estável no system prompt e mover data/hora para a mensagem do usuário

- Status: aceita
- Data: 2026-12-09
- Nível: software

## Contexto

No **INC-04**, a fatura diária do provider saltou de US$ 1,59/dia (01–11/08) para US$ 5,43/dia (12–31/08) sem aumento de volume nem erros HTTP. Em 12/08 (`app/CHANGELOG.md`), a data e a hora atuais passaram a ser inseridas no início do `system_prompt()` em `app/assistant/prompt.py`:

```python
return f"Data e hora atual: {now}\n\n{MANUAL}"
```

O `provider-fake` (como os providers reais) implementa prompt caching por **match exato de prefixo** (`cached_tokens_for`), exigindo pelo menos 1.024 tokens em comum (arredondados em blocos de 128) para cobrar entrada cacheada a 10% do preço (US$ 0,25/1M vs US$ 2,50/1M) e eliminar a latência de 0,4 ms/token de entrada não cacheado. Com o timestamp (com microssegundos) nos primeiros caracteres, o prefixo comum morria em ~20 caracteres e `cached_tokens` era sempre `0`, desperdiçando os ~1.440 tokens constantes de `MANUAL`.

Restrição: a feature de 12/08 deve ser preservada — o modelo precisa continuar recebendo a data e a hora atuais em toda chamada.

## Opções consideradas

1. **Remover a data e a hora do prompt.** Restauraria o cache, mas quebraria a feature de 12/08 e violaria uma restrição explícita do produto.
2. **Truncar a data/hora para apenas o dia (`YYYY-MM-DD`) no início do `system_prompt()`.** Restauraria o cache dentro do mesmo dia, mas removeria a hora atual e ainda quebraria o cache à meia-noite — além de manter dado variável antes do bloco estático, antipadrão para prompt caching.
3. **Deixar o `system_prompt()` contendo exclusivamente o `MANUAL` estático e enviar `DATA_HORA: <iso>` na mensagem do usuário (entre `QUESTION:` e `CONTEXT:`).** O prefixo serializado `<|system|>\n{MANUAL}\n<|user|>\nTASK: answer\nQUESTION: ` passa a ser idêntico em todas as chamadas (mais de 1.400 tokens), mantendo data e hora completas em toda chamada e respeitando o formato do `provider-fake` (que ignora linhas entre `QUESTION:` e `CONTEXT:`).

## Decisão

Adotar a **opção 3** em `app/assistant/prompt.py`:

- `system_prompt()` retorna apenas `MANUAL` (conteúdo 100% estático, ~5.740 caracteres / ~1.435 tokens).
- `build_messages()` inclui `DATA_HORA: {current_datetime()}` na mensagem `user`, logo após `QUESTION:` e antes de `EMPRESA:` e `CONTEXT:`.

Conta do impacto por chamada de ~1.650 tokens de entrada e ~40 tokens de saída (com 1.408 tokens em cache):
- **Sem cache (`cached_tokens = 0`):** `(1650 × 2,50 + 40 × 10,00) / 1.000.000 ≈ US$ 0,00453` por chamada.
- **Com cache (`cached_tokens = 1408`):** `(242 × 2,50 + 1408 × 0,25 + 40 × 10,00) / 1.000.000 ≈ US$ 0,00136` por chamada (~70% de redução de custo e ~563 ms a menos de latência de processamento de entrada).

## Consequências

- **Melhora:** chamadas seguidas ao modelo voltam a atingir `cached_tokens >= 1024`, reduzindo o custo em ~70% e a latência de entrada, preservando integralmente a data e a hora atuais em toda chamada.
- **Piora:** nenhuma regressão funcional; qualquer conteúdo dinâmico adicionado no futuro ao prompt precisa respeitar a regra de ir **depois** do prefixo estático.
- **Operação:** `gen_ai.usage.cache_read.input_tokens` passa a ser emitido no span `chat gpt-fake-large` ([ADR-0005](0005-politica-de-telemetria-captura-e-redacao.md)), tornando quedas silenciosas de cache visíveis imediatamente nos traces.

## Evidência

- **Incidente:** [INC-04](../incidents/INC-04.md).
- **Item da suíte:** `inc04-prefixo-no-cache-do-provider`.
- **Verificação:** após `POST /admin/reset` no `provider-fake` e duas perguntas distintas que chegam ao modelo, `GET /admin/calls?last=10` registra `cached_tokens = 1408` (`>= 1024`) na segunda chamada `answer`; subindo em `APP_ENV=development`, o atributo `gen_ai.prompt.1.content` do span `chat gpt-fake-large` no Jaeger mostra `DATA_HORA:` com data e hora atuais.
