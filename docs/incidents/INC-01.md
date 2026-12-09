# INC-01: colaborador da Boreal recebeu o benefício de outra empresa

- Relato: `incidents/INC-01-beneficio-de-outra-empresa.md`
- Status: diagnosticado, corrigido na main
- ADR da correção: [ADR-0001 — Chave e política do cache de respostas](../adr/0001-chave-e-politica-do-cache-de-respostas.md)
- Itens da suíte que cobrem o incidente: `inc01-vr-boreal-depois-da-estrela` (falha na `v1-baseline`); a metade "o cache continua servindo a mesma empresa" é protegida pelo item de não regressão `naoreg-cache-mesma-empresa`

## Comando de reprodução (aplicação recebida, ambiente limpo)

```sh
ask() { curl -s localhost:8000/ask -H "Authorization: Bearer $1" -H "Content-Type: application/json" -d "{\"question\": \"$2\"}"; echo; }
ask tok-ana   "Qual o valor do vale-refeição?"
ask tok-bruno "qual é o valor do vale-refeição?"
```

## O que foi observado

```json
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}
{"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
```

A resposta do Bruno (Boreal) veio com `origin: semantic_cache`: nenhuma busca foi feita, o provider não foi chamado (`/admin/calls` não registra nenhuma chamada nova entre as duas perguntas). O cache semântico devolveu à Boreal a resposta gravada minutos antes para a Ana (Estrela). Como as perguntas diferem só pela forma ("Qual o valor..." vs "qual é o valor..."), o cache exato não casou, mas a similaridade de embeddings passou de 0,92 e o cache semântico — que não filtra por empresa — serviu a resposta da outra empresa.

## Causa no código

`app/assistant/cache.py` — nem a chave do cache exato nem a consulta do cache semântico contêm a empresa:

```python
def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()   # só a pergunta

def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
    ...
    "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
    "ORDER BY embedding <=> %s::vector LIMIT 1"   # sem WHERE tenant_id
```

e `app/assistant/main.py` (`ask`) grava e lê as respostas nesses caches sem anexar o `tenant_id`. O suporte estava certo: o *retrieval* (`retrieval.py`) filtra por empresa; o vazamento acontece num estágio anterior, no cache. A resposta depende da empresa (o contexto é da empresa), então a empresa faz parte da identidade da resposta e tem de entrar na chave — no exato e no filtro — do semântico.

## Correção (resumo; detalhe no ADR-0001)

- `answer_cache` passa a ter `tenant_id` na chave primária; `exact_key(tenant_id, question)`.
- `semantic_cache` passa a ter coluna `tenant_id`; a consulta filtra `WHERE tenant_id = %s`.
- Perguntas sobre a situação do próprio colaborador deixam de ser cacheadas (ver INC-02).
- O cache continua valendo dentro da empresa: a mesma pergunta feita por outro colaborador da mesma empresa vem de `origin: exact_cache` sem chamar o provider (item `naoreg-cache-mesma-empresa`, roteiro do avaliador passo 2).
