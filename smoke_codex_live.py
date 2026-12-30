"""Manual live smoke test for the local ChatGPT-backed Codex adapter.

This script never runs automatically. It requires the explicit --synthetic
flag and uses only clearly fictional English data in a temporary directory.
It never prints prompts, job descriptions, resumes, rules, or model output.
"""
import sys
import tempfile
from pathlib import Path

import core
import codex_provider

SYNTHETIC_JD = (
    "Fictional Library Assistant at Exampleville Community Library.\n"
    "Help visitors locate books and keep the catalogue tidy."
)
SYNTHETIC_RESUME = (
    "Jordan Example\n"
    "Volunteer at Exampleville Community Library.\n"
    "Helped visitors locate books and organised returned items."
)
SYNTHETIC_RULES = (
    "Use concise plain English. Keep every fact exactly as written. "
    "Do not invent employers, dates, numbers, skills, or achievements."
)


def _valid_result(result):
    if not isinstance(result, dict):
        return False
    if not isinstance(result.get("items"), list):
        return False
    if not isinstance(result.get("edits"), list):
        return False
    for key in ("cover_letter", "tailored_resume"):
        value = result.get(key)
        if not isinstance(value, str) or not value.strip():
            return False
    return True


def main(argv=None):
    args = sys.argv[1:] if argv is None else list(argv)
    if args != ["--synthetic"]:
        print("Usage: python smoke_codex_live.py --synthetic")
        return 2
    try:
        with tempfile.TemporaryDirectory(prefix="codex-smoke-") as directory:
            rules_path = Path(directory) / "synthetic_rules.txt"
            rules_path.write_text(SYNTHETIC_RULES, encoding="utf-8")
            result = codex_provider.codex_generate(
                SYNTHETIC_JD,
                SYNTHETIC_RESUME,
                rules_path,
            )
    except core.ApiError:
        print("Synthetic Codex smoke test failed.")
        return 1
    except Exception:
        print("Synthetic Codex smoke test failed.")
        return 1
    if not _valid_result(result):
        print("Synthetic Codex smoke test failed.")
        return 1
    print("Synthetic Codex smoke test passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
