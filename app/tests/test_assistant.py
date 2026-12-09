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

from assistant import cache  # noqa: E402


class CacheKeyTests(unittest.TestCase):
    def test_exact_key_isolates_tenants_and_normalizes_question(self):
        k_estrela = cache.exact_key("estrela", "Qual o valor do vale-refeição?")
        k_estrela_norm = cache.exact_key("estrela", "  qual   o valor do vale-refeição? ")
        k_boreal = cache.exact_key("boreal", "Qual o valor do vale-refeição?")
        self.assertEqual(k_estrela, k_estrela_norm)
        self.assertNotEqual(k_estrela, k_boreal)


if __name__ == "__main__":
    unittest.main()
