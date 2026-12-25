# Workspace Rules

- **Auto git commit:** After completing and verifying edits in this repository, automatically stage and commit the changes with a concise conventional commit message (e.g., `feat: ...`, `fix: ...`, `refactor: ...`). Never push unless explicitly asked.
- **Keep modules small and focused:** Prefer splitting code into cohesive modules under `src/skydive_mcp/win32/`, `src/skydive_mcp/media/`, and `src/skydive_mcp/tools/` rather than growing large monolithic files.
- **Keep plugin in sync:** Whenever files under `plugin/skydive-at-home/` change, copy them to `C:\Users\Kong\.gemini\config\plugins\skydive-at-home\`.
- **Clean commits:** Never commit `.venv/`, `recordings/`, `__pycache__/`, `.pytest_cache/`, or `*.egg-info/`.
