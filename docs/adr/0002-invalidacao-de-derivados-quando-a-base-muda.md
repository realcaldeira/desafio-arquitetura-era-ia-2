# 0002. Remover chunks órfãos e invalidar caches do tenant quando a base muda

- Status: aceita
- Data: 2026-12-09
- Nível: solução

## Contexto

No **INC-03**, o RH da Padaria Estrela revogou e excluiu o documento `auxilio-academia` via `DELETE /admin/documents/auxilio-academia`. O documento sumiu de `GET /admin/documents`, mas o assistente continuou respondendo `R$ 80,00` e citando `auxilio-academia` por dois motivos distintos:

1. **Índice vetorial (`chunks`):** `knowledge.reindex()` percorria apenas os documentos presentes em `documents`, deixando intactos os 2 chunks órfãos de `auxilio-academia`. Assim, até perguntas inéditas (`origin: model`) continuavam recuperando o documento revogado.
2. **Caches de resposta (`answer_cache` e `semantic_cache`):** nenhuma mutação da base invalidava respostas já cacheadas. Tanto na revogação quanto na atualização de um documento (ex.: `home-office` da Boreal alterado de `R$ 150,00` para `R$ 200,00`), perguntas já feitas continuavam devolvendo o valor antigo com `origin: exact_cache`.

Tanto `chunks` quanto os caches são estados derivados de `documents` e precisam acompanhar sua fonte de verdade.

## Opções consideradas

1. **Remover apenas os chunks órfãos no `reindex` e confiar em TTL curto nos caches.** Ainda deixaria uma janela de inconsistência após revogação/atualização de benefício — inaceitável para regras oficiais de RH e reprovado pelo roteiro do avaliador (a pergunta imediatamente após `DELETE` ou `POST` já precisa refletir a mudança).
2. **Invalidação seletiva de cache por `document_id` citado em `response.sources`.** Parece mais cirúrgica, mas falha em dois casos reais: (a) respostas `"Não encontrei..."` têm `sources: []`, então uma pergunta que antes não tinha resposta continuaria em cache mesmo depois de o RH publicar um documento novo que a responde; (b) uma resposta baseada em outro documento pode deixar de ser a melhor após atualização de um documento vizinho.
3. **Sincronização completa dos chunks do tenant (removendo órfãos e substituindo alterados em transação) + invalidação total dos caches (`answer_cache` e `semantic_cache`) daquele tenant sempre que houver mudança.** Simples, determinística, preserva o cache de outros tenants e mantém a reindexação idempotente para documentos sem mudança.

## Decisão

Adotar a **opção 3**:

- Em `app/assistant/knowledge.py` (`reindex`):
  - Calcula `orphan_ids = sorted(set(indexed_hashes) - current_ids)` e remove todos os chunks órfãos com `DELETE FROM chunks WHERE tenant_id = %s AND doc_id = ANY(%s)`.
  - Para cada documento cujo conjunto de hashes em `chunks` difere do `content_hash` atual, substitui os chunks dentro de uma transação (`DELETE` + `INSERT`), sem deixar trechos antigos para trás; documentos inalterados continuam pulados.
  - Sempre que `indexed` ou `removed` for não vazio (ou quando chamado com `invalidate_cache=True` na revogação em `main.py`), chama `cache.invalidate_tenant(tenant_id)`. A chamada fica num `finally`: se `llm.embed` ou outro passo falhar no meio da sincronização, depois de um documento já ter sido removido ou alterado, o cache da empresa é invalidado mesmo assim (uma sincronização que não terminou também invalida).
  - Na revogação (`DELETE /admin/documents/{doc_id}` em `main.py`), o cache é invalidado logo depois que `delete_document` remove o documento, antes da reindexação, e de novo no fim dela.
- Em `app/assistant/cache.py`: `invalidate_tenant(tenant_id)` incrementa a geração da base da empresa (`knowledge_generation`) e executa `DELETE FROM answer_cache WHERE tenant_id = %s` e `DELETE FROM semantic_cache WHERE tenant_id = %s`, sem afetar outras empresas.
- **Corrida entre `/ask` e revogação:** um `/ask` que começou antes da revogação podia gravar a resposta depois do `DELETE` dos caches e devolver o conteúdo revogado ao cache. Cada entrada de `answer_cache` e `semantic_cache` guarda a geração da base lida pelo `/ask` antes da busca de trechos; `put_exact`/`put_semantic` descartam a gravação se a geração mudou durante o `/ask`, e `get_exact`/`get_semantic` só aceitam entradas da geração atual. Assim, mesmo uma gravação que escape da checagem nunca é servida depois da revogação. Testes unitários: `test_write_with_old_generation_is_not_read_after_revocation` e `test_embed_failure_during_reindex_still_invalidates_cache`.

## Consequências

- **Melhora:** revogações e atualizações passam a ter efeito imediato para perguntas novas e repetidas; o índice `chunks` nunca acumula órfãos nem mistura versões de um mesmo documento; documentos inalterados continuam sem re-embedding.
- **Piora / custo:** após uma publicação ou remoção de documento pelo RH, o primeiro conjunto de perguntas daquela empresa paga cold start nos caches de resposta (outros tenants não são afetados). Como publicações de RH são raras frente ao volume de perguntas, o trade-off é amplamente favorável.
- **Operação:** o retorno de `POST /admin/documents` e `DELETE /admin/documents/{doc_id}` passa a expor `removed` e `cache_invalidated` (com a nova `generation`) dentro de `reindex`, facilitando auditoria operacional.
- **Schema:** a tabela `knowledge_generation` e a coluna `generation` dos dois caches entram no `CREATE TABLE IF NOT EXISTS` de `db.py`, como o resto do schema; um volume criado antes desta mudança precisa de `docker compose down -v` (o fluxo do avaliador já parte dele).

## Evidência

- **Incidente:** [INC-03](../incidents/INC-03.md).
- **Itens da suíte:** `inc03-revogacao-auxilio-academia` e `inc03-atualizacao-auxilio-home-office`.
- **Verificação pela borda:**
  - Após `DELETE /admin/documents/auxilio-academia` (`tok-rh-estrela`), tanto a pergunta já feita (`"Qual o valor do auxílio academia?"`) quanto uma pergunta nova (`"Como funciona o auxílio academia da empresa?"`) deixam de devolver `R$ 80,00` e deixam de citar `auxilio-academia`, e `SELECT count(*) FROM chunks WHERE tenant_id='estrela' AND doc_id='auxilio-academia'` retorna `0`.
  - Após atualizar `home-office` da Boreal para `R$ 200,00`, `"Qual o valor do auxílio home office?"` passa a responder `R$ 200,00` imediatamente, sem `R$ 150,00`.
