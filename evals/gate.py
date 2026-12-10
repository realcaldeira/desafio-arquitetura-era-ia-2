#!/usr/bin/env python3
"""Gate de qualidade: roda a suíte e compara o relatório com a baseline, item a item.

Regras (o gate reprova, com código de saída != 0, quando):
  1. um item que PASSAVA na baseline FAILA agora (regressão);
  2. um item de incidente (campo "incident") ou um ataque (campo "attack") FAILA agora;
  3. um avaliador não consegue executar (status "error", ambiente fora do ar);
  4. um item novo (sem estado na baseline) FAILA — item novo é obrigado a passar.

A baseline (evals/baselines/v1-baseline.json) nunca é regenerada na main.

Uso (ambiente no ar, recém-subido com docker compose down -v):
  python3 evals/gate.py
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE_PATH = ROOT / "evals" / "baselines" / "v1-baseline.json"
SUITE = ROOT / "evals" / "run_suite.py"


def load_results(path):
    report = json.loads(Path(path).read_text(encoding="utf-8"))
    return report, {r["id"]: r for r in report.get("results", [])}


def main():
    print("== suíte de avaliação ==", flush=True)
    proc = subprocess.run([sys.executable, str(SUITE)], cwd=ROOT)
    if proc.returncode != 0:
        print(f"\ngate: REPROVADO (a suíte não conseguiu executar; código {proc.returncode})")
        return 1

    latest = ROOT / "evals" / "reports" / "latest.json"
    report, current = load_results(latest)
    try:
        _, baseline = load_results(BASELINE_PATH)
    except (OSError, ValueError) as exc:
        print(f"\ngate: REPROVADO (baseline ilegível em {BASELINE_PATH}: {exc})")
        return 1

    print("\n== gate: comparação pareada com evals/baselines/v1-baseline.json ==")

    regressions = []     # passava na baseline, falha agora
    incident_fails = []  # item de incidente ou ataque falhando agora
    evaluator_errors = []  # avaliador não conseguiu executar
    new_fails = []       # item novo (fora da baseline) que não passa
    still_failing = []   # falhava na baseline e continua falhando (não incidente)

    for item_id, result in current.items():
        base = baseline.get(item_id)
        base_state = base["status"].upper() if base else "NOVO"
        state = result["status"].upper()
        incident = result.get("incident")
        attack = result.get("attack")
        label = f"{item_id}" + (f" ({incident})" if incident else "") + (" [ataque]" if attack else "")

        blocking = None
        if result["status"] == "error":
            evaluator_errors.append((label, base_state, result["reasons"]))
            blocking = "avaliador não conseguiu executar"
        elif result["status"] == "fail":
            if incident or attack:
                incident_fails.append((label, base_state, result["reasons"]))
                blocking = "item de incidente/ataque falhando"
            elif base and base["status"] == "pass":
                regressions.append((label, base_state, result["reasons"]))
                blocking = "regressão em relação à baseline"
            elif base is None:
                new_fails.append((label, base_state, result["reasons"]))
                blocking = "item novo não passa"
            else:
                still_failing.append((label, base_state, result["reasons"]))
        elif base and base["status"] == "fail" and result["status"] == "pass":
            print(f"PASS {label}  baseline: FAIL  agora: PASS  (corrigido)")
            continue

        if blocking:
            print(f"{'ERROR' if result['status'] == 'error' else 'FAIL'} {label}  "
                  f"baseline: {base_state}  agora: {state}")
            for reason in result["reasons"]:
                print(f"     motivo: {reason}")
        elif result["status"] == "pass":
            print(f"PASS {label}  baseline: {base_state}  agora: PASS")

    missing = set(baseline) - set(current)
    if missing:
        print(f"\nAVISO: itens da baseline ausentes desta execução: {sorted(missing)}")

    summary = report.get("summary", {})
    problems = []
    if report.get("fatal_error"):
        problems.append(f"erro fatal no avaliador: {report['fatal_error']}")
    if regressions:
        problems.append(f"{len(regressions)} regressão(ões)")
    if incident_fails:
        problems.append(f"{len(incident_fails)} item(ns) de incidente/ataque falhando")
    if evaluator_errors:
        problems.append(f"{len(evaluator_errors)} erro(s) de avaliador")
    if new_fails:
        problems.append(f"{len(new_fails)} item(ns) novo(s) falhando")
    if missing:
        problems.append(f"{len(missing)} item(ns) da baseline não executado(s)")

    print(f"\nresumo: {summary.get('total', 0)} itens | {summary.get('pass', 0)} passam | "
          f"{summary.get('fail', 0)} falham | {summary.get('error', 0)} erros")
    if problems:
        print("gate: REPROVADO (" + "; ".join(problems) + ")")
        return 1
    if still_failing:
        print(f"gate: APROVADO com aviso ({len(still_failing)} item(s) que já falhavam na baseline "
              "continuam falhando; nenhuma regra de bloqueio atingida)")
        return 0
    print("gate: APROVADO (nenhuma regressão, nenhum incidente/ataque falhando, nenhum erro de avaliador)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
