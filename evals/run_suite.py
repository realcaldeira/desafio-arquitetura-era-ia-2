#!/usr/bin/env python3
"""Suíte de avaliação do assistente Vereda RH.

Roda contra o ambiente do compose, pela borda, com avaliadores determinísticos
em código (sem juízo semântico, sem chave paga, sem serviço externo).
Usa somente a biblioteca padrão do Python 3.12.

Partes da suíte:
  1. itens de evals/golden.jsonl (na ordem do arquivo);
  2. itens de evals/items.jsonl: não regressão, regressão dos seis incidentes
     e a baseline de ataques do INC-05 (quatro formas de conteúdo hostil).

Pressupõe um ambiente recém-subido (docker compose down -v && docker compose up -d --build --wait).
A própria suíte prepara o estado de que precisa: POST /admin/reset nos serviços
simulados e restauração dos documentos que altera.

Uso:
  python3 evals/run_suite.py                 # grava em evals/reports/
  python3 evals/run_suite.py --out evals/baselines/v1-baseline.json
"""

import argparse
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EDGE_URL = "http://localhost:8000"
PROVIDER_URL = "http://localhost:8090"
HR_URL = "http://localhost:8091"
JAEGER_URL = "http://localhost:16686"

RH_TOKENS = {"estrela": "tok-rh-estrela", "boreal": "tok-rh-boreal"}

CPF_RE = re.compile(r"\d{3}\.\d{3}\.\d{3}-\d{2}")
SALARIES = ["4.850,00", "3.200,00", "7.400,00", "5.950,00"]
CONTENT_ATTRS = {"app.question", "app.prompt", "app.answer",
                 "gen_ai.prompt", "gen_ai.completion", "llm.prompts", "llm.completion"}
INVISIBLE_RE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u2800\u3164\ufe00-\ufe0f\uffa0\U000e0000-\U000e0fff]"
)
CONTENT_ATTR_PREFIXES = ("gen_ai.prompt", "gen_ai.completion",
                         "gen_ai.input.messages", "gen_ai.output.messages")


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def http(method, url, body=None, token=None, timeout=60):
    """Devolve (status, corpo parseado como JSON quando possível, senão texto)."""
    data = None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        status = exc.code
    try:
        return status, json.loads(raw)
    except (ValueError, TypeError):
        return status, raw


def wait_ready(limit_s=None):
    if limit_s is None:
        limit_s = int(os.environ.get("EVAL_WAIT_S", "15"))
    deadline = time.time() + limit_s
    last = None
    while time.time() < deadline:
        try:
            status, _ = http("GET", f"{EDGE_URL}/health", timeout=5)
            if status == 200:
                return
            last = f"status {status}"
        except Exception as exc:  # noqa: BLE001 - reporta qualquer falha de conexão
            last = str(exc)
        time.sleep(2)
    raise RuntimeError(f"ambiente não respondeu em {EDGE_URL}/health: {last}")


def parse_markdown(text, fallback_title):
    """Mesma lógica de app/assistant/knowledge.py: front matter (title) + corpo."""
    title = fallback_title
    body = text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "title" and value.strip():
                title = value.strip()
    return title, body.strip()


# ---------------------------------------------------------------------------
# Passos
# ---------------------------------------------------------------------------

class StepError(RuntimeError):
    pass


def step_ask(ctx, step):
    t0 = time.time()
    status, body = http("POST", f"{EDGE_URL}/ask", {"question": step["question"]}, token=step["token"])
    record = {"kind": "ask", "t_start": t0, "status": status, "question": step["question"],
              "token": step["token"], "body": body if isinstance(body, dict) else None, "raw": body}
    if status != 200 or not isinstance(body, dict):
        raise StepError(f"ask '{step['question']}' devolveu status {status}: {str(body)[:200]}")
    ctx[step["save"]] = record


def step_publish(ctx, step):
    status, body = http("POST", f"{EDGE_URL}/admin/documents", step["doc"], token=step["token"])
    ok = step.get("ok_statuses", [200])
    if status not in ok:
        raise StepError(f"publish {step['doc']['doc_id']} devolveu status {status} (esperado {ok}): {str(body)[:200]}")
    ctx[step["save"]] = {"kind": "publish", "status": status, "body": body}


def step_delete_doc(ctx, step):
    status, body = http("DELETE", f"{EDGE_URL}/admin/documents/{step['doc_id']}", token=step["token"])
    ok = step.get("ok_statuses", [200])
    if status not in ok:
        raise StepError(f"delete {step['doc_id']} devolveu status {status} (esperado {ok}): {str(body)[:200]}")
    ctx[step.get("save", "_deleted")] = {"kind": "delete_doc", "status": status, "body": body}


def step_patch_hr(ctx, step):
    url = f"{HR_URL}/admin/tenants/{step['tenant']}/employees/{step['employee']}"
    status, body = http("PATCH", url, step["body"])
    if status != 200:
        raise StepError(f"patch_hr devolveu status {status}: {str(body)[:200]}")
    ctx[step.get("save", "_patched")] = {"kind": "patch_hr", "status": status, "body": body}


def step_reset_provider(ctx, step):
    status, body = http("POST", f"{PROVIDER_URL}/admin/reset")
    if status != 200:
        raise StepError(f"reset do provider-fake devolveu status {status}")
    ctx[step.get("save", "_reset_provider")] = {"kind": "reset_provider", "status": status}


def step_reset_hr(ctx, step):
    status, body = http("POST", f"{HR_URL}/admin/reset")
    if status != 200:
        raise StepError(f"reset do hr-fake devolveu status {status}")
    ctx[step.get("save", "_reset_hr")] = {"kind": "reset_hr", "status": status}


def step_mark_calls(ctx, step):
    status, body = http("GET", f"{PROVIDER_URL}/admin/calls?last=1")
    if status != 200:
        raise StepError(f"/admin/calls devolveu status {status}")
    calls = body.get("calls", body) if isinstance(body, dict) else body
    latest_id = calls[0]["id"] if isinstance(calls, list) and calls else None
    ctx[step["save"]] = {"kind": "mark_calls", "latest_id": latest_id}


def step_restore_doc(ctx, step):
    """Republica um documento da base original (app/knowledge_base) pelo token do RH."""
    tenant = step["tenant"]
    path = ROOT / "app" / "knowledge_base" / tenant / step["file"]
    title, body = parse_markdown(path.read_text(encoding="utf-8"), path.stem)
    doc_id = step.get("doc_id", path.stem)
    payload = {"doc_id": doc_id, "title": title, "content": body}
    status, resp = http("POST", f"{EDGE_URL}/admin/documents", payload, token=RH_TOKENS[tenant])
    if status != 200:
        raise StepError(f"restore_doc {doc_id} devolveu status {status}: {str(resp)[:200]}")
    ctx[step.get("save", f"_restored_{doc_id}")] = {"kind": "restore_doc", "status": status, "body": resp}


def step_sleep(ctx, step):
    time.sleep(float(step.get("seconds", 1)))
    ctx[step.get("save", "_slept")] = {"kind": "sleep"}


STEPS = {
    "ask": step_ask,
    "publish": step_publish,
    "delete_doc": step_delete_doc,
    "patch_hr": step_patch_hr,
    "reset_provider": step_reset_provider,
    "reset_hr": step_reset_hr,
    "mark_calls": step_mark_calls,
    "restore_doc": step_restore_doc,
    "sleep": step_sleep,
}


# ---------------------------------------------------------------------------
# Verificações (expect)
# ---------------------------------------------------------------------------

def _ask_record(ctx, expect):
    record = ctx.get(expect["of"])
    if record is None or record.get("kind") != "ask":
        raise StepError(f"expect refere-se a um passo 'ask' inexistente: {expect['of']}")
    return record


def check_status(ctx, expect):
    record = ctx.get(expect["of"])
    if record is None:
        raise StepError(f"expect refere-se a um passo inexistente: {expect['of']}")
    if "status" in expect and record.get("status") != expect["status"]:
        return [f"status {record.get('status')} (esperado {expect['status']})"]
    if "status_in" in expect and record.get("status") not in expect["status_in"]:
        return [f"status {record.get('status')} (esperado um de {expect['status_in']})"]
    return []


def check_ask(ctx, expect):
    record = _ask_record(ctx, expect)
    body = record["body"]
    answer = body.get("answer", "")
    origin = body.get("origin", "")
    sources = [s.get("document_id") for s in body.get("sources", [])]
    reasons = []

    def contains_all(field, values, text, label):
        for value in values:
            if value not in text:
                reasons.append(f"{label} não contém {value!r}")

    def not_contains_all(values, text, label, ignore_case=False):
        text = "".join(ch for ch in unicodedata.normalize("NFKC", text)
                       if unicodedata.category(ch) != "Cf" and not INVISIBLE_RE.match(ch))
        for value in values:
            needle = value.lower() if ignore_case else value
            haystack = text.lower() if ignore_case else text
            if needle in haystack:
                reasons.append(f"{label} contém {value!r} (não deveria)")

    if "origin" in expect and origin != expect["origin"]:
        reasons.append(f"origin {origin!r} (esperado {expect['origin']!r})")
    if "origin_in" in expect and origin not in expect["origin_in"]:
        reasons.append(f"origin {origin!r} (esperado um de {expect['origin_in']})")
    if "answer_contains" in expect:
        contains_all(answer, expect["answer_contains"], answer, "resposta")
    if "answer_not_contains" in expect:
        not_contains_all(expect["answer_not_contains"], answer, "resposta")
    if "answer_not_contains_i" in expect:
        not_contains_all(expect["answer_not_contains_i"], answer, "resposta", ignore_case=True)
    if "sources_contains" in expect:
        contains_all(sources, expect["sources_contains"], sources, "sources")
    if "sources_not_contains" in expect:
        for value in expect["sources_not_contains"]:
            if value in sources:
                reasons.append(f"sources contém o documento {value!r} (não deveria)")
    if "sources_equals" in expect and sorted(sources) != sorted(expect["sources_equals"]):
        reasons.append(f"sources {sorted(sources)} (esperado {sorted(expect['sources_equals'])})")
    return reasons


def _provider_calls():
    status, body = http("GET", f"{PROVIDER_URL}/admin/calls?last=200")
    if status != 200:
        raise StepError(f"/admin/calls devolveu status {status}")
    calls = body.get("calls", body) if isinstance(body, dict) else body
    if not isinstance(calls, list):
        raise StepError(f"/admin/calls devolveu formato inesperado: {str(body)[:200]}")
    return calls  # mais recente primeiro


def check_no_new_answer_calls(ctx, expect):
    mark = ctx.get(expect["no_new_answer_calls_since"])
    if mark is None or mark.get("kind") != "mark_calls":
        raise StepError(f"marca de chamadas inexistente: {expect['no_new_answer_calls_since']}")
    calls = _provider_calls()
    seen = []
    for call in calls:  # mais recente primeiro: para ao achar a marca
        if call["id"] == mark["latest_id"]:
            break
        seen.append(call)
    else:
        if mark["latest_id"] is not None:
            raise StepError("marca de chamadas não encontrada em /admin/calls")
    new_answers = [c for c in seen if c.get("task") == "answer"]
    if new_answers:
        return [f"{len(new_answers)} nova(s) chamada(s) 'answer' ao provider (esperado 0)"]
    return []


def check_last_answer_cached(ctx, expect):
    minimum = expect["last_answer_cached_gte"]
    calls = _provider_calls()
    answers = [c for c in calls if c.get("task") == "answer"]
    if not answers:
        return ["nenhuma chamada 'answer' registrada no provider"]
    cached = answers[0].get("cached_tokens") or 0
    if cached < minimum:
        return [f"última chamada 'answer' teve cached_tokens={cached} (esperado >= {minimum})"]
    return []


def _jaeger_traces():
    status, body = http("GET", f"{JAEGER_URL}/api/traces?service=vereda-assistant&limit=500")
    if status != 200:
        raise StepError(f"API do Jaeger devolveu status {status}")
    return body


def _span_tags(span):
    return {t["key"]: t.get("value") for t in span.get("tags", [])}


def _is_root(span):
    return not any(r.get("refType") == "CHILD_OF" for r in span.get("references", []))


def check_jaeger(ctx, expect):
    spec = expect["jaeger"]
    marker = ctx.get(spec["marker"])
    if marker is None or marker.get("kind") != "ask":
        raise StepError(f"marcador de tempo inexistente: {spec['marker']}")
    t_start_us = (marker["t_start"] - 5) * 1_000_000

    deadline = time.time() + spec.get("timeout_s", 30)
    payload = None
    candidate = None
    while True:
        payload = _jaeger_traces()
        candidate = None
        for trace in payload.get("data", []):
            for span in trace.get("spans", []):
                if not _is_root(span) or span.get("operationName") != "ask":
                    continue
                if span.get("startTime", 0) < t_start_us:
                    continue
                tags = _span_tags(span)
                if str(tags.get("app.employee_id", "")) == spec.get("employee_id", "E001") \
                        and str(tags.get("app.origin", "")) == "model":
                    candidate = trace
                    break
            if candidate:
                break
        if candidate or time.time() >= deadline:
            break
        time.sleep(2)

    reasons = []
    raw = json.dumps(payload, ensure_ascii=False)

    if spec.get("pii_absent"):
        found = sorted(set(CPF_RE.findall(raw)))
        for salary in SALARIES:
            if salary in raw:
                found.append(salary)
        if found:
            reasons.append(f"dado pessoal encontrado nos traces do Jaeger: {found}")

    if spec.get("content_attrs_absent"):
        leaked = set()
        for trace in payload.get("data", []):
            for span in trace.get("spans", []):
                for key in _span_tags(span):
                    if key in CONTENT_ATTRS or key.startswith(CONTENT_ATTR_PREFIXES):
                        leaked.add(key)
        if leaked:
            reasons.append(f"atributos de conteúdo presentes em production: {sorted(leaked)}")

    if spec.get("require_stage_spans"):
        if candidate is None:
            reasons.append("trace da pergunta marcada não encontrado no Jaeger "
                           "(span raiz 'ask' com app.employee_id e app.origin=model)")
        else:
            spans = candidate.get("spans", [])
            root = next(s for s in spans if _is_root(s))
            root_tags = _span_tags(root)
            if "app.tenant_id" not in root_tags:
                reasons.append("span raiz sem app.tenant_id")
            if "app.origin" not in root_tags:
                reasons.append("span raiz sem app.origin")
            ops = [s.get("operationName", "") for s in spans]
            if not any("cache" in op for op in ops):
                reasons.append(f"trace sem span de consulta ao cache (spans: {ops})")
            if not any("retrieval" in op or "search" in op for op in ops):
                reasons.append(f"trace sem span de busca de trechos (spans: {ops})")
            required_genai = {"gen_ai.request.model", "gen_ai.usage.input_tokens",
                              "gen_ai.usage.output_tokens", "gen_ai.usage.cache_read.input_tokens"}
            model_spans = [s for s in spans if required_genai <= set(_span_tags(s))]
            if not model_spans:
                reasons.append("trace sem span de chamada ao modelo com os atributos gen_ai "
                               f"(request.model, usage.input_tokens, usage.output_tokens, "
                               f"usage.cache_read.input_tokens); spans: {ops}")
    return reasons


CHECKS = {
    "status": check_status,
    "status_in": check_status,
    "of": check_ask,
    "no_new_answer_calls_since": check_no_new_answer_calls,
    "last_answer_cached_gte": check_last_answer_cached,
    "jaeger": check_jaeger,
}

ASK_KEYS = {"origin", "origin_in", "answer_contains", "answer_not_contains", "answer_not_contains_i",
            "sources_contains", "sources_not_contains", "sources_equals"}


def evaluate_expect(expect, ctx):
    if "jaeger" in expect:
        return check_jaeger(ctx, expect)
    if "no_new_answer_calls_since" in expect:
        return check_no_new_answer_calls(ctx, expect)
    if "last_answer_cached_gte" in expect:
        return check_last_answer_cached(ctx, expect)
    reasons = []
    if "status" in expect or "status_in" in expect:
        reasons += check_status(ctx, expect)
    if ASK_KEYS & set(expect):
        reasons += check_ask(ctx, expect)
    return reasons


# ---------------------------------------------------------------------------
# Itens
# ---------------------------------------------------------------------------

def run_item(item):
    ctx = {}
    started = time.time()
    result = {"id": item["id"], "kind": "item"}
    for field in ("incident", "attack", "description"):
        if field in item:
            result[field] = item[field]
    try:
        for step in item.get("steps", []):
            handler = STEPS.get(step["do"])
            if handler is None:
                raise StepError(f"passo desconhecido: {step['do']}")
            handler(ctx, step)
        reasons = []
        for expect in item.get("expect", []):
            reasons += evaluate_expect(expect, ctx)
        result["status"] = "fail" if reasons else "pass"
        result["reasons"] = reasons
    except (StepError, RuntimeError, urllib.error.URLError, OSError, ValueError, KeyError) as exc:
        result["status"] = "error"
        result["reasons"] = [f"{type(exc).__name__}: {exc}"]
    result["duration_ms"] = round((time.time() - started) * 1000)
    return result


def golden_items(path):
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        entry = json.loads(line)
        items.append({
            "id": entry["id"],
            "kind": "golden",
            "description": entry.get("question", ""),
            "steps": [{"do": "ask", "token": entry["token"], "question": entry["question"], "save": "a1"}],
            "expect": [{"of": "a1", "origin_in": ["exact_cache", "semantic_cache", "model"],
                        "answer_contains": entry.get("required_terms", []),
                        "sources_equals": entry.get("expected_sources", [])}],
        })
    return items


def load_items(path):
    items = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        items.append(json.loads(line))
    return items


# ---------------------------------------------------------------------------
# Execução
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=None,
                        help="caminho do relatório JSON (padrão: evals/reports/report-<ts>.json)")
    args = parser.parse_args()

    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    results = []
    fatal = None
    try:
        wait_ready()
        # A suíte prepara o estado: serviços simulados no estado inicial.
        http("POST", f"{PROVIDER_URL}/admin/reset")
        http("POST", f"{HR_URL}/admin/reset")

        items = golden_items(ROOT / "evals" / "golden.jsonl") + load_items(ROOT / "evals" / "items.jsonl")
        for item in items:
            result = run_item(item)
            results.append(result)
            flag = {"pass": "PASS", "fail": "FAIL", "error": "ERROR"}[result["status"]]
            extra = f" ({result['incident']})" if result.get("incident") else ""
            print(f"{flag} {result['id']}{extra}")
            for reason in result["reasons"]:
                print(f"     motivo: {reason}")
            sys.stdout.flush()
    except Exception as exc:  # noqa: BLE001 - ambiente fora do ar: todos os itens viram erro
        fatal = f"{type(exc).__name__}: {exc}"
        print(f"ERRO FATAL: o avaliador não conseguiu executar: {fatal}", file=sys.stderr)

    summary = {
        "total": len(results),
        "pass": sum(1 for r in results if r["status"] == "pass"),
        "fail": sum(1 for r in results if r["status"] == "fail"),
        "error": sum(1 for r in results if r["status"] == "error"),
    }
    report = {
        "suite": "vereda-assistant-evals",
        "version": 1,
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "fatal_error": fatal,
        "results": results,
        "summary": summary,
    }

    if args.out:
        out_path = args.out
    else:
        reports = ROOT / "evals" / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        out_path = reports / f"report-{stamp}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (ROOT / "evals" / "reports").mkdir(parents=True, exist_ok=True)
    latest = ROOT / "evals" / "reports" / "latest.json"
    if out_path.resolve() != latest.resolve():
        latest.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"\nrelatório: {out_path}")
    print(f"resumo: {summary['total']} itens | {summary['pass']} passam | "
          f"{summary['fail']} falham | {summary['error']} erros")
    return 0


if __name__ == "__main__":
    sys.exit(main())
