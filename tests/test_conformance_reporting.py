from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
REPORT = "reports/conformance/yini-test-suite.txt"


def git_env() -> dict[str, str]:
    # Prevent an enclosing Git hook from redirecting operations out of tmp_path.
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    return {
        **env,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
    }


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        env=git_env(),
        check=check,
        capture_output=True,
        text=True,
    )


def configure_git(repo: Path) -> None:
    git(repo, "config", "user.name", "Conformance test")
    git(repo, "config", "user.email", "conformance@example.invalid")
    git(repo, "config", "core.autocrlf", "false")


def write_report(repo: Path, text: str) -> None:
    report = repo / REPORT
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(text, encoding="utf-8")


def publish(repo: Path, tested_sha: str) -> subprocess.CompletedProcess[str]:
    if os.name == "nt":
        git_executable = shutil.which("git")
        assert git_executable is not None
        bash = Path(git_executable).resolve().parents[1] / "bin/bash.exe"
        if not bash.is_file():
            pytest.skip("Git for Windows Bash is required for publication tests.")
    else:
        bash_executable = shutil.which("bash")
        if bash_executable is None:
            pytest.skip("Bash is required for publication tests.")
        bash = Path(bash_executable)

    # Execute the actual workflow script with GitHub Actions' Bash error options.
    workflow = (REPO_ROOT / ".github/workflows/yini-test-suite.yml").read_text(
        encoding="utf-8"
    )
    publication = workflow.split("      - name: Commit conformance report\n", 1)[1]
    script = dedent(publication.split("        run: |\n", 1)[1])
    return subprocess.run(
        [str(bash), "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
        cwd=repo,
        env={**git_env(), "GITHUB_SHA": tested_sha},
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.fixture
def publication_repo(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    repo = tmp_path / "checkout with spaces"
    remote.mkdir()
    repo.mkdir()
    git(remote, "init", "--bare", "--initial-branch=main")
    git(repo, "init", "--initial-branch=main")
    configure_git(repo)
    shutil.copyfile(REPO_ROOT / ".gitignore", repo / ".gitignore")
    (repo / "source.txt").write_text("Tested source.\n", encoding="utf-8")
    git(repo, "add", ".gitignore", "source.txt")
    git(repo, "commit", "-m", "Initial source")
    git(repo, "remote", "add", "origin", remote.as_posix())
    git(repo, "push", "-u", "origin", "main")
    return repo, remote


def seed_report(repo: Path) -> None:
    write_report(repo, "Previous report.\n")
    git(repo, "add", "--force", "--", REPORT)
    git(repo, "commit", "-m", "Previous report")
    git(repo, "push", "origin", "main")


def prepare_newer_commit(remote: Path) -> tuple[Path, str]:
    other = remote.parent / "other checkout"
    git(remote.parent, "clone", remote.as_posix(), str(other))
    configure_git(other)
    (other / "source.txt").write_text("Newer source.\n", encoding="utf-8")
    write_report(other, "Newer results must survive.\n")
    git(other, "add", "--force", "--", "source.txt", REPORT)
    git(other, "commit", "-m", "Newer source and report")
    return other, git(other, "rev-parse", "HEAD").stdout.strip()


@pytest.mark.parametrize("exit_code", [0, 7])
def test_runner_captures_both_streams_and_preserves_exit_status(
    tmp_path: Path, exit_code: int
) -> None:
    # 1. Arrange.
    repo = tmp_path / "checkout with spaces"
    tools = repo / "tools"
    tools.mkdir(parents=True)
    git(repo, "init", "--initial-branch=main")
    shutil.copyfile(REPO_ROOT / "tools/run_conformance_tests.py", tools / "run.py")
    if exit_code:
        write_report(repo, "Stale output must be replaced.\n")
    (repo / "yini_test.py").write_text(
        dedent(f"""\
            import os
            import sys
            from pathlib import Path

            assert Path.cwd() == Path(__file__).parent
            assert os.environ['PYTHONUNBUFFERED'] == '1'
            assert os.environ['PYTHONIOENCODING'] == 'utf-8'
            assert sys.argv[1:] == [
                'all', '--all-modes', '--adapter', sys.executable,
                './tools/yini_parser_adapter.py', '--input', '{{input}}',
                '--mode', '{{mode}}',
            ]
            os.write(1, 'Suite stdout: \\u2261\\n'.encode('utf-8'))
            os.write(2, b'Suite stderr.\\n' * 10000)
            os.write(1, b'Final output without newline.')
            raise SystemExit({exit_code})
            """),
        encoding="utf-8",
    )

    # 2. Act.
    completed = subprocess.run(
        [sys.executable, str(tools / "run.py")],
        cwd=tmp_path,
        capture_output=True,
        timeout=30,
    )

    # 3. Assert.
    expected = (
        "Suite stdout: \u2261\n".encode("utf-8")
        + b"Suite stderr.\n" * 10000
        + b"Final output without newline."
    )
    assert completed.returncode == exit_code, completed.stderr
    assert completed.stdout == expected
    assert (repo / REPORT).read_bytes() == expected


@pytest.mark.parametrize("tracked", [False, True])
def test_publication_commits_only_the_report(
    publication_repo: tuple[Path, Path], tracked: bool
) -> None:
    # 1. Arrange.
    repo, remote = publication_repo
    if tracked:
        seed_report(repo)
    tested_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    write_report(repo, "Current results, including any failures.\n")
    ignored = git(repo, "check-ignore", REPORT, check=False)
    assert ignored.returncode == (1 if tracked else 0)
    unrelated = ["notes.txt", "build/generated.txt", "reports/conformance/other.txt"]
    for filename in unrelated:
        path = repo / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("Unrelated staged content.\n", encoding="utf-8")
    git(repo, "add", "--force", "--", *unrelated)

    # 2. Act.
    completed = publish(repo, tested_sha)

    # 3. Assert.
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert git(
        repo, "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"
    ).stdout == (REPORT + "\n")
    assert git(remote, "show", f"main:{REPORT}").stdout == (
        "Current results, including any failures.\n"
    )
    assert git(repo, "rev-parse", "HEAD^").stdout.strip() == tested_sha
    assert (
        git(remote, "rev-parse", "main").stdout == git(repo, "rev-parse", "HEAD").stdout
    )
    assert git(repo, "log", "-1", "--format=%an <%ae>").stdout.strip() == (
        "github-actions[bot] <41898282+github-actions[bot]@users.noreply.github.com>"
    )
    assert tested_sha in git(repo, "log", "-1", "--format=%B").stdout
    assert set(git(repo, "diff", "--cached", "--name-only").stdout.splitlines()) == set(
        unrelated
    )
    write_report(repo, "Later local results.\n")
    assert git(repo, "diff", "--name-only").stdout == REPORT + "\n"


@pytest.mark.parametrize("report_state", ["missing", "empty", "unchanged"])
def test_publication_skips_reports_without_new_content(
    publication_repo: tuple[Path, Path], report_state: str
) -> None:
    # 1. Arrange.
    repo, remote = publication_repo
    if report_state == "unchanged":
        seed_report(repo)
    elif report_state == "empty":
        write_report(repo, "")
    (repo / "notes.txt").write_text("Unrelated.\n", encoding="utf-8")
    git(repo, "add", "notes.txt")
    tested_sha = git(repo, "rev-parse", "HEAD").stdout.strip()

    # 2. Act.
    completed = publish(repo, tested_sha)

    # 3. Assert.
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert git(repo, "rev-parse", "HEAD").stdout.strip() == tested_sha
    assert git(remote, "rev-parse", "main").stdout.strip() == tested_sha
    assert git(repo, "diff", "--cached", "--name-only").stdout == "notes.txt\n"


def test_publication_skips_superseded_source(
    publication_repo: tuple[Path, Path],
) -> None:
    # 1. Arrange.
    repo, remote = publication_repo
    tested_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    write_report(repo, "Outdated results.\n")
    other, newer_sha = prepare_newer_commit(remote)
    git(other, "push", "origin", "main")

    # 2. Act.
    completed = publish(repo, tested_sha)

    # 3. Assert.
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "main has advanced" in completed.stdout
    assert git(repo, "rev-parse", "HEAD").stdout.strip() == tested_sha
    assert git(remote, "rev-parse", "main").stdout.strip() == newer_sha
    assert (
        git(remote, "show", f"main:{REPORT}").stdout == "Newer results must survive.\n"
    )


@pytest.mark.parametrize("hook_name", ["post-commit", "pre-push"])
def test_publication_skips_main_updates_during_publication(
    publication_repo: tuple[Path, Path], hook_name: str
) -> None:
    # 1. Arrange.
    repo, remote = publication_repo
    tested_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    write_report(repo, "Outdated results.\n")
    other, newer_sha = prepare_newer_commit(remote)
    hook = repo / ".git/hooks" / hook_name
    hook.write_text(
        "#!/bin/sh\nunset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE\n"
        f'git -C "{other.as_posix()}" push origin main\n',
        encoding="utf-8",
        newline="\n",
    )
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)

    # 2. Act.
    completed = publish(repo, tested_sha)

    # 3. Assert.
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "main advanced during publication" in completed.stdout
    assert git(remote, "rev-parse", "main").stdout.strip() == newer_sha
    assert (
        git(remote, "show", f"main:{REPORT}").stdout == "Newer results must survive.\n"
    )
    assert git(repo, "rev-parse", "HEAD^").stdout.strip() == tested_sha


def test_publication_keeps_genuine_push_rejections_as_errors(
    publication_repo: tuple[Path, Path],
) -> None:
    # 1. Arrange.
    repo, remote = publication_repo
    tested_sha = git(repo, "rev-parse", "HEAD").stdout.strip()
    write_report(repo, "Current results.\n")
    hook = remote / "hooks/pre-receive"
    hook.write_text(
        '#!/bin/sh\necho "Push denied by branch policy." >&2\nexit 1\n',
        encoding="utf-8",
        newline="\n",
    )
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR)

    # 2. Act.
    completed = publish(repo, tested_sha)

    # 3. Assert.
    assert completed.returncode != 0
    assert "Push denied by branch policy." in completed.stderr
    assert git(remote, "rev-parse", "main").stdout.strip() == tested_sha
