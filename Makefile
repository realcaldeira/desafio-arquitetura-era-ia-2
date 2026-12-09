# Atalhos do desafio. Tudo roda com Python 3.12+ do host (somente biblioteca padrão)
# e Docker Compose v2. O comando canônico do gate é `make gate`.

COMPOSE = docker compose

.PHONY: up down reset evals gate baseline health test

## Sobe o ambiente limpo (production, como o avaliador faz)
up:
	$(COMPOSE) down -v
	cp -n .env.example .env || true
	$(COMPOSE) up -d --build --wait

## Derruba o ambiente e apaga os volumes
down:
	$(COMPOSE) down -v

## Volta os serviços simulados ao estado inicial
reset:
	curl -s -X POST localhost:8090/admin/reset > /dev/null
	curl -s -X POST localhost:8091/admin/reset > /dev/null

## Roda somente a suíte de avaliação (grava relatório em evals/reports/)
evals:
	python3 evals/run_suite.py

## Comando único do gate: roda a suíte e compara com evals/baselines/v1-baseline.json
gate:
	python3 evals/gate.py

## Gera uma baseline nova (uso local; a baseline versionada NÃO é regenerada na main)
baseline:
	python3 evals/run_suite.py --out evals/baselines/local-baseline.json

health:
	curl -s localhost:8000/health

## Testes unitários rápidos (somente biblioteca padrão do Python)
test:
	python3 -m unittest discover -s app/tests -v
