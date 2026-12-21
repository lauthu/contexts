# Test Contexts

[Contexts](../README.md) · [Archive setup](archive.md)

Run the unit tests from the checkout with `python3 -m unittest discover -s tests -v`.

The optional browser tests require Chrome, Node.js and `playwright-core`. They use temporary archives and mock responses to exercise navigation, filters, pagination, refresh, event links, semantic reviews and narrow screens without calling a model.

```sh
node --test tests/viewer_browser.cjs tests/semantic_browser.cjs tests/worklog_browser.cjs tests/tasks_browser.cjs
```

For an offline packaging check, install `build`, `setuptools>=61` and `wheel` in a development environment and run `python3 -I tests/package_smoke.py`. It builds a source distribution and wheel in a temporary directory, checks their contents and tests the installed CLI and web assets in a fresh virtual environment.

The optional `python3 tests/live_codex.py` test uses a real Codex client, new sessions and random test files. It checks live reads, resuming from a handoff in an empty directory and recovery after `SIGKILL` during a long command or a partial assistant reply. For the latter, it compares displayed and recovered bytes. It leaves results and test sessions in the temporary directory it prints and does not read existing chats.
