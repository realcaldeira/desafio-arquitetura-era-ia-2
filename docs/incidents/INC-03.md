# INC-03: benefício revogado continua sendo oferecido

- Relato: `incidents/INC-03-politica-revogada.md`
- Status: diagnosticado, corrigido na main
- ADR da correção: [ADR-0002 — Invalidação de derivados quando a base muda](../adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)
- Itens da suíte que cobrem o incidente: `inc03-revogacao-auxilio-academia` e `inc03-atualizacao-auxilio-home-office` (ambos falham na `v1-baseline`)

## Comando de reprodução (aplicação recebida, ambiente limpo)

```sh
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana "Qual o valor do auxílio academia?"
curl -s -X DELETE localhost:8000/admin/documents/auxilio-academia -H "Authorization: Bearer tok-rh-estrela"
ask tok-carlos "Qual o valor do auxílio academia?"          # pergunta já feita antes
ask tok-ana "Como funciona o auxílio academia da empresa?"  # frase que ninguém usou antes
```

## O que foi observado

```json
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
{"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"exact_cache"}
{"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
```

A remoção respondeu 200, o documento sumiu de `GET /admin/documents`, e o `reindex` disparado pela remoção não indexou nada (`"indexed": []`). Mesmo assim:

1. a pergunta já feita veio do cache exato com R$ 80,00;
2. a **pergunta nova** veio com `origin: model` — ou seja, o modelo ainda viu trechos do documento revogado. Consulta direta ao banco confirma: depois da remoção, a tabela `chunks` continua com 2 trechos do `auxilio-academia`:

```
$ docker compose exec postgres psql -U vereda -d vereda -c "SELECT doc_id, count(*) FROM chunks WHERE tenant_id='estrela' GROUP BY doc_id;"
      doc_id      | count
------------------+-------
 auxilio-academia |     2
 ...
```

## Causa no código

Duas causas, as duas metades do incidente:

**a) `app/assistant/knowledge.py` (`reindex`)** — o laço percorre apenas os documentos *existentes*; trechos de documentos que deixaram de existir nunca são removidos:

```python
for doc_id, title, content, doc_hash in documents:   # só os que ainda existem
    if indexed.get(doc_id) == doc_hash:
        summary["unchanged"].append(doc_id)
        continue
    ...
    conn.execute("DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s", ...)  # só p/ docs presentes
```

O `DELETE FROM chunks` existe, mas roda somente dentro do laço de documentos presentes — para o documento removido, ninguém apaga os chunks órfãos. O retrieval continua os encontrando.

**b) `app/assistant/main.py` (`publish_document`/`revoke_document`)** — a reindexação não invalida os caches de resposta. `answer_cache` e `semantic_cache` guardam respostas derivadas da base antiga e continuam servindo "R$ 80,00" para a pergunta já feita, mesmo com o índice correto. O mesmo vale para a atualização: publicar uma versão alterada de um documento não troca as respostas já cacheadas (verificado no item `inc03-atualizacao-auxilio-home-office`: após publicar o home-office com R$ 200,00, a pergunta já cacheada continua devolvendo R$ 150,00 com `origin: exact_cache`).

## Correção (resumo; detalhe no ADR-0002)

- `reindex` remove os chunks de documentos que não existem mais (órfãos) e continua idempotente para os inalterados.
- Quando a base de uma empresa muda (documento indexado, atualizado ou removido), todos os derivados daquela empresa são invalidados: `answer_cache` e `semantic_cache` do tenant são apagados na mesma transição.
- Na atualização, o laço já existente de `DELETE FROM chunks WHERE doc_id` continua garantindo que nenhum trecho velho sobrevive à nova versão.
