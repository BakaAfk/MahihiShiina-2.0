from __future__ import annotations

import ast
import importlib.util
from pathlib import Path
import sys
import unittest

import config
from utils.economy_db import DEFAULT_SHOP_CATALOG


REPO_ROOT = Path(__file__).resolve().parent.parent


class TestPveCogsAndCommandBudget(unittest.TestCase):
    def test_dynamic_import_all_pve_cogs(self):
        """SPEC §12.8: Toàn bộ `cogs/PvE/*.py` import sạch theo đúng cơ chế CI và `main.py`."""
        pve_dir = REPO_ROOT / "cogs" / "PvE"
        py_files = sorted(p for p in pve_dir.rglob("*.py") if p.name != "__init__.py")
        self.assertGreaterEqual(len(py_files), 6)

        for file_path in py_files:
            mod_name = ".".join(file_path.relative_to(REPO_ROOT).with_suffix("").parts)
            spec = importlib.util.spec_from_file_location(mod_name, file_path)
            self.assertIsNotNone(spec)
            self.assertIsNotNone(spec.loader)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            if file_path.name != "common.py":
                self.assertTrue(hasattr(mod, "setup"), f"{file_path.name} phải có hàm setup(bot)")

    def test_global_slash_command_budget_under_100(self):
        """SPEC D11: Tổng số lệnh top-level `@commands.slash_command` toàn bot <= 100, riêng PvE đúng 10 lệnh."""
        total_top_level = 0
        pve_top_level: list[str] = []

        for py_file in (REPO_ROOT / "cogs").rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    continue
                for dec in node.decorator_list:
                    if not isinstance(dec, ast.Call):
                        continue
                    func = dec.func
                    is_slash = (isinstance(func, ast.Attribute) and func.attr == "slash_command") or (
                        isinstance(func, ast.Name) and func.id == "slash_command"
                    )
                    if not is_slash:
                        continue
                    total_top_level += 1
                    if "PvE" in py_file.parts:
                        cmd_name = node.name
                        for kw in dec.keywords:
                            if kw.arg == "name" and isinstance(kw.value, ast.Constant):
                                cmd_name = str(kw.value.value)
                        pve_top_level.append(cmd_name)

        self.assertEqual(
            sorted(pve_top_level),
            sorted(["nhanvat", "nv", "phapbao", "sanyeu", "sy", "khieuchien", "kc", "hungthu", "ht", "pve", "camnang"]),
        )
        self.assertLessEqual(total_top_level, 100, f"Vượt giới hạn 100 slash command của Discord: {total_top_level}")

    def test_pve_guide_tabs_fit_discord_embed_limits(self):
        from utils.pve_guide import GUIDE_TABS, build_pve_guide_embed

        self.assertEqual(len(GUIDE_TABS), 7)
        for key, _, _ in GUIDE_TABS:
            emb = build_pve_guide_embed(key)
            self.assertLessEqual(len(emb.title or ""), 256, f"Tab {key} title > 256")
            self.assertLessEqual(len(emb.description or ""), 4096, f"Tab {key} description > 4096")
            total_len = len(emb.title or "") + len(emb.description or "")
            for field in emb.fields:
                self.assertLessEqual(len(field.name), 256, f"Tab {key} field name > 256")
                self.assertLessEqual(len(field.value), 1024, f"Tab {key} field '{field.name}' > 1024 ({len(field.value)} chars)")
                total_len += len(field.name) + len(field.value)
            self.assertLessEqual(total_len, 6000, f"Tab {key} total embed length > 6000")

    def test_pve_config_validation_and_shop_catalog(self):
        self.assertIs(config.validate_setting_value("FEATURE_FLAGS.pve_tower", "true"), True)
        self.assertEqual(config.validate_setting_value("CULTIVATION_CONFIG.hunt_event_chance", "1.5"), 1.5)
        self.assertEqual(config.validate_setting_value("PVE_CONFIG.stamina_max", "150"), 150)
        self.assertEqual(config.validate_setting_value("PVE_CONFIG.coin_multiplier", "1.25"), 1.25)

        shop_codes = {entry["effect_code"] for entry in DEFAULT_SHOP_CATALOG}
        for code in ("pve_dai_hoan_dan", "pve_thien_cong_phu", "pve_hoi_linh_dan", "pve_chuyen_tu_dan"):
            self.assertIn(code, shop_codes)


if __name__ == "__main__":
    unittest.main()
