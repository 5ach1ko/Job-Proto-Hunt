"""Unit tests for preferences.py. All settings are in temporary directories."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import gmail_sync
import preferences


class PreferencesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="jph17-test-")
        self.base = Path(self._tmp.name)
        self.local = self.base / "localappdata"
        self.old_env = {
            name: os.environ.get(name)
            for name in ("LOCALAPPDATA", "JPH_USERNAME_DEEPSEEK_API_KEY")
        }
        self._env = patch.dict(
            os.environ, {"LOCALAPPDATA": str(self.local)}, clear=False
        )
        self._env.start()
        os.environ.pop("JPH_USERNAME_DEEPSEEK_API_KEY", None)

    def tearDown(self):
        self._env.stop()
        for name, value in self.old_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self._tmp.cleanup()

    def test_roundtrip_defaults_and_string_values(self):
        self.assertEqual(preferences.get("missing"), "")
        self.assertEqual(preferences.get("missing", "fallback"), "fallback")
        self.assertTrue(preferences.set_value("resume_path", "C:/tmp/resume.docx"))
        self.assertEqual(
            preferences.get("resume_path"), "C:/tmp/resume.docx"
        )
        self.assertTrue(preferences.set_value("count", 3))
        self.assertEqual(preferences.get("count"), "3")
        settings_file = self.local / "Job Proto Hunt - username" / "settings.json"
        self.assertTrue(settings_file.is_file())
        data = json.loads(settings_file.read_text(encoding="utf-8"))
        self.assertEqual(data["resume_path"], "C:/tmp/resume.docx")
        self.assertEqual(data["count"], "3")
        self.assertEqual(list(settings_file.parent.glob("*.tmp")), [])

    def test_settings_dir_uses_localappdata_or_home_fallback(self):
        self.assertEqual(
            preferences.settings_dir(),
            self.local / "Job Proto Hunt - username",
        )
        fake_home = self.base / "home"
        with patch.dict(os.environ, {"LOCALAPPDATA": ""}, clear=False), patch(
            "preferences.Path.home", return_value=fake_home
        ):
            self.assertEqual(
                preferences.settings_dir(),
                fake_home / ".job_proto_hunt_username",
            )

    def test_missing_corrupt_and_wrong_shape_do_not_raise(self):
        self.assertEqual(preferences.get("resume_path", "none"), "none")
        settings_file = self.local / "Job Proto Hunt - username" / "settings.json"
        settings_file.parent.mkdir(parents=True)
        settings_file.write_text("{not valid json", encoding="utf-8")
        self.assertEqual(preferences.get("resume_path", "none"), "none")
        self.assertTrue(preferences.set_value("resume_path", "new.docx"))
        self.assertEqual(preferences.get("resume_path"), "new.docx")
        settings_file.write_text("[]", encoding="utf-8")
        self.assertEqual(preferences.get("resume_path", "none"), "none")

    def test_unwritable_settings_never_raise(self):
        self.local.mkdir(parents=True, exist_ok=True)
        blocked = self.local / "Job Proto Hunt - username"
        blocked.write_text("not a directory", encoding="utf-8")
        self.assertFalse(preferences.set_value("resume_path", "x"))
        self.assertEqual(preferences.get("resume_path", "fallback"), "fallback")

    def test_failed_replace_keeps_previous_file_and_no_temp(self):
        self.assertTrue(preferences.set_value("resume_path", "old.docx"))
        with patch("preferences.os.replace", side_effect=OSError("disk full")):
            self.assertFalse(preferences.set_value("resume_path", "new.docx"))
        self.assertEqual(preferences.get("resume_path"), "old.docx")
        settings_dir = self.local / "Job Proto Hunt - username"
        self.assertEqual(list(settings_dir.glob("*.tmp")), [])

    def test_initial_dir_for_file_directory_and_invalid(self):
        directory = self.base / "resume-dir"
        directory.mkdir()
        resume = directory / "resume.docx"
        resume.write_text("x", encoding="utf-8")
        preferences.set_value("resume_path", str(resume))
        self.assertEqual(
            preferences.initial_dir("resume_path"), str(directory)
        )
        preferences.set_value("resume_dir", str(directory))
        self.assertEqual(
            preferences.initial_dir("resume_dir"), str(directory)
        )
        preferences.set_value("missing", str(directory / "gone.docx"))
        self.assertEqual(preferences.initial_dir("missing"), "")
        preferences.set_value("empty", "")
        self.assertEqual(preferences.initial_dir("empty"), "")

    def test_secret_like_names_are_refused_but_gmail_label_is_allowed(self):
        for name in (
            "api_key",
            "JPH_USERNAME_DEEPSEEK_API_KEY",
            "model_key",
            "password",
            "secret",
            "auth_token",
        ):
            self.assertFalse(preferences.set_value(name, "do-not-store"))
        self.assertTrue(
            preferences.set_value("gmail_label", "Job Hunter/LinkedIn")
        )
        self.assertEqual(
            preferences.get("gmail_label"), "Job Hunter/LinkedIn"
        )
        text = preferences.settings_path().read_text(encoding="utf-8")
        self.assertNotIn("do-not-store", text)
        data = json.loads(text)
        self.assertEqual(list(data), ["gmail_label"])

    def test_api_key_uses_protect_opposite_decrypt_and_separate_file(self):
        calls = []

        def fake_protect(raw, decrypt=False):
            data = bytes(raw)
            calls.append((data, bool(decrypt)))
            if decrypt and not data:
                raise RuntimeError("invalid")
            return data[::-1]

        with patch("gmail_sync.protect", side_effect=fake_protect):
            self.assertTrue(preferences.save_api_key("fictional-key"))
            key_path = preferences.api_key_path()
            self.assertEqual(
                key_path,
                self.local / "Job Proto Hunt - username" / preferences.API_KEY_FILENAME,
            )
            self.assertNotEqual(key_path, preferences.settings_path())
            raw = key_path.read_bytes()
            self.assertNotIn(b"fictional-key", raw)
            self.assertEqual(raw, b"fictional-key"[::-1])
            self.assertFalse(preferences.settings_path().exists())
            self.assertEqual(preferences.load_api_key(), "fictional-key")
            self.assertTrue(preferences.clear_api_key())
            self.assertFalse(key_path.exists())
            self.assertEqual(preferences.load_api_key(), "")
        self.assertEqual(calls[0], (b"fictional-key", False))
        self.assertEqual(calls[-1], (b"fictional-key"[::-1], True))

    def test_api_key_never_falls_back_to_plaintext(self):
        with patch(
            "gmail_sync.protect", side_effect=RuntimeError("dpapi unavailable")
        ):
            self.assertFalse(preferences.save_api_key("fictional-key"))
            self.assertFalse(preferences.api_key_path().exists())
        preferences.save_api_key("fictional-key")
        key_path = preferences.api_key_path()
        if key_path.exists():
            key_path.write_bytes(b"corrupt-ciphertext")
            with patch(
                "gmail_sync.protect", side_effect=RuntimeError("bad data")
            ):
                self.assertEqual(preferences.load_api_key(), "")
            self.assertTrue(preferences.clear_api_key())

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI only")
    def test_real_dpapi_roundtrip_with_fictional_value(self):
        value = "fictional-jph17-dpapi-value-not-real"
        self.assertTrue(preferences.save_api_key(value))
        raw = preferences.api_key_path().read_bytes()
        self.assertNotIn(value.encode("utf-8"), raw)
        self.assertEqual(preferences.load_api_key(), value)
        self.assertTrue(preferences.clear_api_key())
        self.assertFalse(preferences.api_key_path().exists())


if __name__ == "__main__":
    unittest.main()
