# Agent Setup Prompt

Paste this prompt into your own coding agent (Antigravity, Claude Code, Codex, or T3 Code) to inspect your environment, install only what fits your setup, and verify everything live:

```text
Clone https://github.com/vittoriocompagno/antigravity-kit (or inspect the local checkout) and set it up cleanly on this machine.

Before changing anything, check:
1. Which Antigravity client I use: standalone (`agy` CLI / Antigravity 2.0 / Antigravity IDE under ~/.gemini/) and/or T3 Code under ~/.t3/userdata/.
2. Whether ~/.gemini/config/hooks.json and ~/.gemini/config/GEMINI.md exist.
3. Whether optional caveman-engine (~/.caveman/bin/caveman-engine or in PATH) is installed. Do not require or install caveman unless I ask: output compression automatically stays off when absent.
4. Whether this host runs Linux (`systemd --user`) or macOS (`launchd`).

Then:
- Run the repo test suite first (`python3 -m unittest discover -s tests -t .`).
- Run `./install.sh` (it auto-selects standalone `agy-idle-compact` vs T3 Code `t3-antigravity-idle-compact`, configures systemd on Linux or launchd on macOS, installs `agy-hook`, and appends `Work Efficiently` to `~/.gemini/config/GEMINI.md` if missing; pass `--standalone`, `--no-scheduler`, or `--no-rules` if appropriate).
- If T3 Code is present, verify `t3-antigravity-sync-instances` linked `~/.gemini/config/` into every T3 Antigravity provider instance without overwriting custom files.
- Ask me if I want to customize token thresholds (defaults: 80k idle / 5m, 175k immediate), `AGY_APP_DATA_DIR` (standalone: `antigravity-cli`, `antigravity`, or `antigravity-ide`), or `AGY_HOOK_NOTES_DIR`.
- Verify everything with `./install.sh --status` and run `--dry-run --verbose` on the installed compaction script, then report concisely what was configured and verified.
```
