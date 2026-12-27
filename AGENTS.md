# Workspace Rules

- **Auto git commit:** After completing and verifying edits in this repository, automatically stage and commit the changes with a concise conventional commit message (e.g., `feat: ...`, `fix: ...`, `refactor: ...`). Never push unless explicitly asked.
- **Keep modules small and focused:** Prefer splitting code into cohesive modules under `src/win_computer_use_mcp/win32/`, `src/win_computer_use_mcp/media/`, and `src/win_computer_use_mcp/tools/` rather than growing large monolithic files.
- **Keep plugin in sync:** Whenever `plugin.json` or `skills/` under `plugin/win-computer-use/` change, copy them to `%USERPROFILE%\.gemini\config\plugins\win-computer-use\`. Keep the local venv `command` path in the installed `mcp_config.json` rather than overwriting it with the repo template (`"python"`).
- **Clean commits:** Never commit `.venv/`, `recordings/`, `__pycache__/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, or `*.egg-info/`.
