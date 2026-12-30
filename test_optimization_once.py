import json
import unittest
from unittest.mock import patch, Mock

import resume_draft
import material_optimization as mo
import test_split_pipeline as tsp
import test_codex_provider as tcp


JD = "Job description line one\nline two"
TEXT = "First resume line\nLast resume line"
RULES = {"resume": "Keep facts; tighten wording.", "cover": "Keep tone; target the role."}
REPLY = json.dumps({
    "edits": [
        {"original_id": "R2", "replacement": "Better sentence."}
    ]
})


class OptimizeWithModelTests(unittest.TestCase):
    def _case(self, kind):
        text = "First line stays.\nSecond line changes."
        rules = f"Rule for {kind}: make targeted edits."
        jd = "Job needs Python.\nJob needs testing."
        reply = json.dumps({"edits": [{"original_id": "R2", "replacement": "Better sentence."}]})
        return text, rules, jd, reply

    def _expected_system(self, kind, rules):
        mode = "resume-optimization" if kind == "resume" else "cover-letter-optimization"
        return (f"{mode}\n{rules}\n\nReturn JSON only: "
                '{"edits": [{"original_id": "R1", "replacement": "<full revised paragraph>"}]}')

    def _check_user(self, user, jd):
        self.assertEqual(user, {"jd": jd, "resume_lines": {"R1": "First line stays.", "R2": "Second line changes."}})
        self.assertNotIn("items", user)

    def test_deepseek(self):
        for kind in ("resume", "cover"):
            with self.subTest(kind=kind):
                text, rules, jd, reply = self._case(kind)
                with patch("core.api", side_effect=[{"is_available": True}, tsp.chat_response(reply)]) as api:
                    res = mo._optimize_with_model("DeepSeek", "fake", jd, text, rules, kind)
                self.assertEqual(res["tailored_resume"], "First line stays.\nBetter sentence.")
                self.assertEqual(
                    [c.args[1] for c in api.call_args_list],
                    ["user/balance", "chat/completions"],
                )
                msgs = api.call_args_list[1].args[2]["messages"]
                self.assertEqual(self._expected_system(kind, rules), msgs[0]["content"])
                user = json.loads(msgs[1]["content"])
                self._check_user(user, jd)

    def test_codex(self):
        for kind in ("resume", "cover"):
            with self.subTest(kind=kind):
                text, rules, jd, reply = self._case(kind)
                fake = tcp.FakeCodex([reply])
                with patch("codex_provider._find_codex", return_value=tcp.CODEX_PATH), \
                     patch("codex_provider.subprocess.run", side_effect=fake):
                    res = mo._optimize_with_model("Codex", "fake", jd, text, rules, kind)
                self.assertEqual(res["tailored_resume"], "First line stays.\nBetter sentence.")
                self.assertEqual(len(fake.ask_calls), 1)
                prompt = fake.ask_calls[0][1]["input"].decode("utf-8")
                self.assertEqual(prompt.rstrip().rsplit("\n\n", 1)[0], self._expected_system(kind, rules))
                user = tcp._prompt_payload(prompt)
                self._check_user(user, jd)

    def test_deepseek_invalid_json_and_unknown_id(self):
        bad_replies = [
            "not json at all",
            json.dumps({"edits": [{"original_id": "Z9", "replacement": "x"}]}),
        ]
        for reply in bad_replies:
            with self.subTest(reply=reply):
                with patch(
                    "core.api",
                    side_effect=[{"is_available": True}, tsp.chat_response(reply)],
                ) as api:
                    with self.assertRaises(ValueError):
                        mo._optimize_with_model(
                            "DeepSeek", "fake", JD, TEXT, RULES["resume"], "resume"
                        )
                self.assertEqual(len(api.call_args_list), 2)
                self.assertEqual(
                    [c.args[1] for c in api.call_args_list],
                    ["user/balance", "chat/completions"],
                )

    def test_pipeline_applies_edits(self):
        for kind in ("resume", "cover"):
            with self.subTest(kind=kind):
                ask = Mock(
                    side_effect=[
                        REPLY,
                    ]
                )
                result = resume_draft._run_pipeline(
                    JD, TEXT, RULES[kind], ask, kind=kind
                )
                self.assertEqual(ask.call_count, 1)
                lines = TEXT.split("\n")
                self.assertIn("Better sentence.", result["tailored_resume"])
                self.assertIn(lines[0], result["tailored_resume"])
