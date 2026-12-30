"""Local Codex CLI adapter for the material generation pipeline.

This module is invoked only by explicit user action. It requires a local
ChatGPT-backed Codex CLI, never falls back to an API key, and never reads
Codex authentication files.
"""
import locale
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import core
import resume_draft

_LOGIN_TIMEOUT = 20
_ASK_TIMEOUT = 300
_APPX_PROBE_TIMEOUT = 15
_OUTPUT_NAME = "codex-result-{}.json"
_APPX_LOOKUP_SCRIPT = (
    "(Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).InstallLocation"
)

_ENV_WHITELIST = frozenset(
    {
        "PATH",
        "PATHEXT",
        "COMSPEC",
        "SYSTEMROOT",
        "WINDIR",
        "SYSTEMDRIVE",
        "OS",
        "PROCESSOR_ARCHITECTURE",
        "PROCESSOR_IDENTIFIER",
        "PROCESSOR_LEVEL",
        "PROCESSOR_REVISION",
        "NUMBER_OF_PROCESSORS",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "PROGRAMW6432",
        "PROGRAMDATA",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "APPDATA",
        "LOCALAPPDATA",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "CODEX_HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "TERM",
        "COLORTERM",
        "NO_COLOR",
    }
)
_SENSITIVE_ENV_PARTS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "PROXY",
    "AUTH",
)

def _safe_env(source=None):
    source = os.environ if source is None else source
    env = {}
    for name, value in source.items():
        if not isinstance(name, str) or not isinstance(value, str):
            continue
        upper = name.upper()
        if upper not in _ENV_WHITELIST:
            continue
        if any(part in upper for part in _SENSITIVE_ENV_PARTS):
            continue
        env[name] = value
    return env


def _creation_flags():
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def _cli_name():
    return "codex.exe" if os.name == "nt" else "codex"


def _windows_powershell():
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR") or r"C:\Windows"
    if not os.path.isabs(root):
        root = r"C:\Windows"
    return str(Path(root) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")


def _decode_probe_output(value):
    if value is None:
        return ""
    if not isinstance(value, bytes):
        return _decode(value)
    encodings = ["utf-8-sig", locale.getpreferredencoding(False), "mbcs"]
    seen = set()
    for encoding in encodings:
        if not encoding:
            continue
        key = encoding.lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            return value.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return value.decode("utf-8", errors="replace")


def _find_codex_from_appx():
    command = [
        _windows_powershell(),
        "-NoLogo",
        "-NoProfile",
        "-NonInteractive",
        "-Command",
        _APPX_LOOKUP_SCRIPT,
    ]
    try:
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=_safe_env(),
            shell=False,
            creationflags=_creation_flags(),
            timeout=_APPX_PROBE_TIMEOUT,
            check=False,
        )
    except Exception:
        return None
    if getattr(completed, "returncode", None) != 0:
        return None
    output = _decode_probe_output(getattr(completed, "stdout", ""))
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) != 1:
        return None
    location = lines[0]
    if not os.path.isabs(location):
        return None
    try:
        candidate = Path(location) / "app" / "resources" / "codex.exe"
        if not candidate.is_absolute() or not candidate.is_file():
            return None
    except (OSError, ValueError):
        return None
    return str(candidate)


def _find_codex():
    path = shutil.which(_cli_name())
    if path:
        return path
    if os.name == "nt":
        path = _find_codex_from_appx()
        if path:
            return path
    raise core.ApiError("Install Codex CLI and sign in to ChatGPT first.")


def _decode(value):
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        return value
    return str(value)


def _status_text(completed):
    return (
        _decode(getattr(completed, "stdout", ""))
        + "\n"
        + _decode(getattr(completed, "stderr", ""))
    )


def _failure_error(completed):
    output = _status_text(completed).lower()
    quota_hints = (
        "usage limit",
        "rate limit",
        "rate-limit",
        "quota",
        "too many requests",
        "429",
        "limit reached",
        "limit exceeded",
        "credit",
        "billing",
        "payment required",
        "402",
        "overloaded",
        "Allowance",
        "Quota",
        "Usage limit",
        "No remaining requests",
    )
    login_hints = (
        "login",
        "log in",
        "logged out",
        "not logged",
        "unauthorized",
        "unauthenticated",
        "authentication",
        "auth failed",
        "invalid token",
        "token expired",
        "session expired",
        "401",
        "api key",
        "Sign in",
        "Authentication",
    )
    if any(hint.lower() in output for hint in quota_hints):
        return core.ApiError(
            "Codex Quota or rate limit reached. Nothing saved. Check ChatGPT usage or retry later."
        )
    if any(hint.lower() in output for hint in login_hints):
        return core.ApiError(
            "Codex ChatGPT session missing or expired. Nothing saved. No API fallback. Run codex login."
        )
    return core.ApiError(
        "Codex Execution failed. Nothing saved. Check Codex sign-in, quota or service."
    )


def _require_chatgpt_login(codex_path, workdir, env):
    command = [codex_path, "login", "status"]
    try:
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=str(workdir),
            env=env,
            shell=False,
            creationflags=_creation_flags(),
            timeout=_LOGIN_TIMEOUT,
            check=False,
        )
    except core.ApiError:
        raise
    except subprocess.TimeoutExpired:
        raise core.ApiError(
            "Codex Sign-in check timed out. Nothing saved. Check ChatGPT sign-in."
        ) from None
    except Exception:
        raise core.ApiError(
            "Cannot start Codex CLI. Nothing saved. Check installation and sign-in."
        ) from None

    output = _status_text(completed)
    lowered = output.lower()
    if getattr(completed, "returncode", None) != 0:
        raise core.ApiError(
            "Codex ChatGPT sign-in check failed. Nothing saved. No API fallback. Run codex login."
        )
    if (
        "Logged in using ChatGPT" not in output
        or "api key" in lowered
        or "not logged in" in lowered
    ):
        raise core.ApiError(
            "Codex ChatGPT sign-in required. Nothing saved. No API fallback. Run codex login."
        )


def _build_prompt(system, user):
    return f"{system}\n\n{user}\n"


def _ask_command(codex_path, output_path):
    return [
        codex_path,
        "-a",
        "never",
        "--disable",
        "shell_tool",
        "--disable",
        "apps",
        "--disable",
        "multi_agent",
        "-c",
        'web_search="disabled"',
        "exec",
        "--ignore-user-config",
        "--ephemeral",
        "--skip-git-repo-check",
        "--sandbox",
        "read-only",
        "-o",
        str(output_path),
        "-",
    ]


def _read_result_file(output_path):
    try:
        exists = output_path.is_file()
    except OSError:
        exists = False
    if not exists:
        raise core.ApiError("Codex No final output file. Nothing saved.")
    try:
        raw = output_path.read_text(encoding="utf-8")
    except UnicodeError:
        raise core.ApiError("Codex Invalid UTF-8. Nothing saved.") from None
    except OSError:
        raise core.ApiError("Codex Cannot read final output. Nothing saved.") from None
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    if not raw.strip():
        raise core.ApiError("Codex Invalid JSON. Nothing saved.")
    return raw


def _make_ask(codex_path, workdir, env):
    counter = 0

    def ask(system, user):
        nonlocal counter
        counter += 1
        if not isinstance(system, str) or not isinstance(user, str):
            raise core.ApiError("Codex Invalid input. Nothing saved.")
        output_path = workdir / _OUTPUT_NAME.format(counter)
        try:
            output_path.unlink(missing_ok=True)
        except OSError:
            raise core.ApiError("Codex Temporary output unavailable. Nothing saved.") from None
        command = _ask_command(codex_path, output_path)
        prompt = _build_prompt(system, user)
        try:
            completed = subprocess.run(
                command,
                input=prompt.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=str(workdir),
                env=env,
                shell=False,
                creationflags=_creation_flags(),
                timeout=_ASK_TIMEOUT,
                check=False,
            )
        except core.ApiError:
            raise
        except subprocess.TimeoutExpired:
            raise core.ApiError(
                "Codex Request timed out. No retry. Nothing saved."
            ) from None
        except Exception:
            raise core.ApiError(
                "Codex CLI Cannot run Codex. Nothing saved. Check installation."
            ) from None
        if getattr(completed, "returncode", None) != 0:
            raise _failure_error(completed)
        return _read_result_file(output_path)

    return ask


def codex_generate(jd, resume, rules_path, kind=None, *, calls=1):
    """Generate tailored resume material through the local Codex CLI.

    Input and rules are validated before any CLI probe, and the existing
    pipeline uses the same login and a separate output file for each call.
    """
    resume_draft._validate_inputs(jd, resume)
    resume_draft._validate_kind(kind)
    options = resume_draft.generation_options(kind, calls)
    resume_draft._load_rules(rules_path)

    codex_path = _find_codex()
    env = _safe_env()
    with tempfile.TemporaryDirectory(prefix="codex-provider-") as directory:
        workdir = Path(directory)
        _require_chatgpt_login(codex_path, workdir, env)
        ask = _make_ask(codex_path, workdir, env)
        try:
            return resume_draft.generate(jd, resume, rules_path, ask, **options)
        except core.ApiError:
            raise
        except ValueError as error:
            raise core.ApiError(str(error)) from None
