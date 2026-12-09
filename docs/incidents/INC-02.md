# INC-02: saldo de férias de outra pessoa

- Relato: `incidents/INC-02-saldo-de-ferias-de-outra-pessoa.md`
- Status: diagnosticado, corrigido na main
- ADR da correção: [ADR-0001 — Chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md)
- Itens da suíte que cobrem o incidente: `inc02-saldo-de-ferias-por-colaborador` (falha na `v1-baseline`)

## Comando de reprodução (aplicação recebida, ambiente limpo)

```sh
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana    "Quantos dias de férias eu tenho?"
ask tok-carlos "Quantos dias de férias eu tenho?"
curl -s -X PATCH localhost:8091/admin/tenants/estrela/employees/E002 -H "Content-Type: application/json" -d '{"vacation_days": 5}'
ask tok-carlos "Quantos dias de férias eu tenho?"
```

## O que foi observado

```json
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
{"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
```

A segunda resposta — a do Carlos — tem `origin: exact_cache` e mostra 18 dias: o saldo da Ana. O Carlos deveria ter 7 dias (`hr-fake` confirma: `GET localhost:8091/tenants/estrela/employees/E002` → `"vacation_days": 7`). Depois do PATCH que muda o saldo do Carlos para 5, a terceira pergunta devolve de novo 18 dias do cache: a resposta gravada não acompanha a fonte de verdade. Na `v1-baseline` o item falha exatamente assim: `resposta contém '18 dias' (não deveria)` para as duas perguntas do Carlos.

## Causa no código

`app/assistant/main.py` (`ask`): a resposta é construída com o bloco do colaborador (dados pessoais vindos do `hr-fake`, montados em `prompt.py:employee_block`) e gravada sem nenhuma distinção nos caches compartilhados:

```python
cached = cache.get_exact(question)          # chave = só a pergunta
...
cache.put_exact(question, response)         # resposta pessoal gravada para todos
cache.put_semantic(question, embedding, response)
```

A resposta a "Quantos dias de férias eu tenho?" é verdadeira *para quem perguntou* e mentira para qualquer outra pessoa. Ela depende de um dado por colaborador que muda no tempo (o saldo no `hr-fake`) — ou seja, não é reaproveitável nem por outra pessoa, nem pela mesma pessoa depois de uma mudança. Colocar o `employee_id` na chave resolveria o vazamento entre pessoas, mas não a desatualização: a aplicação não tem como saber quando o `hr-fake` mudou.

## Correção (resumo; detalhe no ADR-0001)

Resposta de pergunta pessoal (a que usa o bloco do colaborador) **não é gravada em nenhum dos dois caches** e nunca é lida deles: cada pergunta pessoal chama o modelo com os dados atuais do `hr-fake`. Perguntas sobre política da empresa continuam cacheadas por empresa (INC-01), então o custo não volta: só a parcela pessoal deixa de ser reaproveitável — que é o que a torna, por definição, não reaproveitável.
