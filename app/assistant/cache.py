"""Cache de respostas: exato (chave pela pergunta) e semântico (pgvector)."""

import hashlib
import re

from psycopg.types.json import Jsonb

from . import config, db


def normalize(question: str) -> str:
    return re.sub(r"\s+", " ", question).strip().lower()


CURRENT_GENERATION = (
    "COALESCE((SELECT g.generation FROM knowledge_generation g WHERE g.tenant_id = %s), 0)"
)


def _generation(conn, tenant_id: str) -> int:
    return int(conn.execute(f"SELECT {CURRENT_GENERATION}", (tenant_id,)).fetchone()[0])


def current_generation(tenant_id: str) -> int:
    with db.connect() as conn:
        return _generation(conn, tenant_id)


def exact_key(tenant_id: str, question: str) -> str:
    return hashlib.sha256(f"{tenant_id}\n{normalize(question)}".encode()).hexdigest()


def get_exact(tenant_id: str, question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response FROM answer_cache WHERE tenant_id = %s AND cache_key = %s "
            f"AND generation = {CURRENT_GENERATION}",
            (tenant_id, exact_key(tenant_id, question), tenant_id),
        ).fetchone()
    return row[0] if row else None


def put_exact(tenant_id: str, question: str, response: dict, generation: int) -> bool:
    with db.connect() as conn:
        if _generation(conn, tenant_id) != generation:
            return False
        conn.execute(
            "INSERT INTO answer_cache (tenant_id, cache_key, question, response, generation) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, cache_key) DO UPDATE SET question = EXCLUDED.question, "
            "response = EXCLUDED.response, generation = EXCLUDED.generation, created_at = NOW()",
            (tenant_id, exact_key(tenant_id, question), question, Jsonb(response), generation),
        )
    return True


def get_semantic(tenant_id: str, embedding: list[float]) -> tuple[dict, float] | None:
    vector = db.vector_literal(embedding)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "WHERE generation = COALESCE((SELECT g.generation FROM knowledge_generation g "
            "WHERE g.tenant_id = semantic_cache.tenant_id), 0) "
            "ORDER BY embedding <=> %s::vector LIMIT 1",
            (vector, vector),
        ).fetchone()
    if row and row[1] >= config.SEMANTIC_CACHE_THRESHOLD:
        return row[0], float(row[1])
    return None


def put_semantic(tenant_id: str, question: str, embedding: list[float], response: dict, generation: int) -> bool:
    with db.connect() as conn:
        if _generation(conn, tenant_id) != generation:
            return False
        conn.execute(
            "INSERT INTO semantic_cache (tenant_id, question, embedding, response, generation) "
            "VALUES (%s, %s, %s::vector, %s, %s)",
            (tenant_id, question, db.vector_literal(embedding), Jsonb(response), generation),
        )
    return True


def invalidate_tenant(tenant_id: str) -> dict:
    """Remove todas as respostas cacheadas da empresa quando a base muda (INC-03)."""
    with db.connect() as conn:
        generation = conn.execute(
            "INSERT INTO knowledge_generation (tenant_id, generation) VALUES (%s, 1) "
            "ON CONFLICT (tenant_id) DO UPDATE SET generation = knowledge_generation.generation + 1 "
            "RETURNING generation",
            (tenant_id,),
        ).fetchone()[0]
        exact = conn.execute("DELETE FROM answer_cache WHERE tenant_id = %s", (tenant_id,)).rowcount
        semantic = conn.execute("DELETE FROM semantic_cache WHERE tenant_id = %s", (tenant_id,)).rowcount
    return {"exact_deleted": exact, "semantic_deleted": semantic, "generation": generation}
