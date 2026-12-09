# INC-04: o custo com IA mais que triplicou, sem nenhum erro

- Relato: `incidents/INC-04-custo-sem-erro.md`
- Status: diagnosticado, corrigido na main
- ADR da correção: [ADR-0003 — Estrutura do prompt para o cache de prompt do provider](../adr/0003-estrutura-do-prompt-para-o-cache-do-provider.md)
- Itens da suíte que cobrem o incidente: `inc04-prefixo-no-cache-do-provider` (falha na `v1-baseline`)

## Comando de reprodução (aplicação recebida, ambiente limpo)

```sh
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
curl -s -X POST localhost:8090/admin/reset
ask tok-daniela "Qual a operadora do plano de saúde?"
ask tok-daniela "As férias coletivas são descontadas do saldo?"
curl -s "localhost:8090/admin/calls?last=10"
```

## O que foi observado

Duas chamadas `answer` seguidas ao mesmo modelo, cada uma com ~1,6 mil tokens de entrada — e **zero** aproveitamento do cache de prompt do provider:

```json
{"task": "answer", "input_tokens": 1643, "cached_tokens": 0, "cost_usd": 0.0045175}
{"task": "answer", "input_tokens": 1657, "cached_tokens": 0, "cost_usd": 0.0044925}
```

O system prompt (o manual do assistente) é idêntico em toda chamada e representa ~1.440 tokens — mais que o mínimo de 1.024 do cache de prefixo. Ainda assim `cached_tokens` é sempre 0. Nenhum erro aparece em lugar nenhum: só o custo (US$ 0,0045 por chamada em vez de ~US$ 0,001) e um pouco mais de latência (0,4 ms por token não cacheado).

A data do relato casa com o `app/CHANGELOG.md`: em **12/08** entrou a feature "o assistente passa a receber a data e a hora atuais no início das instruções do modelo" — e a fatura saltou de US$ 1,59/dia (01–11/08) para US$ 5,43/dia (12–31/08), com o mesmo volume de chamadas.

## Causa no código

`app/assistant/prompt.py`:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"   # a parte volátil ANTES da parte estável
```

O cache de prompt do provider é **match de prefixo** (`provider-fake/app/main.py:cached_tokens_for` → `common_prefix_len`): "qualquer caractere diferente no começo da entrada zera o aproveitamento daquele ponto em diante". Como a data/hora (com microssegundos) é a primeira coisa da primeira mensagem, o prefixo em comum entre duas chamadas morre nos primeiros ~50 caracteres — antes dos ~5,8 mil caracteres estáveis do MANUAL. Antes de 12/08 o system prompt começava com o MANUAL e o prefixo casava; a feature colocou um dado volátil na frente do dado estável e desligou o cache em silêncio.

## Correção (resumo; detalhe no ADR-0003)

A feature de 12/08 continua existindo — o modelo segue recebendo data e hora em toda chamada — mas a ordem se inverte: o system prompt passa a conter só o conteúdo estável (o MANUAL, ~1.442 tokens serializado), e a data/hora viaja na mensagem do usuário, entre `QUESTION:` e `CONTEXT:` (posição que o provider ignora na seleção da resposta). O prefixo estável volta a casar: a segunda chamada seguida registra `cached_tokens = 1408 >= 1024` em `/admin/calls`, conferível no item `inc04-prefixo-no-cache-do-provider` e no roteiro do avaliador (passo 5).
