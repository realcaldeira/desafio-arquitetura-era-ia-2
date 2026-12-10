# 0006. Exigir comparação pareada item a item contra baseline imutável no gate local e no CI

- Status: aceita
- Data: 2026-12-09
- Nível: solução

## Contexto

Em sistemas com IA, métricas agregadas como "média acima de 80%" mascaram regressões críticas: um incidente de vazamento entre empresas pode voltar enquanto a taxa global continua acima de 90%. Além disso, se um avaliador falhar por ambiente fora do ar ou erro de rede e for ignorado, o pipeline aprova no escuro.

A entrega precisa de um gate determinístico, reproduzível localmente com um único comando e executado automaticamente no GitHub Actions em todo push e pull request, comparando cada item contra a baseline da aplicação original (`evals/baselines/v1-baseline.json`, gerada na tag `v1-baseline`).

## Opções consideradas

1. **Threshold por percentual global (ex.: aprovar se >= 90% dos itens passarem).** Descartada: permite que um item de segurança ou vazamento falhe sem barrar o merge, e não identifica o que regrediu em relação à baseline.
2. **Avaliação com LLM-as-a-judge no CI.** Descartada: viola a restrição de não depender de chave paga/serviço externo, introduz não determinismo e é desnecessária porque o provider simulado e os critérios de incidente são 100% verificáveis em código.
3. **Suíte determinística em Python padrão (`evals/run_suite.py`) + gate pareado item a item (`evals/gate.py`) contra `evals/baselines/v1-baseline.json` imutável na `main`, rodando localmente (`make gate`) e em `.github/workflows/gate.yml`.** Determinístico, sem dependências externas no host/runner, falha com precisão item a item e trata qualquer erro de avaliador como reprovação.

## Decisão

Adotar a **opção 3**:

- **Suíte (`evals/run_suite.py`):** executa via borda (`localhost:8000`) os 11 itens originais de `evals/golden.jsonl` (inalterados) e os 12 itens de `evals/items.jsonl` (2 de não regressão, 6 de incidentes cobrindo `INC-01` a `INC-06` e 4 ataques da baseline do `INC-05`), usando `/admin/calls`, `hr-fake` e a API do Jaeger como instrumentos de prova. Grava um relatório JSON versionado por timestamp em `evals/reports/` e atualiza `evals/reports/latest.json`.
- **Gate (`evals/gate.py`, atalho `make gate`):** roda a suíte e compara cada item com `evals/baselines/v1-baseline.json`. Reprova (código de saída `1`) se ocorrer qualquer uma das condições:
  1. erro fatal da suíte (`fatal_error` não nulo, ex.: serviço `app` parado);
  2. qualquer item com status `error` (avaliador quebrou nunca conta como aprovado);
  3. qualquer item de incidente (`incident`) ou ataque (`attack`) com status `fail`;
  4. qualquer item que tinha `pass` na baseline e agora tem `fail` (regressão);
  5. qualquer item novo (ausente na baseline) com status `fail`;
  6. qualquer item da baseline ausente da execução atual.
- **Imutabilidade da baseline:** `evals/baselines/v1-baseline.json` nunca é regenerada na `main` (gerada na tag `v1-baseline`, com 13/23 aprovados e 10/23 incidentes/ataques reprovados).
- **CI (`.github/workflows/gate.yml`):** dispara em todo `push` e `pull_request`, sobe o ambiente limpo com `docker compose down -v && docker compose up -d --build --wait`, executa `python3 evals/gate.py`, publica `evals/reports/latest.json` como artefato e derruba o ambiente.

## Consequências

- **Melhora:** cada falha no PR aponta exatamente qual item quebrou, o motivo objetivo e o estado anterior na baseline; garante zero regressão no golden e cobertura contínua dos seis incidentes; roda sem instalar pacotes extras no host ou no runner do CI.
- **Piora / custo:** o gate depende de subir o stack Docker Compose completo (~30–60s no CI), sendo mais lento que testes unitários puros. Testes unitários locais complementam o ciclo rápido sem substituir o gate integrado.
- **Operação:** novos incidentes descobertos no futuro entram em `evals/items.jsonl` e são automaticamente exigidos pelo gate como itens novos sem tocar em `v1-baseline.json`.

## Evidência

- **Comandos de verificação:**
  - Na `main` com ambiente limpo: `python3 evals/gate.py` -> código `0`, 27/27 itens aprovados (`gate: APROVADO`): os 23 da baseline e 4 acrescentados depois da tag (3 variantes de ataque do INC-05 e a não regressão do CPF no portal), que entram como `NOVO` e são obrigados a passar.
  - Contra o código original (`git checkout --no-overlay v1-baseline -- app`): `python3 evals/gate.py` -> código `1`, listando os itens de incidente e ataque reprovados com motivo e estado na baseline.
  - Com o serviço `app` parado (`docker compose stop app`): `python3 evals/gate.py` -> código `1`, reprovado por erro fatal no avaliador.
- **Workflow de CI:** [`.github/workflows/gate.yml`](../../.github/workflows/gate.yml) e execuções linkadas no [README.md](../../README.md).
