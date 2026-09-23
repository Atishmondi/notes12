"""Offline tests for the launchd agent (no network, no launchd, no secrets).

Covers: plist template placeholders/safety, simulated plist generation,
shell syntax via ``bash -n``, and run_bot.sh wrapper behavior.

Never reads ``.env`` values and never writes outside ``tmp_path``.
"""

import plistlib
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_PATH = REPO_ROOT / "scripts" / "com.note124.bot.plist.template"
INSTALL_PATH = REPO_ROOT / "scripts" / "install_launch_agent.sh"
UNINSTALL_PATH = REPO_ROOT / "scripts" / "uninstall_launch_agent.sh"
RUNNER_PATH = REPO_ROOT / "scripts" / "run_bot.sh"

SHELL_SCRIPTS = [INSTALL_PATH, UNINSTALL_PATH, RUNNER_PATH]

SECRET_KEY_PATTERN = re.compile(r"GEMINI_API_KEY|DISCORD_BOT_TOKEN")
SECRET_VALUE_LINE = re.compile(r"^[ \t]*[A-Z][A-Z0-9_]*\s*=\s*[\"']", re.MULTILINE)
SECRET_HINT = re.compile(r"discord|token|secret|password|api[_-]?key", re.IGNORECASE)


def _render_template(tmp_path: Path) -> tuple[dict, Path, Path, Path, str]:
    """Substitute placeholders with tmp dirs; write result under tmp_path only."""
    project_dir = tmp_path / "note124"
    home_dir = tmp_path / "home"
    log_dir = tmp_path / "logs"
    project_dir.mkdir()
    home_dir.mkdir()
    log_dir.mkdir()

    rendered = TEMPLATE_PATH.read_text(encoding="utf-8")
    rendered = rendered.replace("__PROJECT_DIR__", str(project_dir))
    rendered = rendered.replace("__HOME_DIR__", str(home_dir))
    rendered = rendered.replace("__LOG_DIR__", str(log_dir))

    out = tmp_path / "com.note124.bot.plist"
    out.write_text(rendered, encoding="utf-8")
    parsed = plistlib.loads(rendered.encode("utf-8"))
    return parsed, project_dir, home_dir, log_dir, rendered


def test_template_contains_placeholders():
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    assert "__PROJECT_DIR__" in text
    assert "__HOME_DIR__" in text
    assert "__LOG_DIR__" in text


def test_template_has_no_secret_values():
    text = TEMPLATE_PATH.read_text(encoding="utf-8")
    # Specific secret key names must not appear at all (hence never with values).
    assert "GEMINI_API_KEY" not in text
    assert "DISCORD_BOT_TOKEN" not in text
    assert SECRET_KEY_PATTERN.search(text) is None
    # Generic guard: no shell-style `KEY = "value"` assignment lines.
    assert SECRET_VALUE_LINE.search(text) is None
    # Safety net mirroring install script: no secret-indicative material.
    assert SECRET_HINT.search(text) is None


def test_generated_plist_is_valid_with_expected_label(tmp_path):
    parsed, _project, _home, _log, rendered = _render_template(tmp_path)
    assert "__PROJECT_DIR__" not in rendered
    assert "__HOME_DIR__" not in rendered
    assert "__LOG_DIR__" not in rendered
    assert parsed["Label"] == "com.note124.bot"


def test_generated_plist_points_at_project_runner_and_logs(tmp_path):
    parsed, project_dir, _home, log_dir, _rendered = _render_template(tmp_path)
    expected_runner = str(project_dir / "scripts" / "run_bot.sh")
    prog_args = parsed["ProgramArguments"]
    assert isinstance(prog_args, list) and len(prog_args) >= 2
    assert expected_runner in prog_args
    assert any("run_bot.sh" in str(a) for a in prog_args)
    assert all(str(a).startswith(str(project_dir)) or a == "/bin/sh" for a in prog_args)
    assert parsed["WorkingDirectory"] == str(project_dir)
    out_path = parsed["StandardOutPath"]
    err_path = parsed["StandardErrorPath"]
    assert out_path.startswith(str(log_dir))
    assert err_path.startswith(str(log_dir))
    assert out_path != err_path


def test_generated_plist_lifecycle_keys(tmp_path):
    parsed, _project, _home, _log, _rendered = _render_template(tmp_path)
    assert parsed["RunAtLoad"] is True
    keepalive = parsed["KeepAlive"]
    assert keepalive is True or isinstance(keepalive, dict)
    assert "ThrottleInterval" in parsed
    assert isinstance(parsed["ThrottleInterval"], int)
    assert parsed["ThrottleInterval"] >= 10


def test_generated_plist_environment_is_safe(tmp_path):
    parsed, _project, _home, _log, _rendered = _render_template(tmp_path)
    env = parsed["EnvironmentVariables"]
    assert isinstance(env, dict)
    assert "/opt/homebrew/bin" in env.get("PATH", "")
    assert "GEMINI_API_KEY" not in env
    assert "DISCORD_BOT_TOKEN" not in env
    for key in env:
        assert "GEMINI" not in key
        assert "DISCORD" not in key.upper()


@pytest.mark.parametrize("script", SHELL_SCRIPTS, ids=[p.name for p in SHELL_SCRIPTS])
def test_shell_scripts_pass_bash_syntax_check(script):
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("bash not available")
    assert script.is_file(), f"missing script: {script}"
    proc = subprocess.run(
        [bash, "-n", str(script)], capture_output=True, text=True, timeout=30, check=False
    )
    assert proc.returncode == 0, f"{script.name} failed bash -n: {proc.stderr}"


def test_run_bot_still_execs_bot_and_sources_env():
    # Content grep only; never executed, never reads .env values.
    text = RUNNER_PATH.read_text(encoding="utf-8")
    assert "exec" in text
    assert "uv run python -m note124.discord_bot" in text
    assert any(
        "exec" in line and "uv run python -m note124.discord_bot" in line
        for line in text.splitlines()
    )
    assert ".env" in text
    assert re.search(r"(^|\n)\s*(\.|source)\s+[\"']?\./?\.env", text) is not None
