import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ENTRYPOINT = Path(__file__).resolve().parents[2] / "docker" / "entrypoint.sh"
SH = shutil.which("bash") or shutil.which("sh")

pytestmark = pytest.mark.skipif(SH is None, reason="no POSIX shell available")

STUBS = {
    # `id -u` alone is the current user (FAKE_EUID, root by default); `id -u appuser` is the image's appuser.
    "id": 'if [ "$1" = "-u" ] && [ -z "$2" ]; then echo "${FAKE_EUID:-0}"; else echo 1000; fi',
    "ls": "echo seeded",
    "mkdir": "exit 0",
    "usermod": 'echo "usermod $@" >> "$CMDS_FILE"',
    "groupmod": 'echo "groupmod $@" >> "$CMDS_FILE"',
    "gosu": 'echo "gosu $@" >> "$CMDS_FILE"',
    "python": 'echo "python $@" >> "$CMDS_FILE"',
    "chown": 'echo "$@" >> "$CALLS_FILE"; echo "chown $@" >> "$CMDS_FILE"',
}


def _run_entrypoint(tmp_path, env_extra, script=ENTRYPOINT):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in STUBS.items():
        stub = bin_dir / name
        stub.write_text("#!/bin/sh\n" + body + "\n")
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    calls = tmp_path / "chown_calls.txt"
    calls.write_text("")
    cmds = tmp_path / "cmds.txt"
    cmds.write_text("")
    env = {k: v for k, v in os.environ.items() if k not in ("PUID", "PGID", "SKIP_MEDIA_CHOWN")}
    env.update({"PATH": f"{bin_dir.as_posix()}{os.pathsep}{env['PATH']}", "CALLS_FILE": calls.as_posix(), "CMDS_FILE": cmds.as_posix()})
    env.update(env_extra)

    result = subprocess.run([SH, script.as_posix()], env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    recursive = [line for line in calls.read_text().splitlines() if line.startswith("-R")]
    _run_entrypoint.commands = [line for line in cmds.read_text().splitlines() if line.strip()]
    return recursive, result.stdout


def test_default_chowns_media_library(tmp_path):
    recursive, _ = _run_entrypoint(tmp_path, {"PUID": "1000", "PGID": "1000"})
    joined = "\n".join(recursive)
    assert "/app/Video" in joined
    assert "/app/Conf" in joined


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes"])
def test_skip_media_chown_keeps_internal_dirs(tmp_path, value):
    recursive, stdout = _run_entrypoint(tmp_path, {"PUID": "1000", "SKIP_MEDIA_CHOWN": value})
    joined = "\n".join(recursive)
    assert "/app/Video" not in joined
    assert "/app/Conf" in joined and "/app/data" in joined
    assert "skipping recursive chown of /app/Video" in stdout


def test_falsy_value_keeps_default(tmp_path):
    recursive, _ = _run_entrypoint(tmp_path, {"PUID": "1000", "SKIP_MEDIA_CHOWN": "0"})
    assert "/app/Video" in "\n".join(recursive)


def test_no_puid_pgid_no_recursive_chown(tmp_path):
    recursive, _ = _run_entrypoint(tmp_path, {})
    assert recursive == []


def test_root_start_runs_python_through_gosu(tmp_path):
    _run_entrypoint(tmp_path, {})
    commands = _run_entrypoint.commands
    assert any(c.startswith("gosu appuser python GUI/manage.py runserver") for c in commands)
    assert not any(c.startswith("python ") for c in commands)


def test_non_root_start_skips_privileged_steps(tmp_path):
    _, stdout = _run_entrypoint(tmp_path, {"FAKE_EUID": "1000", "PUID": "1001", "PGID": "1001"})
    commands = _run_entrypoint.commands
    assert not any(c.split()[0] in {"gosu", "usermod", "groupmod", "chown"} for c in commands), commands
    assert "python GUI/manage.py migrate --noinput" in commands
    assert commands[-1] == "python GUI/manage.py runserver --noreload 0.0.0.0:8000"
    assert "PUID/PGID are ignored without root" in stdout


def test_telegram_non_root_start_skips_gosu(tmp_path):
    script = ENTRYPOINT.with_name("telegram-entrypoint.sh")
    _run_entrypoint(tmp_path, {"FAKE_EUID": "1000", "PUID": "1001"}, script=script)
    assert _run_entrypoint.commands == ["python docker/telegram_bot/bot.py"]


def test_telegram_root_start_uses_gosu(tmp_path):
    script = ENTRYPOINT.with_name("telegram-entrypoint.sh")
    _run_entrypoint(tmp_path, {}, script=script)
    assert _run_entrypoint.commands[-1] == "gosu appuser python docker/telegram_bot/bot.py"


def _conf_dirs(tmp_path):
    defaults = tmp_path / "defaults"
    (defaults / "themes").mkdir(parents=True)
    (defaults / "config.toml").write_text("default config")
    (defaults / "login.toml").write_text("default login")
    (defaults / "themes" / "x.css").write_text("css")
    conf = tmp_path / "conf"
    (conf / "lost+found").mkdir(parents=True)
    (conf / "config.toml").write_text("user config")
    return defaults, conf, {"VIBRAVID_CONF_DIR": conf.as_posix(), "VIBRAVID_CONF_DEFAULTS": defaults.as_posix()}


def test_seeding_fills_missing_files_despite_lost_found(tmp_path):
    _, conf, env = _conf_dirs(tmp_path)
    _, stdout = _run_entrypoint(tmp_path, {"FAKE_EUID": "1000", **env})
    assert (conf / "config.toml").read_text() == "user config"  # never overwritten
    assert (conf / "login.toml").read_text() == "default login"
    assert (conf / "themes" / "x.css").read_text() == "css"
    assert "seeding" in stdout and "config.toml" not in stdout.split("seeding", 1)[1].split("\n", 1)[0]
    assert not any(c.startswith("chown") for c in _run_entrypoint.commands)


def test_seeding_as_root_chowns_only_new_entries(tmp_path):
    _, conf, env = _conf_dirs(tmp_path)
    _run_entrypoint(tmp_path, env)
    chowned = [c for c in _run_entrypoint.commands if c.startswith("chown -R") and conf.as_posix() in c]
    assert sorted(chowned) == sorted(f"chown -R appuser:appuser {conf.as_posix()}/{n}" for n in ("login.toml", "themes"))
