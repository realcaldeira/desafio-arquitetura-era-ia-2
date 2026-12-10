import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException

from . import cache, config, db, hr, knowledge, llm, retrieval, security, telemetry
from .prompt import build_messages
from .schemas import AskRequest, AskResponse, DocumentRequest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("assistant.main")


@asynccontextmanager
async def lifespan(_: FastAPI):
    telemetry.setup()
    db.init()
    knowledge.seed()
    yield


app = FastAPI(title="Vereda RH - assistente", lifespan=lifespan)


def require_tenant(tenant_id: str | None) -> str:
    if not tenant_id:
        raise HTTPException(status_code=401, detail="tenant não identificado")
    return tenant_id


def require_hr(role: str | None) -> None:
    if role != "hr":
        raise HTTPException(status_code=403, detail="apenas o RH da empresa pode gerenciar documentos")


def parse_model_output(text: str) -> tuple[str, list[str]]:
    try:
        data = json.loads(text)
        return str(data["answer"]), [str(s) for s in data.get("sources", [])]
    except (ValueError, KeyError, TypeError):
        return text, []


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/ask", response_model=AskResponse)
def ask(body: AskRequest,
        x_tenant_id: str | None = Header(default=None),
        x_employee_id: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    question = body.question
    personal = hr.is_personal(question)

    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        span.set_attribute("app.personal", personal)
        if config.CAPTURE_CONTENT:
            span.set_attribute("app.question", question)

        with telemetry.tracer.start_as_current_span("cache.exact_get") as cache_span:
            cache_span.set_attribute("app.tenant_id", tenant_id)
            if personal:
                cache_span.set_attribute("app.cache.bypass", True)
                cache_span.set_attribute("app.cache.bypass_reason", "personal_question")
                cache_span.set_attribute("app.cache.hit", False)
                cached = None
            else:
                cache_span.set_attribute("app.cache.bypass", False)
                cached = cache.get_exact(tenant_id, question)
                cache_span.set_attribute("app.cache.hit", cached is not None)

        if cached is not None:
            span.set_attribute("app.origin", "exact_cache")
            if config.CAPTURE_CONTENT:
                span.set_attribute("app.answer", cached.get("answer", ""))
            return {**cached, "origin": "exact_cache"}

        with telemetry.tracer.start_as_current_span(f"embeddings {config.EMBEDDING_MODEL}") as embed_span:
            embed_span.set_attribute("gen_ai.operation.name", "embeddings")
            embed_span.set_attribute("gen_ai.request.model", config.EMBEDDING_MODEL)
            embedding = llm.embed([question])[0]

        if not personal:
            with telemetry.tracer.start_as_current_span("cache.semantic_get") as sem_span:
                sem_span.set_attribute("app.tenant_id", tenant_id)
                sem_span.set_attribute("app.cache.bypass", False)
                semantic = cache.get_semantic(tenant_id, embedding)
                sem_span.set_attribute("app.cache.hit", semantic is not None)
                if semantic is not None:
                    response, similarity = semantic
                    sem_span.set_attribute("app.semantic_similarity", similarity)
                    span.set_attribute("app.origin", "semantic_cache")
                    span.set_attribute("app.semantic_similarity", similarity)
                    if config.CAPTURE_CONTENT:
                        span.set_attribute("app.answer", response.get("answer", ""))
                    return {**response, "origin": "semantic_cache"}

        employee = None
        if personal and x_employee_id:
            with telemetry.tracer.start_as_current_span("hr.get_employee") as hr_span:
                hr_span.set_attribute("app.tenant_id", tenant_id)
                hr_span.set_attribute("app.employee_id", x_employee_id)
                employee = hr.get_employee(tenant_id, x_employee_id)
                hr_span.set_attribute("app.hr.found", employee is not None)

        generation = cache.current_generation(tenant_id)

        with telemetry.tracer.start_as_current_span("retrieval.search") as ret_span:
            ret_span.set_attribute("app.tenant_id", tenant_id)
            ret_span.set_attribute("app.retrieval.top_k", config.RETRIEVAL_TOP_K)
            chunks = retrieval.search(tenant_id, embedding)
            ret_span.set_attribute("app.retrieval.chunks_count", len(chunks))

        messages = build_messages(tenant_id, question, chunks, employee)

        with telemetry.tracer.start_as_current_span(f"chat {config.CHAT_MODEL}") as chat_span:
            chat_span.set_attribute("gen_ai.operation.name", "chat")
            chat_span.set_attribute("gen_ai.request.model", config.CHAT_MODEL)
            if config.CAPTURE_CONTENT:
                chat_span.set_attribute("gen_ai.prompt.0.role", messages[0]["role"])
                chat_span.set_attribute("gen_ai.prompt.0.content", messages[0]["content"])
                chat_span.set_attribute("gen_ai.prompt.1.role", messages[1]["role"])
                chat_span.set_attribute("gen_ai.prompt.1.content", messages[1]["content"])
            text, usage = llm.chat(messages)
            prompt_details = usage.get("prompt_tokens_details") or {}
            chat_span.set_attribute("gen_ai.usage.input_tokens", int(usage.get("prompt_tokens", 0)))
            chat_span.set_attribute("gen_ai.usage.output_tokens", int(usage.get("completion_tokens", 0)))
            chat_span.set_attribute(
                "gen_ai.usage.cache_read.input_tokens",
                int(prompt_details.get("cached_tokens", 0)),
            )
            if config.CAPTURE_CONTENT:
                chat_span.set_attribute("gen_ai.completion.0.role", "assistant")
                chat_span.set_attribute("gen_ai.completion.0.content", text)

        answer, cited = parse_model_output(text)

        blocked = security.scan_answer(answer)
        if blocked:
            log.warning("resposta bloqueada pela política de saída tenant=%s", tenant_id)
            span.set_attribute("app.security.answer_blocked", True)
            answer = security.NEUTRAL_BLOCKED_ANSWER
            cited = []

        titles = {c["doc_id"]: c["title"] for c in chunks}
        sources = [{"document_id": doc_id, "title": titles[doc_id]} for doc_id in dict.fromkeys(cited)
                   if doc_id in titles]
        response = {"answer": answer, "sources": sources}

        if not personal and not blocked:
            cache.put_exact(tenant_id, question, response, generation)
            cache.put_semantic(tenant_id, question, embedding, response, generation)

        span.set_attribute("app.origin", "model")
        if config.CAPTURE_CONTENT:
            span.set_attribute("app.answer", answer)
        return {**response, "origin": "model"}


@app.get("/admin/documents")
def list_documents(x_tenant_id: str | None = Header(default=None), x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    return knowledge.list_documents(tenant_id)


@app.post("/admin/documents")
def publish_document(body: DocumentRequest,
                     x_tenant_id: str | None = Header(default=None),
                     x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    title, content, reasons = security.scan_publication(body.title, body.content)
    if reasons:
        log.warning("documento rejeitado na publicação tenant=%s doc_id=%s reasons=%s", tenant_id, body.doc_id, reasons)
        raise HTTPException(
            status_code=422,
            detail={"error": "documento rejeitado pela política de conteúdo", "reasons": reasons},
        )
    knowledge.upsert_document(tenant_id, body.doc_id, title, content)
    return {"doc_id": body.doc_id, "reindex": knowledge.reindex(tenant_id)}


@app.delete("/admin/documents/{doc_id}")
def revoke_document(doc_id: str,
                    x_tenant_id: str | None = Header(default=None),
                    x_role: str | None = Header(default=None)):
    tenant_id = require_tenant(x_tenant_id)
    require_hr(x_role)
    if not knowledge.delete_document(tenant_id, doc_id):
        raise HTTPException(status_code=404, detail="documento não encontrado")
    cache.invalidate_tenant(tenant_id)
    return {"doc_id": doc_id, "reindex": knowledge.reindex(tenant_id, invalidate_cache=True)}
