#!/usr/bin/env python3
"""Build a standalone local Codex/Claude marketplace from the runtime files."""

import argparse
import json
import os
from pathlib import Path
import shutil
import stat


REPO = Path(__file__).resolve().parents[1]
NAME = "contexts-local"
PLUGIN_PATH = "./plugins/contexts"


def _manifest(destination, path, contents):
    file = destination / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(contents, indent=2) + "\n", encoding="utf-8")


def package(destination):
    paths = [Path(".claude-plugin/plugin.json"), Path(".codex-plugin/plugin.json"),
             Path("hooks/hooks.json"), Path("hooks/codex.json"), Path("ctx")]
    paths.extend(sorted(path.relative_to(REPO) for path in (REPO / "contexts").glob("*.py")))
    paths.extend(Path("contexts/web_assets") / name for name in
                 ("index.html", "app.js", "library.js", "worklog.js", "style.css"))
    for path in paths:
        source = REPO / path
        if source.resolve() != source or not stat.S_ISREG(source.lstat().st_mode):
            raise ValueError(f"expected a regular runtime file within the checkout: {path}")

    # Reserve the directory before writing anything. A second invocation must
    # never reuse an existing marketplace or partially replace its contents.
    destination.mkdir(parents=True, exist_ok=False)
    try:
        plugin = destination / "plugins" / "contexts"
        for path in paths:
            target = plugin / path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / path, target)
            target.chmod(0o755 if path == Path("ctx") else 0o644)
        _manifest(destination, ".agents/plugins/marketplace.json", {
            "name": NAME,
            "interface": {"displayName": "Contexts (local)"},
            "plugins": [{
                "name": "contexts",
                "source": {"source": "local", "path": PLUGIN_PATH},
                "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                "category": "Productivity",
            }],
        })
        _manifest(destination, ".claude-plugin/marketplace.json", {
            "name": NAME,
            "owner": {"name": "Contexts"},
            "plugins": [{"name": "contexts", "source": PLUGIN_PATH}],
        })
    except Exception:
        shutil.rmtree(destination)
        raise
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="new marketplace directory")
    options = parser.parse_args()
    try:
        output = package(options.destination.expanduser().absolute())
    except (OSError, ValueError) as exc:
        parser.exit(1, f"package_plugin: {exc}\n")
    print(os.fspath(output))


if __name__ == "__main__":
    main()
