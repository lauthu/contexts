#!/usr/bin/env python3
"""Run Contexts from its checkout, including through a user-scope skill symlink."""

import os
from pathlib import Path
import shutil
import sys


def main():
    skill = Path(__file__).resolve().parent.parent
    checkout = skill.parent.parent.parent
    if (skill == checkout / ".agents" / "skills" / "contexts-review"
            and (checkout / "contexts" / "review_session.py").is_file()
            and (checkout / "ctx").is_file()):
        os.execv(sys.executable, [sys.executable, str(checkout / "ctx"), "review", *sys.argv[1:]])
    executable = shutil.which("ctx")
    if not executable:
        raise SystemExit("Use the skill from the Contexts checkout or install a version of ctx with 'review'.")
    os.execv(executable, [executable, "review", *sys.argv[1:]])


if __name__ == "__main__":
    main()
