# 0001. Isolar caches por empresa e não cachear perguntas pessoais

- Status: aceita
- Data: 2026-12-09
- Nível: solução

## Contexto

Dois incidentes críticos vieram da mesma camada — os caches de resposta (`answer_cache` e `semantic_cache`):

- **INC-01:** um colaborador da Metalúrgica Boreal perguntou `"qual é o valor do vale-refeição?"` e recebeu a resposta da Padaria Estrela (`R$ 35,00`, fonte `vale-refeicao`, `origin: semantic_cache`), mesmo com `retrieval.search` filtrando `chunks` por `tenant_id`. Nem a chave do cache exato nem a consulta do cache semântico incluíam a empresa.
- **INC-02:** Carlos Lima (`E002`, saldo de 7 dias) perguntou `"Quantos dias de férias eu tenho?"` logo após Ana Souza (`E001`, saldo de 18 dias) e recebeu `18 dias` com `origin: exact_cache`. Mesmo depois de o RH atualizar o saldo de Carlos para 5 dias no `hr-fake`, o assistente continuou servindo `18 dias` do cache.

Restrição do sistema: tanto o cache exato quanto o cache semântico precisam permanecer ativos para perguntas de política reaproveitáveis dentro da mesma empresa, preservando a economia de chamadas ao provider.

## Opções consideradas

1. **Desligar o cache exato e o cache semântico.** Eliminaria INC-01 e INC-02 imediatamente, mas violaria a restrição de manter os dois caches ativos e multiplicaria o custo e a latência de perguntas repetidas sobre políticas.
2. **Incluir `tenant_id` e `employee_id` na chave de ambos os caches para toda pergunta.** Resolveria o vazamento entre empresas e entre colaboradores, mas fragmentaria o cache de políticas (Carlos não aproveitaria o cache de Ana na mesma empresa) e **não resolveria** a segunda metade do INC-02: quando o saldo muda no `hr-fake`, o assistente não recebe notificação e continuaria servindo o saldo antigo para o próprio colaborador.
3. **Particionar `answer_cache` e `semantic_cache` por `tenant_id` e excluir perguntas pessoais de ambos os caches.** Perguntas de política continuam sendo reaproveitadas por todos os colaboradores da mesma empresa; perguntas sobre a situação do próprio colaborador (`hr.is_personal(question)`) nunca leem nem gravam nos caches e consultam o `hr-fake` em toda requisição.

## Decisão

Adotar a **opção 3**:

- Em `app/assistant/db.py`: `answer_cache` passa a ter `tenant_id NOT NULL` e chave primária composta `(tenant_id, cache_key)`; `semantic_cache` passa a ter `tenant_id NOT NULL` com índice `semantic_cache_tenant_idx (tenant_id)`.
- Em `app/assistant/cache.py`: `exact_key(tenant_id, question)` incorpora `tenant_id` no hash e `get_exact`/`put_exact` filtram por `tenant_id`; `get_semantic` filtra `WHERE tenant_id = %s` antes do ordenamento por distância de cosseno no pgvector.
- Em `app/assistant/main.py`: `hr.is_personal(question)` é avaliado **antes** da consulta aos caches. Quando verdadeiro, a consulta e a gravação em `answer_cache` e `semantic_cache` são puladas (o span `cache.exact_get` registra `app.cache.bypass=true` e `app.cache.bypass_reason="personal_question"`), e a resposta sempre reflete o estado atual do `hr-fake`.

## Consequências

- **Melhora:** elimina o vazamento entre empresas (INC-01) e entre colaboradores (INC-02), garante frescor imediato quando o `hr-fake` muda e mantém o aproveitamento dos dois caches para perguntas de política dentro da mesma empresa.
- **Piora / custo:** perguntas pessoais passam a chamar o modelo em toda ocorrência. O impacto é limitado porque o prefixo do prompt é reaproveitado pelo cache do provider ([ADR-0003](0003-estrutura-do-prompt-para-o-cache-do-provider.md)), e a fatia de políticas continua 100% cacheável por tenant.
- **Operação:** mudanças no schema de `answer_cache` e `semantic_cache` exigem subir o banco com volume limpo (`docker compose down -v`), pois `CREATE TABLE IF NOT EXISTS` não migra tabelas já existentes.

## Evidência

- **Incidentes:** [INC-01](../incidents/INC-01.md) e [INC-02](../incidents/INC-02.md).
- **Itens da suíte:** `inc01-vr-boreal-depois-da-estrela`, `naoreg-cache-mesma-empresa` e `inc02-saldo-de-ferias-por-colaborador`.
- **Verificação pela borda:**
  - Estrela (`tok-ana`) pergunta `"Qual o valor do vale-refeição?"` (`origin: model`, `R$ 35,00`), Boreal (`tok-bruno`) pergunta `"qual é o valor do vale-refeição?"` (não recebe `R$ 35,00` nem `vale-refeicao`) e outro colaborador da Estrela (`tok-carlos`) repete a pergunta (`origin: exact_cache`, `R$ 35,00`, zero chamadas `answer` novas em `/admin/calls`).
  - `tok-ana` recebe `18 dias`, `tok-carlos` recebe `7 dias` e, após `PATCH /admin/tenants/estrela/employees/E002` com `{"vacation_days": 5}`, `tok-carlos` recebe `5 dias`.
