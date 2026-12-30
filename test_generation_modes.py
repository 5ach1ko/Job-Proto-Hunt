"""Offline coverage for one- and two-call material generation."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import application_ui
from batch_materials import BatchWindow
import codex_provider
import core
import resume_draft as draft
from test_codex_provider import FakeCodex


JD = "Develop C++ and Power\nBI reports. Work with stakeholders on budgets."
EXTRACT = json.dumps({
    "hard": ["C++", "power bi reports", "Power BI reports", "SQL", "port"],
    "soft": ["Work with stakeholders"],
})
PHRASES = {"hard": ["C++", "Power BI reports"], "soft": ["Work with stakeholders"]}
EDIT = '{"edits":[{"original_id":"R2","replacement":"Built Power BI reports."}]}'
TEXT = "Candidate\nPrototype paragraph"
RULE = "Use the V4 template. [P01]"


def response(content):
    return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}


class GenerationModes(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.rules = Path(directory.name) / "rules.md"
        self.rules.write_text(RULE, encoding="utf-8")

    def test_separate_jd_pass_and_writing_pass_for_each_kind(self):
        for kind, mode in (("resume", "resume-tailoring"), ("cover", "cover-letter")):
            with self.subTest(kind=kind):
                ask = Mock(side_effect=[EXTRACT, EDIT])
                output = draft.generate(JD, TEXT, self.rules, ask, kind, calls=2)
                extraction, writing = ask.call_args_list
                self.assertEqual(json.loads(extraction.args[1]), {"jd": JD})
                self.assertNotIn(RULE, extraction.args[0])
                self.assertNotIn(TEXT.splitlines()[1], extraction.args[0])
                self.assertTrue(writing.args[0].startswith(mode + "\n" + RULE))
                self.assertIn("jd_phrases", writing.args[0])
                self.assertEqual(json.loads(writing.args[1]), {
                    "jd": JD, "jd_phrases": PHRASES,
                    "resume_lines": {"R1": "Candidate", "R2": "Prototype paragraph"},
                })
                self.assertEqual(output["material_kind"], kind)
                self.assertEqual(output["tailored_resume"], "Candidate\nBuilt Power BI reports.")

    def test_bad_extraction_does_not_start_writer_or_retry(self):
        for bad in ("not json", "{}", '{"hard":"C++","soft":[]}',
                    '{"hard":[],"soft":[1]}', '{"hard":["SQL"],"soft":[]}',
                    '{"hard":[],"soft":[]}'):
            with self.subTest(reply=bad):
                ask = Mock(return_value=bad)
                with self.assertRaisesRegex(ValueError, "JD Term extraction"):
                    draft.generate(JD, TEXT, self.rules, ask, "cover", calls=2)
                ask.assert_called_once()

    def test_no_third_call_on_writer_error(self):
        ask = Mock(side_effect=['{"hard":["C++"],"soft":[]}', "bad JSON"])
        with self.assertRaisesRegex(ValueError, "Generate"):
            draft.generate(JD, TEXT, self.rules, ask, "resume", calls=2)
        self.assertEqual(ask.call_count, 2)

    def test_batch_deepseek_checks_balance_once_and_calls_twice(self):
        with patch.object(core, "check") as check, patch.object(
            core, "api", side_effect=[response(EXTRACT), response(EDIT)]
        ) as api:
            result = BatchWindow._generate_one(
                SimpleNamespace(kind="resume", calls=2), "DeepSeek", "fake",
                JD, TEXT, self.rules,
            )
        check.assert_called_once_with("fake")
        first, second = [json.loads(c.args[2]["messages"][1]["content"]) for c in api.call_args_list]
        self.assertEqual(first, {"jd": JD})
        self.assertEqual(second["jd_phrases"], PHRASES)
        self.assertEqual(result["material_kind"], "resume")

    def test_codex_cover_uses_one_login_and_two_separate_requests(self):
        fake = FakeCodex([EXTRACT, EDIT])
        with patch.object(codex_provider, "_find_codex", return_value="codex.exe"), \
                patch.object(codex_provider.subprocess, "run", side_effect=fake):
            result = application_ui.generate_with_model(
                "Codex", "", JD, TEXT, self.rules, "cover", calls=2,
            )
        self.assertEqual(len(fake.login_calls), 1)
        first, second = fake.ask_calls
        self.assertNotEqual(first[0][first[0].index("-o")+1], second[0][second[0].index("-o")+1])
        self.assertNotIn(RULE, first[1]["input"].decode())
        self.assertIn(RULE, second[1]["input"].decode())
        self.assertEqual(json.loads(second[1]["input"].splitlines()[-1])["jd_phrases"], PHRASES)
        self.assertEqual(result["material_kind"], "cover")

    def test_invalid_mode_precedes_paid_or_login_checks(self):
        with patch.object(core, "check") as check, patch.object(codex_provider, "_find_codex") as find:
            for value in (0, 3, True, "2"):
                with self.assertRaises(ValueError):
                    draft.deepseek_generate("fake", JD, TEXT, self.rules, "cover", calls=value)
                with self.assertRaises(ValueError):
                    codex_provider.codex_generate(JD, TEXT, self.rules, "resume", calls=value)
            check.assert_not_called()
            find.assert_not_called()

    def test_one_call_is_still_default_and_optimization_is_independent(self):
        ask = Mock(return_value=EDIT)
        draft.generate(JD, TEXT, self.rules, ask, "resume")
        draft.optimize_once(JD, TEXT, RULE, ask, "cover")
        self.assertEqual(ask.call_count, 2)
        for call in ask.call_args_list:
            self.assertEqual(set(json.loads(call.args[1])), {"jd", "resume_lines"})
            self.assertNotIn("jd_phrases", call.args[0])
        self.assertIn("Total 672 model calls", application_ui.model_cost_text("Codex", 336, "cover", calls=2))
        self.assertIn("Total 336 model calls", application_ui.model_cost_text("DeepSeek", 336, "resume"))


if __name__ == "__main__":
    unittest.main()
