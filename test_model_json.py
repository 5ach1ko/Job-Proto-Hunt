import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import resume_draft as draft


def static_ask(raw, calls=None):
    def ask(system, user):
        if calls is not None:
            calls.append((system, user))
        return raw

    return ask


class ModelJsonTests(unittest.TestCase):
    def test_accepts_bom_and_single_markdown_json_fence(self):
        payload = {"items": [{"jd_id": "J1", "reason": "中文理由"}]}
        body = json.dumps(payload, ensure_ascii=False)

        self.assertEqual(
            draft._ask_json(static_ask("\ufeff" + body), "system", "user"),
            payload,
        )
        self.assertEqual(
            draft._ask_json(
                static_ask("\ufeff```JSON\n" + body + "\n```\n"),
                "system",
                "user",
            ),
            payload,
        )

    def test_accepts_object_trailing_commas_without_touching_strings(self):
        raw = (
            "{\n"
            '  "items": [{"reason": "keep ,} and \\"quoted\\", still text",}],\n'
            '  "note": "inside ,} stays",\n'
            "}"
        )
        data = draft._ask_json(static_ask(raw), "system", "user")

        self.assertEqual(
            data["items"][0]["reason"],
            'keep ,} and "quoted", still text',
        )
        self.assertEqual(data["note"], "inside ,} stays")

    def test_rejects_truncated_multiple_objects_and_mixed_text(self):
        cases = [
            ('{"items": [{"reason": "SECRET_TRUNCATED', ("Truncated", "line", "column")),
            (
                '{"items": []} {"secret": "SECRET_MULTI"}',
                ("Multiple", "line", "column"),
            ),
            ("SECRET_PREFIX\n{\"items\": []}", ("without commentary",)),
            (
                '{"items": []}\nSECRET_TRAILER',
                ("trailing text", "line", "column"),
            ),
        ]
        for raw, phrases in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as caught:
                    draft._ask_json(
                        static_ask(raw), "system", "user", stage="Stage one"
                    )
                message = str(caught.exception)
                self.assertIn("Stage one", message)
                self.assertIn("JSON", message)
                self.assertIn("Retry", message)
                self.assertNotIn("SECRET_", message)
                for phrase in phrases:
                    self.assertIn(phrase, message)

    def test_rejects_fence_abuse_and_malformed_commas(self):
        cases = [
            (
                '```json\n{"a": 1}\n```\n```json\n{"b": 2}\n```',
                "Multiple",
            ),
            ('```json\n{"a": 1}\n```\nafter', "outside code fence"),
            ('before\n```json\n{"a": 1}\n```', "without commentary"),
            ('```js\n{"a": 1}\n```', "Only one JSON"),
        ]
        for raw, phrase in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as caught:
                    draft._ask_json(
                        static_ask(raw), "system", "user", stage="Stage one"
                    )
                message = str(caught.exception)
                self.assertIn("Stage one", message)
                self.assertIn("Retry", message)
                self.assertIn(phrase, message)
                self.assertNotIn(raw, message)

        for raw in ("{,}", '{"a": 1,,}', '{"a": ,}'):
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as caught:
                    draft._ask_json(
                        static_ask(raw), "system", "user", stage="Stage one"
                    )
                message = str(caught.exception)
                self.assertIn("Stage one", message)
                self.assertIn("Retry", message)
                self.assertNotIn(raw, message)

    def test_pipeline_parse_failures_include_stage_and_never_retry(self):
        with TemporaryDirectory() as tmp:
            rules = Path(tmp) / "rules.txt"
            rules.write_text("SECRET_RULE", encoding="utf-8")

            calls = []
            replies = ['{"items": [{"reason": "SECRET_STAGE1']

            def failing_first(system, user):
                calls.append((system, user))
                return replies.pop(0)

            with self.assertRaises(ValueError) as caught:
                draft.generate("SECRET_JD", "SECRET_CV", rules, failing_first)
            self.assertEqual(len(calls), 1)
            message = str(caught.exception)
            for phrase in ("Generate", "Truncated", "line", "column", "Retry"):
                self.assertIn(phrase, message)
            for secret in (
                "SECRET_STAGE1",
                "SECRET_JD",
                "SECRET_CV",
                "SECRET_RULE",
            ):
                self.assertNotIn(secret, message)

            calls = []
            replies = [
                '{"edits": [], "cover_letter": "x"} {"secret": "SECRET_STAGE2"}',
            ]

            def failing_second(system, user):
                calls.append((system, user))
                return replies.pop(0)

            with self.assertRaises(ValueError) as caught:
                draft.generate("JD text", "CV text", rules, failing_second)
            self.assertEqual(len(calls), 1)
            message = str(caught.exception)
            for phrase in ("Generate", "Multiple", "line", "column", "Retry"):
                self.assertIn(phrase, message)
            for secret in ("SECRET_STAGE2", "SECRET_RULE"):
                self.assertNotIn(secret, message)

    def test_prompts_are_limited_to_mode_rules_and_output_schema(self):
        rules = 'Custom rules\nUse "original wording".'
        schema = '{"edits": [{"original_id": "R1", "replacement": "<full revised paragraph>"}]}'
        for kind, mode in (("resume", "resume-tailoring"), ("cover", "cover-letter"),
                           (None, "resume-and-cover-letter")):
            expected = schema if kind else schema[:-1] + ', "cover_letter": "<1-299 words>"}'
            self.assertEqual(draft._generation_system(rules, kind),
                             f"{mode}\n{rules}\n\nReturn JSON only: {expected}")


if __name__ == "__main__":
    unittest.main()
