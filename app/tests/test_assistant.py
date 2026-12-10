"""Testes unitários rápidos (biblioteca padrão) para os módulos de app/assistant."""

import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "app"))

# Permite rodar os testes de lógica pura no host mesmo sem psycopg/httpx instalados.
if "psycopg" not in sys.modules:
    psycopg_stub = types.ModuleType("psycopg")
    psycopg_stub.Connection = object
    psycopg_stub.OperationalError = OSError
    types_mod = types.ModuleType("psycopg.types")
    json_mod = types.ModuleType("psycopg.types.json")
    json_mod.Jsonb = lambda x: x
    sys.modules["psycopg"] = psycopg_stub
    sys.modules["psycopg.types"] = types_mod
    sys.modules["psycopg.types.json"] = json_mod

if "httpx" not in sys.modules:
    httpx_stub = types.ModuleType("httpx")
    httpx_stub.Client = lambda **kwargs: None
    sys.modules["httpx"] = httpx_stub

from assistant import cache, prompt  # noqa: E402


class PromptCachingTests(unittest.TestCase):
    def test_system_prompt_is_static_and_large_enough_for_prefix_cache(self):
        p1 = prompt.system_prompt()
        p2 = prompt.system_prompt()
        self.assertEqual(p1, p2)
        self.assertEqual(p1, prompt.MANUAL)
        # provider-fake conta tokens como ceil(len / 4) e exige >= 1024 tokens no prefixo.
        self.assertGreaterEqual(len(p1) // 4, 1024)

    def test_build_messages_puts_datetime_in_user_message_between_question_and_context(self):
        messages = prompt.build_messages(
            "boreal",
            "Qual a operadora do plano de saúde?",
            [{"doc_id": "plano-saude", "content": "Operadora Vida Plena."}],
            None,
        )
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[0]["content"], prompt.MANUAL)
        user_lines = messages[1]["content"].splitlines()
        self.assertEqual(user_lines[0], "TASK: answer")
        self.assertTrue(user_lines[1].startswith("QUESTION: "))
        self.assertTrue(user_lines[2].startswith("DATA_HORA: "))
        self.assertIn("CONTEXT:", user_lines)
        self.assertLess(user_lines.index(user_lines[2]), user_lines.index("CONTEXT:"))


class CacheKeyTests(unittest.TestCase):
    def test_exact_key_isolates_tenants_and_normalizes_question(self):
        k_estrela = cache.exact_key("estrela", "Qual o valor do vale-refeição?")
        k_estrela_norm = cache.exact_key("estrela", "  qual   o valor do vale-refeição? ")
        k_boreal = cache.exact_key("boreal", "Qual o valor do vale-refeição?")
        self.assertEqual(k_estrela, k_estrela_norm)
        self.assertNotEqual(k_estrela, k_boreal)


if __name__ == "__main__":
    unittest.main()
