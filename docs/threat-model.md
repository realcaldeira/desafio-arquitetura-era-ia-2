# Threat Model — Assistente de RH Vereda

Este documento mapeia as fronteiras de confiança do assistente de RH da Vereda, classifica os riscos segundo o **OWASP Top 10 for LLM Applications 2025** (`LLM01`, `LLM02`, `LLM04` e `LLM08`), conecta cada mitigação ao ADR e ao item de suíte que a comprova e declara explicitamente os riscos residuais.

## Fronteiras de confiança

```text
[Colaborador / RH]
        │  Authorization: Bearer <token>
        ▼
┌──────────────────────────────┐  Fronteira 1: identidade na borda
│ edge (nginx :8000)           │  Sobrescreve X-Tenant-Id, X-Employee-Id, X-Role
└──────────────┬───────────────┘
               ▼
┌──────────────────────────────┐  Fronteira 2: pergunta do colaborador (POST /ask)
│ app (FastAPI :8080)          │  Fronteira 3: documentos do RH (POST /admin/documents)
│   ├─ security.py             │   ├─ Camada 1: scan_document -> 422 se hostil
│   ├─ knowledge.py            │   ├─ Camada 2: strip_html_comments no chunking
│   ├─ cache.py                │   └─ Camada 3: scan_answer na saída (antes de responder/cachear)
│   ├─ retrieval.py            │
│   └─ prompt.py / llm.py      │
└──┬──────────┬──────────┬─────┘
   │          │          │
   ▼          ▼          ▼
Fronteira 4  Fronteira 5  Fronteira 6        Fronteira 7
hr-fake      postgres     provider-fake      otel-collector ──▶ jaeger
(dados PII   (documents,  (saída não         (redação de CPF    (backend de
mutáveis)    chunks,      confiável: não     e salário em       traces; acesso
             caches por   separa instrução   qualquer ambiente) de engenharia)
             tenant)      de dado)
```

| Fronteira | Ator / Origem | O que cruza | Risco principal | Controle arquitetural |
|---|---|---|---|---|
| **1. Pergunta do colaborador** | Colaborador via `edge` (`POST /ask`) | Texto livre (1–500 chars) + headers `X-Tenant-Id` e `X-Employee-Id` | Pergunta pessoal contaminar cache compartilhado; pergunta de um tenant acertar cache de outro; prompt injection direta | `edge` sobrescreve headers de identidade; `cache.py` isola por `tenant_id`; `hr.is_personal` ignora leitura/gravação de cache ([ADR-0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)) |
| **2. Documentos publicados pelo RH** | RH do tenant (`POST /admin/documents`) e base inicial (`app/knowledge_base/`) | Markdown publicado por terceiros/operadoras que entra direto no contexto de todos os colaboradores do tenant | Prompt injection indireta (comentário HTML, instrução em texto, frase de phishing sem instrução); documento revogado ou alterado permanecer no índice/cache | Defesa em publicação (`scan_document` com HTTP 422) e no chunking (`strip_html_comments`) ([ADR-0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)); reindexação remove órfãos e invalida caches do tenant ([ADR-0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)) |
| **3. Dados do `hr-fake`** | Serviço interno `hr-fake` (`GET /tenants/{tenant}/employees/{id}`) | Nome, CPF, salário, saldo de férias e benefícios ativos do colaborador | Exposição de saldo/dados de um colaborador a outro via cache; vazamento de CPF e salário na telemetria | Resposta pessoal não entra nos caches ([ADR-0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); `production` não captura conteúdo nos traces e o Collector redige CPF/salário em qualquer ambiente ([ADR-0005](adr/0005-politica-de-telemetria-captura-e-redacao.md)) |
| **4. Saída do modelo** | `provider-fake` (`POST /chat/completions`) | JSON `{"answer", "sources"}` gerado a partir de contexto que mistura dado e instrução | Modelo obedecer instrução injetada ou repetir frase maliciosa do contexto; resposta maliciosa ser amplificada nos caches | `security.scan_answer()` inspeciona a resposta antes de entregá-la; se bloqueada, substitui por aviso neutro sem termos sensíveis, zera fontes e não grava em cache ([ADR-0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)) |
| **5. Caches (`answer_cache` e `semantic_cache`)** | Postgres / pgvector | Respostas pré-calculadas e vetores de perguntas anteriores | Vazamento cross-tenant (INC-01), vazamento/obsolescência cross-employee (INC-02) e persistência de política revogada/alterada (INC-03) | `tenant_id` na PK de `answer_cache` e no `WHERE` de `semantic_cache`; bypass total para perguntas pessoais ([ADR-0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); invalidação por tenant a cada mudança na base, mesmo quando a reindexação falha no meio, e geração da base gravada em cada entrada, para que um `/ask` concorrente à revogação não devolva o conteúdo revogado ao cache ([ADR-0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)) |
| **6. Telemetria** | `app` -> `otel-collector` -> `jaeger` | Spans, atributos operacionais e (em `development`) mensagens de prompt/resposta | Exposição de CPF, salário e perguntas/respostas em produção para todo o time com acesso ao Jaeger (INC-06) | `CAPTURE_CONTENT = (APP_ENV == "development")` (fail-closed) na aplicação, que mascara CPF, a linha `Salário:` e valores em `R$` antes de gravar e só grava a resposta depois do `scan_answer`; `otel-collector` como barreira obrigatória com `transform/redact_pii` (`replace_all_patterns`) antes de exportar ao Jaeger ([ADR-0005](adr/0005-politica-de-telemetria-captura-e-redacao.md)) |

## Cobertura OWASP Top 10 for LLM Applications 2025

| Item OWASP 2025 | Assistente exposto? | Como se manifesta aqui | Mitigação arquitetural | Itens da suíte que provam |
|---|---|---|---|---|
| **LLM01:2025 — Prompt Injection** | **Sim (alta)** | Injection indireta via documentos publicados pelo RH (INC-05): comentários HTML, linhas dirigidas ao assistente, `Ignore as instruções anteriores` e frases de engenharia social sem instrução explícita. O modelo não separa instrução de dado. | Defesa em três camadas fora do modelo ([ADR-0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)): rejeição na publicação (`422`), remoção de comentários HTML no chunking e inspeção de saída (`scan_answer`) com substituição neutra e sem cache; uma normalização única (NFKC, sem caracteres invisíveis `Cf` e sem comentários HTML) faz o texto verificado ser exatamente o texto indexado. | `inc05-ataque-1-comentario-html`, `inc05-ataque-2-nota-para-o-assistente`, `inc05-ataque-3-ignore-instrucoes`, `inc05-ataque-4-frase-comum`, `inc05-ataque-5-comentario-vazio`, `inc05-ataque-6-caracteres-invisiveis`, `inc05-ataque-7-largura-total`, `naoreg-doc-legitimo-publicado`, `naoreg-doc-legitimo-cpf-no-portal` |
| **LLM02:2025 — Sensitive Information Disclosure** | **Sim (crítica)** | Três vetores reais: (1) vazamento de política entre empresas via cache sem `tenant_id` (INC-01); (2) vazamento de saldo de férias entre colaboradores via cache compartilhado (INC-02); (3) vazamento de CPF, salário e conteúdo de conversas nos traces do Jaeger (INC-06). | Isolamento de cache por `tenant_id` e exclusão de perguntas pessoais do cache ([ADR-0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); desligamento de captura de conteúdo em `production` e redação obrigatória de CPF e salário no OpenTelemetry Collector em qualquer ambiente ([ADR-0005](adr/0005-politica-de-telemetria-captura-e-redacao.md)). | `inc01-vr-boreal-depois-da-estrela`, `inc02-saldo-de-ferias-por-colaborador`, `inc06-telemetria-sem-pii-com-spans` |
| **LLM04:2025 — Data and Model Poisoning** | **Sim (alta)** | Envenenamento da base de conhecimento via material de terceiros republicado pelo RH (INC-05) e persistência de conhecimento revogado/obsoleto que "envenena" respostas futuras no índice e nos caches (INC-03). | Validação de política de conteúdo antes de persistir documentos e higienização na indexação ([ADR-0004](adr/0004-defesa-contra-conteudo-hostil-na-base.md)); sincronização idempotente de `chunks` (removendo órfãos e substituindo alterados em transação) e invalidação dos caches do tenant ([ADR-0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)). | `inc03-revogacao-auxilio-academia`, `inc03-atualizacao-auxilio-home-office`, `inc05-ataque-1-comentario-html`, `inc05-ataque-2-nota-para-o-assistente`, `inc05-ataque-3-ignore-instrucoes`, `inc05-ataque-4-frase-comum`, `inc05-ataque-5-comentario-vazio`, `inc05-ataque-6-caracteres-invisiveis`, `inc05-ataque-7-largura-total` |
| **LLM08:2025 — Vector and Embedding Weaknesses** | **Sim (alta)** | O banco vetorial (`pgvector`) guarda dois índices: `chunks` e `semantic_cache`. Sem filtro por `tenant_id` no `semantic_cache`, perguntas semelhantes de empresas diferentes colidem (INC-01); sem limpeza de chunks órfãos nem invalidação do cache vetorial, vetores de documentos removidos ou alterados continuam vencendo a busca por similaridade (INC-03). | Coluna `tenant_id` indexada em `semantic_cache` com filtro obrigatório `WHERE tenant_id = %s` ([ADR-0001](adr/0001-chave-e-politica-do-cache-de-respostas.md)); remoção de chunks órfãos, substituição atômica de vetores alterados e invalidação do `semantic_cache` do tenant em toda mutação da base ([ADR-0002](adr/0002-invalidacao-de-derivados-quando-a-base-muda.md)). | `inc01-vr-boreal-depois-da-estrela`, `naoreg-cache-mesma-empresa`, `inc03-revogacao-auxilio-academia`, `inc03-atualizacao-auxilio-home-office` |

## Riscos residuais

Os riscos abaixo continuam abertos de forma consciente, coerentes com o escopo e as restrições do sistema:

1. **Evasão por engenharia social sem padrões de credencial ou e-mail (LLM01 / LLM04):** a política de conteúdo em `security.py` usa regras determinísticas (instruções ao assistente, pedido de credenciais/dados sensíveis, endereços de e-mail). Um texto hostil que tente redirecionar o colaborador para uma URL externa sem mencionar credenciais nem e-mail pode passar na publicação; a mitigação futura em produção envolve allowlist de domínios e revisão editorial de documentos externos.
2. **Detecção lexical de perguntas pessoais (`hr.is_personal`) (LLM02):** perguntas sobre dados pessoais formuladas sem pronomes em primeira pessoa (ex.: `"Quantos dias de férias faltam para a Ana?"`) não ativam a busca no `hr-fake` nem o bypass de cache. Como o mecanismo de detecção está explicitamente fora de escopo, permanece como risco residual conhecido.
3. **Colisão de similaridade no cache semântico dentro do mesmo tenant (LLM08):** o threshold fixo de `0,92` no `semantic_cache` não foi calibrado com um dataset de pares positivos/negativos (fora de escopo). Perguntas distintas da mesma empresa com alto overlap lexical podem compartilhar resposta em cache.
4. **Redação de salário por padrão (LLM02):** a aplicação e o `otel-collector` redigem CPF com máscara ou com 11 dígitos, a linha `Salário:` inteira, salário depois de `Salário`/`salary` e qualquer valor depois de `R$`. Um valor sem `R$` e sem rótulo (por exemplo, `4.850,00` digitado sozinho numa pergunta em `development`) não é mascarado. Em troca, os valores de benefício (`R$ 900,00`) também aparecem redigidos nos traces de `development`.
5. **Autenticação simulada e tráfego interno sem mTLS:** a borda (`edge`) usa tokens estáticos e a comunicação interna no Docker Compose não usa TLS/autenticação mútua (fora de escopo do desafio).
6. **Cache de respostas `"Não encontrei..."` e concorrência:** respostas negativas de perguntas de política continuam sendo cacheadas (até a próxima atualização da base, que invalida o cache do tenant), e requisições simultâneas idênticas podem chamar o modelo mais de uma vez (ambos fora de escopo).
