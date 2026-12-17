import shutil
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def deploy_copy(tmp_path):
    shutil.copytree(REPO_ROOT / "deploy_local", tmp_path / "deploy_local")
    (tmp_path / ".env").write_text("LLM_API_KEY=test\n")
    return tmp_path / "deploy_local"


def fake_runtime(tmp_path, *, docker_ps="", busy_ports="", compose_status=0,
                 docker_info_status=0):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    (bin_dir / "docker").write_text("""#!/bin/bash
{
    printf 'ARGS=%s\\n' "$*"
    printf 'PROJECT=%s PORT=%s\\n' \
        "$COMPOSE_PROJECT_NAME" "$HONE_LOCAL_PORT"
} >> "$DOCKER_LOG"
if [ "$1" = info ]; then
    exit "${FAKE_DOCKER_INFO_STATUS:-0}"
fi
if [ "$1" = ps ]; then
    printf '%s' "$FAKE_DOCKER_PS"
    exit 0
fi
if [ "$1" = compose ]; then
    exit "${FAKE_DOCKER_COMPOSE_STATUS:-0}"
fi
exit 0
""")
    (bin_dir / "nc").write_text("""#!/bin/bash
if [ "$BUSY_PORTS" = "*" ]; then
    exit 0
fi
case " $BUSY_PORTS " in
    *" $3 "*) exit 0 ;;
esac
exit 1
""")
    for executable in (bin_dir / "docker", bin_dir / "nc"):
        executable.chmod(0o755)
    for utility in ("dirname", "grep"):
        (bin_dir / utility).symlink_to(shutil.which(utility))
    env = {
        "PATH": str(bin_dir),
        "DOCKER_LOG": str(log),
        "FAKE_DOCKER_PS": docker_ps,
        "BUSY_PORTS": busy_ports,
        "FAKE_DOCKER_COMPOSE_STATUS": str(compose_status),
        "FAKE_DOCKER_INFO_STATUS": str(docker_info_status),
    }
    return env, log


def run_script(directory, script, name, env):
    return subprocess.run(
        [str(directory / script), name], text=True,
        capture_output=True, env=env, check=False)


def test_start_skips_host_and_container_ports(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(
        tmp_path, docker_ps="0.0.0.0:8421->8420/tcp",
        busy_ports="8420")
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode == 0, result.stderr
    assert "http://127.0.0.1:8422/health" in result.stdout
    contents = log.read_text()
    assert "PROJECT=hone-feature PORT=8422" in contents
    assert "up -d --build --wait --wait-timeout 60" in contents


def test_invalid_name_fails_before_docker(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path)
    result = run_script(directory, "start-worktree", "Feature/bad", env)
    assert result.returncode != 0
    assert "lowercase" in result.stderr
    assert not log.exists()


def test_missing_env_fails_before_docker(tmp_path):
    directory = deploy_copy(tmp_path)
    (directory.parent / ".env").unlink()
    env, log = fake_runtime(tmp_path)
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert ".env" in result.stderr
    assert not log.exists()


def test_missing_docker_fails_before_compose(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path)
    (tmp_path / "bin" / "docker").unlink()
    assert shutil.which("docker", path=env["PATH"]) is None
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert "docker" in result.stderr
    assert not log.exists()


def test_unavailable_daemon_fails_before_compose(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path, docker_info_status=1)
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert "not available" in result.stderr
    assert "compose" not in log.read_text()


def test_unhealthy_start_never_reports_success(tmp_path):
    directory = deploy_copy(tmp_path)
    env, _log = fake_runtime(tmp_path, compose_status=1)
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert "healthy at" not in result.stdout
    assert "logs" in result.stderr


def test_exhausted_ports_fail_without_starting_compose(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path, busy_ports="*")
    result = run_script(directory, "start-worktree", "feature", env)
    assert result.returncode != 0
    assert "No available ports" in result.stderr
    assert "compose" not in log.read_text()


def test_stop_uses_same_project_and_preserves_volumes(tmp_path):
    directory = deploy_copy(tmp_path)
    env, log = fake_runtime(tmp_path)
    result = run_script(directory, "stop-worktree", "feature", env)
    assert result.returncode == 0, result.stderr
    contents = log.read_text()
    assert "PROJECT=hone-feature" in contents
    assert " stop" in contents
    assert "down" not in contents
