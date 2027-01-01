"""Automated clean-code quality gate for MahihiShiina 2.0.

Enforces formatting, linting, static type checking, and code-hygiene invariants
for both local development and GitHub Actions CI.

Usage:
    python scripts/check_quality.py
    python scripts/check_quality.py --staged
    python scripts/check_quality.py --ci --base origin/main
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tokenize
from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

IGNORED_DIRS = {
    ".git",
    ".venv",
    ".ruff_cache",
    ".pytest_cache",
    "__pycache__",
    "data",
    "KarutaRecord",
    "private_ext",
    "node_modules",
}

# Protected Python files and globs that MUST remain 100% Ruff-formatted,
# zero-lint (per pyproject.toml), and clean under `ty check`.
PROTECTED_PYTHON_GLOBS: tuple[str, ...] = (
    "cogs/AFK/*.py",
    "cogs/Economy/*.py",
    "cogs/Moderation/*.py",
    "cogs/Some fun tracking cmd/*.py",
    "cogs/Voicechat/*.py",
    "cogs/Utils/convert.py",
    "cogs/Utils/info.py",
    "cogs/Utils/load.py",
    "cogs/Utils/random.py",
    "cogs/Utils/serverinfo.py",
    "cogs/Utils/setnick.py",
    "cogs/Utils/userinfo.py",
    "dashboard/maimai/*.py",
    "events/*.py",
    "pve/**/*.py",
    "scripts/*.py",
    "utils/activity_db.py",
    "utils/audit_logger.py",
    "utils/auto_reply.py",
    "utils/destiny_data.py",
    "utils/economy_db.py",
    "utils/economy_mixins/*.py",
    "utils/modmail_db.py",
    "utils/pathway_data.py",
    "utils/pet_card_ui.py",
    "utils/story_data.py",
    "utils/story_pet_data.py",
    "utils/ui.py",
    "config.py",
    "tests/test_activity_tracker.py",
    "tests/test_discord_characterization.py",
    "tests/test_economy_characterization.py",
    "tests/test_listener_behavior.py",
    "tests/test_maimai_characterization.py",
    "tests/test_maimai_engines.py",
    "tests/test_maimai_routes.py",
    "tests/test_pve_characterization.py",
    "tests/test_pve_combat.py",
    "tests/test_pve_coop.py",
    "tests/test_pve_db.py",
    "tests/test_pve_engine.py",
    "tests/test_pve_items.py",
    "tests/test_pve_random_state.py",
    "tests/test_toir_progression.py",
    "tests/test_quality_gate.py",
)

# Legacy files inside a protected glob not yet migrated to the clean baseline.
# Once cleaned, remove the path from this set so it stays permanently protected.
PROTECTED_EXCLUDES: set[str] = {
    "events/web_dashboard.py",
}

PROTECTED_FRONTEND_FILES: tuple[str, ...] = (
    "dashboard/static/maimai/app.js",
    "dashboard/static/maimai/index.html",
    "dashboard/static/maimai/styles.css",
    "docs/pve/sim_v22.mjs",
)

# Known upstream Disnake type-stub false positives that cannot be fixed in
# application code without type-ignore suppressions or altering runtime signatures.
KNOWN_TY_UPSTREAM_STUB_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"Argument to bound method `InvokableApplicationCommand\.error` is incorrect:"
    ),
    re.compile(
        r"Argument to bound method `Guild\.kick` is incorrect: "
        r"Expected `Snowflake`, found `Member`"
    ),
)

TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore\b", re.IGNORECASE)
BARE_NOQA_RE = re.compile(r"#\s*noqa\b(?!\s*:\s*[A-Z0-9, ]+)", re.IGNORECASE)
TY_DIAG_LINE_RE = re.compile(r"^(.+?):(\d+):(\d+):\s+(error|warning)\[")


def _rel(path: Path) -> str:
    return path.resolve().relative_to(REPO_ROOT).as_posix()


def _is_ignored(path: Path) -> bool:
    return any(part in IGNORED_DIRS for part in path.parts)


def collect_protected_python_files() -> list[str]:
    found: set[str] = set()
    for pattern in PROTECTED_PYTHON_GLOBS:
        for path in REPO_ROOT.glob(pattern):
            if path.is_file() and not _is_ignored(path):
                rel = _rel(path)
                if rel not in PROTECTED_EXCLUDES:
                    found.add(rel)
    return sorted(found)


def collect_git_python_files(
    *, base: str | None, staged: bool, diff_filter: str = "ACM"
) -> list[str]:
    if staged:
        cmd = [
            "git",
            "diff",
            "--cached",
            "--name-only",
            f"--diff-filter={diff_filter}",
        ]
    elif base:
        cmd = [
            "git",
            "diff",
            "--name-only",
            f"--diff-filter={diff_filter}",
            f"{base}...HEAD",
        ]
    else:
        return []

    proc = subprocess.run(
        cmd,
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        print(
            f"[quality] Warning: git diff failed ({' '.join(cmd)}): {proc.stderr.strip()}",
            file=sys.stderr,
        )
        return []

    files: list[str] = []
    for raw in proc.stdout.splitlines():
        rel = raw.strip().replace("\\", "/")
        if not rel or not rel.endswith(".py"):
            continue
        p = REPO_ROOT / rel
        if p.is_file() and not _is_ignored(p):
            files.append(rel)
    return sorted(set(files))


def resolve_tool(name: str, explicit: str | None, env_var: str) -> str | None:
    if explicit:
        return explicit
    env_val = os.environ.get(env_var)
    if env_val:
        return env_val
    found = shutil.which(name)
    if found:
        return found
    # Check adjacent Scripts/bin directory of the active Python interpreter.
    py_dir = Path(sys.executable).resolve().parent
    for candidate in (
        py_dir / name,
        py_dir / f"{name}.exe",
        py_dir / "Scripts" / name,
        py_dir / "Scripts" / f"{name}.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    return None


def run_ruff_format_check(ruff_bin: str, files: list[str]) -> bool:
    if not files:
        return True
    print(f"[quality] Running ruff format --check on {len(files)} file(s)...")
    proc = subprocess.run(
        [ruff_bin, "format", "--check", *files],
        cwd=REPO_ROOT,
        check=False,
    )
    return proc.returncode == 0


def run_ruff_lint_check(ruff_bin: str, files: list[str]) -> bool:
    if not files:
        return True
    print(f"[quality] Running ruff check on {len(files)} file(s)...")
    proc = subprocess.run(
        [ruff_bin, "check", "--output-format", "concise", *files],
        cwd=REPO_ROOT,
        check=False,
    )
    return proc.returncode == 0


def run_ty_check(ty_bin: str, files: list[str], *, ci_mode: bool) -> bool:
    if not files:
        return True
    print(f"[quality] Running ty check on {len(files)} file(s)...")
    proc = subprocess.run(
        [
            ty_bin,
            "check",
            "--python",
            sys.executable,
            "--output-format",
            "concise",
            *files,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    imageio_missing = importlib.util.find_spec("imageio_ffmpeg") is None
    unexpected: list[str] = []
    allowed_count = 0

    for line in proc.stdout.splitlines():
        if not TY_DIAG_LINE_RE.match(line):
            continue
        if any(pat.search(line) for pat in KNOWN_TY_UPSTREAM_STUB_PATTERNS):
            allowed_count += 1
            continue
        if (
            not ci_mode
            and imageio_missing
            and "Cannot resolve imported module `imageio_ffmpeg`" in line
        ):
            allowed_count += 1
            continue
        unexpected.append(line)

    if unexpected:
        print("[quality] Unexpected ty diagnostics found:", file=sys.stderr)
        for line in unexpected:
            print(f"  {line}", file=sys.stderr)
        return False

    if proc.returncode not in (0, 1):
        print(
            f"[quality] ty exited unexpectedly ({proc.returncode}): {proc.stderr}",
            file=sys.stderr,
        )
        return False

    print(
        f"[quality] ty check passed (0 unexpected diagnostics; "
        f"{allowed_count} known upstream Disnake stub allowance(s))."
    )
    return True


def run_hygiene_checks(files: Iterable[str]) -> bool:
    violations: list[str] = []
    for rel in files:
        path = REPO_ROOT / rel
        source = path.read_text(encoding="utf-8-sig")
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
        for tok_type, tok_str, (line_no, _), _, _ in tokens:
            if tok_type == tokenize.COMMENT:
                if TYPE_IGNORE_RE.search(tok_str):
                    violations.append(
                        f"{rel}:{line_no}: forbidden `# type: ignore` comment "
                        f"(fix typing or use a Protocol instead)"
                    )
                if BARE_NOQA_RE.search(tok_str):
                    violations.append(
                        f"{rel}:{line_no}: forbidden blanket `# noqa` "
                        f"(specify explicit rule code or fix the issue)"
                    )

        # Detect deprecated `disnake.Embed.Empty` usage in code tokens (not strings/comments).
        code_tokens = [
            (tok_str, line_no)
            for tok_type, tok_str, (line_no, _), _, _ in tokens
            if tok_type
            not in (
                tokenize.COMMENT,
                tokenize.STRING,
                tokenize.NL,
                tokenize.NEWLINE,
                tokenize.INDENT,
                tokenize.DEDENT,
                tokenize.ENDMARKER,
            )
        ]
        for idx in range(len(code_tokens) - 4):
            window = [code_tokens[idx + offset][0] for offset in range(5)]
            if window == ["disnake", ".", "Embed", ".", "Empty"]:
                line_no = code_tokens[idx][1]
                violations.append(
                    f"{rel}:{line_no}: deprecated `disnake.Embed.Empty` "
                    f"(use `None` instead)"
                )

    if violations:
        print("[quality] Hygiene violations found:", file=sys.stderr)
        for v in violations:
            print(f"  {v}", file=sys.stderr)
        return False

    print(
        "[quality] Hygiene checks passed (no type: ignore, bare noqa, or Embed.Empty)."
    )
    return True


def run_prettier_check(*, required: bool) -> bool:
    existing = [f for f in PROTECTED_FRONTEND_FILES if (REPO_ROOT / f).is_file()]
    if not existing:
        return True

    prettier_bin = shutil.which("prettier")
    npx_bin = shutil.which("npx")
    if prettier_bin:
        cmd = [prettier_bin, "--check", *existing]
    elif npx_bin and required:
        cmd = [npx_bin, "--yes", "prettier@3.7.4", "--check", *existing]
    else:
        if required:
            print(
                "[quality] Error: Prettier/npx not found in PATH.",
                file=sys.stderr,
            )
            return False
        print("[quality] Skipping Prettier check locally (prettier not in PATH).")
        return True

    print(f"[quality] Running Prettier --check on {len(existing)} frontend file(s)...")
    proc = subprocess.run(cmd, cwd=REPO_ROOT, check=False)
    return proc.returncode == 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="MahihiShiina 2.0 automated clean-code quality gate."
    )
    parser.add_argument(
        "--ci",
        action="store_true",
        help="Strict CI mode (all tools required, no local optional-import allowances).",
    )
    parser.add_argument(
        "--base",
        default=None,
        help="Git base ref for PR ratchet (e.g. origin/main).",
    )
    parser.add_argument(
        "--staged",
        action="store_true",
        help="Also enforce Ruff format/lint & hygiene on all git-staged Python files.",
    )
    parser.add_argument(
        "--prettier",
        action="store_true",
        help="Require Prettier check on protected frontend files.",
    )
    parser.add_argument(
        "--ruff", default=None, help="Explicit path to ruff executable."
    )
    parser.add_argument("--ty", default=None, help="Explicit path to ty executable.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    ruff_bin = resolve_tool("ruff", args.ruff, "RUFF_BIN")
    ty_bin = resolve_tool("ty", args.ty, "TY_BIN")

    missing = [
        name for name, path in (("ruff", ruff_bin), ("ty", ty_bin)) if path is None
    ]
    if missing:
        print(
            f"[quality] Missing required tool(s): {', '.join(missing)}.\n"
            "Install them with:\n"
            "  python -m pip install ruff==0.17.8 ty==1.5.0",
            file=sys.stderr,
        )
        return 2

    assert ruff_bin is not None
    assert ty_bin is not None

    protected_files = collect_protected_python_files()
    changed_files = collect_git_python_files(
        base=args.base, staged=args.staged, diff_filter="ACM"
    )
    added_files = collect_git_python_files(
        base=args.base, staged=args.staged, diff_filter="A"
    )
    lint_and_format_targets = sorted(set(protected_files) | set(changed_files))
    ty_targets = sorted(set(protected_files) | set(added_files))

    ok = True
    ok &= run_ruff_format_check(ruff_bin, lint_and_format_targets)
    ok &= run_ruff_lint_check(ruff_bin, lint_and_format_targets)
    ok &= run_ty_check(ty_bin, ty_targets, ci_mode=args.ci)
    ok &= run_hygiene_checks(lint_and_format_targets)
    if args.ci or args.prettier:
        ok &= run_prettier_check(required=args.ci or args.prettier)

    if not ok:
        print(
            "\n[quality] FAILED. Fix the issues above before committing or opening a PR.",
            file=sys.stderr,
        )
        return 1

    print("\n[quality] ALL CLEAN-CODE GATES PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
