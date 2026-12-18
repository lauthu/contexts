"""Offline distribution check. Run with build, setuptools >= 61 and wheel installed."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import zipfile


REPO = Path(__file__).resolve().parents[1]


def check(tmp):
    # Never copy an existing archive or build in the working tree.
    source = tmp / "source"
    runtime = {p.relative_to(REPO) for p in (REPO / "contexts").glob("*.py")}
    runtime.update(Path("contexts/web_assets") / name
                   for name in ("index.html", "style.css", "app.js", "library.js", "worklog.js"))
    for path in runtime | {Path("pyproject.toml"), Path("README.md")}:
        (source / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / path, source / path)
    private = ("records/example/sessions/one/events.jsonl", ".local/report.json",
               "contexts/personal.md", "contexts/web_assets/private.html")
    for name in private:
        (source / name).parent.mkdir(parents=True, exist_ok=True)
        (source / name).touch()

    env = dict(HOME=str(tmp), PATH=os.environ["PATH"], PIP_NO_INDEX="1",
               PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_NO_CACHE_DIR="1")

    def run(*cmd, capture=False):
        return subprocess.run(cmd, cwd=tmp, env=env, check=True, text=True,
                              stdout=subprocess.PIPE if capture else None).stdout

    run(sys.executable, "-I", "-m", "build", "--no-isolation", source)
    sdist, = (source / "dist").glob("*.tar.gz")
    wheel, = (source / "dist").glob("*.whl")
    with tarfile.open(sdist) as bundle:
        assert not set(private).intersection(name.partition("/")[2] for name in bundle.getnames())
    with zipfile.ZipFile(wheel) as bundle:
        files = {Path(name) for name in bundle.namelist() if ".dist-info/" not in name}
        assert files == runtime, files ^ runtime

    tools = tmp / "venv" / "bin"
    run(sys.executable, "-I", "-m", "venv", tools.parent)
    run(tools / "python", "-I", "-m", "pip", "install", "--no-deps", wheel)
    assert "viewer" in run(tools / "ctx", "--help", capture=True)
    run(tools / "python", "-I", "-c", "from contexts.session_web import read_assets; "
        "assets = read_assets(); "
        "assert set(assets) == {'/', '/style.css', '/app.js', '/library.js', '/worklog.js'}; "
        "assert all(v[1] for v in assets.values())")
    ctx = [tools / "ctx", "--root", tmp / "archive"]
    created = run(*ctx, "new", "package smoke test", capture=True)
    assert created.strip() and run(*ctx, "list", capture=True) == created


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        check(Path(directory))
