# Quickstart

Use Python 3.11+ on macOS or Linux. Run `python3 examples/test_inbox.py` from the repository root to try the complete synthetic flow, including a repeated submission.

To process your own inbox, prepare a directory containing `notes/`. Each Markdown file starts with a YAML header with `type: note`, `status: captured`, `description`, `origin` and `updated` (YYYY-MM-DD). `project` is optional. Keep the body and sources in their original language.

Run `python3 core/inbox.py --root path/to/inbox scan`. Read the note by ID with `get N-0001 --body`. Use `suggest`, `approve`, `route`, `start` and `close` for the handoff lifecycle. Use `--help` after an action for its options. On closure, use `--result-url` when the outcome is available at a stable link. The catalogs are regenerated automatically.

Use a single processing host per inbox. A read-only review of each source prepares a suggestion. Explicit owner confirmation creates a dispatch key. An integration should reuse that key on retries to the thread provider.
