"""Regression tests for scripts/check_quality.py hygiene and config invariants."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import check_quality


class QualityGateTests(unittest.TestCase):
    def _check_source(self, source: str) -> bool:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "sample.py"
            sample.write_text(source, encoding="utf-8")
            with patch.object(check_quality, "REPO_ROOT", root):
                return check_quality.run_hygiene_checks(["sample.py"])

    def test_hygiene_rejects_type_ignore_bare_noqa_and_embed_empty(self):
        self.assertFalse(self._check_source("x = 1  # " + "type: ignore\n"))
        self.assertFalse(self._check_source("x = 1  # " + "noqa\n"))
        self.assertFalse(self._check_source("val = disnake.Embed." + "Empty\n"))

    def test_hygiene_allows_clean_code_explicit_noqa_and_string_mentions(self):
        clean_src = (
            'msg = "do not use # type: ignore or disnake.Embed.Empty"\n'
            "x = 1  # noqa: E501\n"
            "y = None\n"
        )
        self.assertTrue(self._check_source(clean_src))

    def test_protected_files_list_contains_core_clean_modules(self):
        protected = set(check_quality.collect_protected_python_files())
        for required in (
            "config.py",
            "utils/ui.py",
            "utils/audit_logger.py",
            "utils/economy_db.py",
            "utils/economy_mixins/common.py",
            "cogs/Economy/economy.py",
            "dashboard/maimai/routes.py",
            "pve/combat/engine.py",
            "scripts/check_quality.py",
            "tests/test_quality_gate.py",
        ):
            self.assertIn(required, protected)
