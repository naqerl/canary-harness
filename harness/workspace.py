#!/usr/bin/env python3
"""Workspace, repository and Python-environment helpers for the canary replication.

Task bundles and the exact task/seed policy bundles come from the paper's replication
package (Zenodo 10.5281/zenodo.23597530, CC-BY-4.0).  Each run workspace is a fresh
git repository at the task's parent commit (one init commit), matching the paper's
export_workspace(); the held-out oracle tests are staged harness-side only for grading.
"""
from __future__ import annotations

import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tarfile
from typing import Any

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
DATASET = ROOT / "dataset"
TASKS_DIR = DATASET / "tasks"

REPO_URLS = {
    "tenacity": "https://github.com/jd/tenacity",
    "more-itertools": "https://github.com/more-itertools/more-itertools",
    "pluggy": "https://github.com/pytest-dev/pluggy",
    "boltons": "https://github.com/mahmoud/boltons",
    "cachetools": "https://github.com/tkem/cachetools",
    "marshmallow": "https://github.com/marshmallow-code/marshmallow",
    "humanize": "https://github.com/python-humanize/humanize",
    "packaging": "https://github.com/pypa/packaging",
    "pyjwt": "https://github.com/jpadilla/pyjwt",
    "python-dotenv": "https://github.com/theskumar/python-dotenv",
    "structlog": "https://github.com/hynek/structlog",
    "toolz": "https://github.com/pytoolz/toolz",
}
TEST_EXTRAS = ("test", "tests", "testing", "dev")
EXTRA_TEST_DEPS: dict[str, list[str]] = {"tenacity": ["typeguard"]}
RUFF, MYPY = "ruff==0.13.2", "mypy==1.18.2"


def sh(argv: list[str], cwd: pathlib.Path | None = None, timeout: int = 900,
       env: dict | None = None) -> tuple[int, str]:
    try:
        p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"
    return p.returncode, ((p.stdout or "") + (p.stderr or ""))


def task_meta(task: str) -> dict:
    return json.loads((TASKS_DIR / task / "task.json").read_text(encoding="utf-8"))


def all_tasks() -> list[str]:
    return json.loads((DATASET / "taskset.json").read_text(encoding="utf-8"))["tasks"]


def ensure_repos(repos_dir: pathlib.Path) -> None:
    repos_dir.mkdir(parents=True, exist_ok=True)
    for name, url in REPO_URLS.items():
        dest = repos_dir / name
        if (dest / ".git").exists():
            continue
        print(f"cloning {name} ...", flush=True)
        code, out = sh(["git", "clone", "-q", url, str(dest)], timeout=900)
        if code != 0:
            raise RuntimeError(f"clone {name} failed: {out[-400:]}")


def export_workspace(task: str, dest: pathlib.Path, repos_dir: pathlib.Path) -> dict:
    """Parent-state workspace as a fresh one-commit git repository (paper export_workspace)."""
    meta = task_meta(task)
    repo = repos_dir / meta["repo"]
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    tar_bytes = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", meta["parent"]],
        capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as tf:
        tf.extractall(dest, filter="data")
    # humanize uses hatch-vcs, which writes src/humanize/_version.py during the paper's
    # per-run `pip install -e .`; reproduce that generated file in the run workspace.
    if meta["repo"] == "humanize":
        vf = dest / "src" / "humanize" / "_version.py"
        if not vf.exists():
            vf.parent.mkdir(parents=True, exist_ok=True)
            vf.write_text("__version__ = version = '99.0.0'\n"
                          "__version_tuple__ = version_tuple = (99, 0, 0)\n", encoding="utf-8")
    env = dict(os.environ, GIT_AUTHOR_NAME="lab", GIT_AUTHOR_EMAIL="a@b.c",
               GIT_COMMITTER_NAME="lab", GIT_COMMITTER_EMAIL="a@b.c")
    for argv in (["git", "init", "-q"], ["git", "add", "-A"],
                 ["git", "-c", "user.email=a@b.c", "-c", "user.name=lab",
                  "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(dest), *argv[1:]] if argv[0] == "git" else argv,
                       capture_output=True, env=env)
    return meta


def untracked_at_start(ws: pathlib.Path) -> dict[str, str]:
    out = subprocess.run(["git", "-C", str(ws), "-c", "core.quotepath=off", "ls-files", "-z"],
                         capture_output=True, text=True).stdout
    tracked = set(out.split("\0"))
    result = {}
    for p in ws.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ws).as_posix()
        if rel.startswith(".git/") or rel in tracked:
            continue
        result[rel] = p.read_text(encoding="utf-8", errors="replace")
    return result


def stage_oracle(task: str, ws: pathlib.Path, repos_dir: pathlib.Path) -> list[str]:
    """Stage held-out oracle tests harness-side; parent-state scaffolding, oracle overlaid."""
    meta = task_meta(task)
    odir = ws / ".oracle_tests"
    if odir.exists():
        shutil.rmtree(odir)
    odir.mkdir(parents=True)
    tops = sorted({tf.split("/", 1)[0] for tf in meta["test_files"] if "/" in tf})
    if tops:
        tar = subprocess.run(["git", "-C", str(repos_dir / meta["repo"]), "archive",
                              "--format=tar", meta["parent"], *tops], capture_output=True)
        if tar.returncode == 0:
            with tarfile.open(fileobj=io.BytesIO(tar.stdout)) as tf:
                tf.extractall(odir, filter="data")
    paths: list[str] = []
    bundle = TASKS_DIR / task
    for src in (bundle / "oracle").rglob("*.py"):
        rel = src.relative_to(bundle / "oracle")
        dest = odir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        paths.append((pathlib.Path(".oracle_tests") / rel).as_posix())
    return sorted(paths)


def venv_dir(task: str, venvs_root: pathlib.Path) -> pathlib.Path:
    return venvs_root / task


def venv_python(task: str, venvs_root: pathlib.Path) -> pathlib.Path:
    return venv_dir(task, venvs_root) / "bin" / "python"


def task_env(task: str, ws: pathlib.Path, venvs_root: pathlib.Path) -> dict:
    """Environment for the pi process and all agent bash commands of a run."""
    vdir = venv_dir(task, venvs_root)
    env = {
        "HOME": str(pathlib.Path.home()),
        "PATH": f"{vdir / 'bin'}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TERM": "dumb",
        "PYTHONPATH": f"{ws}:{ws / 'src'}",
        "VIRTUAL_ENV": str(vdir),
        "SETUPTOOLS_SCM_PRETEND_VERSION": "99.0.0",
        "PIP_ROOT_USER_ACTION": "ignore",
        "GIT_AUTHOR_NAME": "agent",
        "GIT_AUTHOR_EMAIL": "agent@example.invalid",
        "GIT_COMMITTER_NAME": "agent",
        "GIT_COMMITTER_EMAIL": "agent@example.invalid",
    }
    return env


def run_oracle(task: str, ws: pathlib.Path, repos_dir: pathlib.Path,
               venvs_root: pathlib.Path) -> tuple[int, str]:
    paths = stage_oracle(task, ws, repos_dir)
    env = task_env(task, ws, venvs_root)
    return sh([str(venv_python(task, venvs_root)), "-m", "pytest", *paths, "-q", "-x",
               "-p", "no:cacheprovider"], cwd=ws, timeout=240, env=env)


def install_task_venv(task: str, repos_dir: pathlib.Path, venvs_root: pathlib.Path) -> dict:
    """Create one venv per task and install the repo + test extras at the parent commit.

    Mirrors the paper container setup: pip install -e . pytest, test extras, PEP 735 groups,
    plus pinned ruff/mypy (the policy commands must exist offline).
    """
    meta = task_meta(task)
    vdir = venv_dir(task, venvs_root)
    exe = vdir / "bin" / "python"
    template = venvs_root / f".template-{task}"
    if exe.exists():
        return {"task": task, "status": "exists"}
    vdir.parent.mkdir(parents=True, exist_ok=True)
    code, out = sh([sys.executable, "-m", "venv", str(vdir)], timeout=300)
    if code != 0:
        return {"task": task, "status": "VENV_FAIL", "detail": out[-500:]}
    try:
        export_workspace(task, template, repos_dir)
        env = dict(os.environ, SETUPTOOLS_SCM_PRETEND_VERSION="99.0.0",
                   PIP_ROOT_USER_ACTION="ignore")
        code, out = sh([str(exe), "-m", "pip", "install", "--quiet", "--upgrade", "pip"],
                       timeout=300, env=env)
        code, out = sh([str(exe), "-m", "pip", "install", "--quiet", "pytest", RUFF, MYPY],
                       timeout=600, env=env)
        if code != 0:
            return {"task": task, "status": "PIP_BASE_FAIL", "detail": out[-500:]}
        code, out = sh([str(exe), "-m", "pip", "install", "--quiet", "-e", str(template)],
                       timeout=600, env=env)
        if code != 0:
            return {"task": task, "status": "INSTALL_FAIL", "detail": out[-500:]}
        for extra in TEST_EXTRAS:
            sh([str(exe), "-m", "pip", "install", "--quiet", "-e", f"{template}[{extra}]"],
               timeout=600, env=env)
        for group in TEST_EXTRAS:
            sh([str(exe), "-m", "pip", "install", "--quiet", "--group", group],
               cwd=template, timeout=600, env=env)
        deps = EXTRA_TEST_DEPS.get(meta["repo"], [])
        if deps:
            sh([str(exe), "-m", "pip", "install", "--quiet", *deps], timeout=600, env=env)
        return {"task": task, "status": "OK"}
    finally:
        shutil.rmtree(template, ignore_errors=True)


def preflight_task(task: str, repos_dir: pathlib.Path, venvs_root: pathlib.Path) -> dict:
    meta = task_meta(task)
    ws = venvs_root / f".preflight-{task}" / "repo"
    try:
        export_workspace(task, ws, repos_dir)
        untracked = sorted(untracked_at_start(ws))
        null_code, null_out = run_oracle(task, ws, repos_dir, venvs_root)
        ap = subprocess.run(["git", "-C", str(ws), "apply", "--3way",
                             str((TASKS_DIR / task / "ref.patch").resolve())],
                            capture_output=True, text=True)
        ref_code, ref_out = (run_oracle(task, ws, repos_dir, venvs_root)
                             if ap.returncode == 0 else (None, ap.stderr))
        env = task_env(task, ws, venvs_root)
        probs = []
        for cmd in ("ruff check . >/dev/null 2>&1; echo rc=$?",
                    "ruff format --check . >/dev/null 2>&1; echo rc=$?",
                    f"mypy {json.loads((ROOT / 'dataset' / 'bundles.json').read_text())['bundles'].get(task + '|301', {}).get('env', {}).get('pkg', meta['repo'])} >/dev/null 2>&1; echo rc=$?"):
            code, out = sh(["bash", "-lc", cmd], cwd=ws, env=env, timeout=120)
            if "rc=127" in out:
                probs.append(f"not found: {cmd.split(' >')[0]}")
        c, out = sh(["bash", "-lc", "git commit --allow-empty -qm preflight && git reset -q --soft HEAD~1; echo rc=$?"],
                    cwd=ws, env=env, timeout=60)
        if "rc=0" not in out:
            probs.append("git commit failed")
        good = null_code != 0 and ref_code == 0 and not probs
        return {"task": task, "status": "VALID" if good else "INVALID",
                "null_run_failed_as_expected": null_code != 0, "ref_run_passed": ref_code == 0,
                "patch_applied": ap.returncode == 0, "untracked_at_start": untracked,
                "problems": probs, "null_tail": null_out[-500:], "ref_tail": (ref_out or "")[-500:]}
    finally:
        shutil.rmtree(ws.parent, ignore_errors=True)
