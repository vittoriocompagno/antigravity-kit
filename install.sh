#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="${HOME}/.local/bin"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
LAUNCHD_DIR="${HOME}/Library/LaunchAgents"
LAUNCHD_LABEL="com.antigravitykit.idle-compact"
LAUNCHD_PLIST="${LAUNCHD_DIR}/${LAUNCHD_LABEL}.plist"
GEMINI_CONFIG="${HOME}/.gemini/config"
HOOKS_FILE="${GEMINI_CONFIG}/hooks.json"
RULES_FILE="${GEMINI_CONFIG}/GEMINI.md"
LEGACY_RULES_FILE="${HOME}/.gemini/GEMINI.md"
T3_USERDATA="${HOME}/.t3/userdata"
OS_NAME="$(uname -s)"

DRY_RUN=0
UNINSTALL=0
STATUS=0
NO_SCHEDULER=0
NO_HOOKS=0
NO_RULES=0
T3_MODE="auto" # auto | standalone | with-t3

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --status|--check) STATUS=1 ;;
    --no-systemd|--no-scheduler) NO_SCHEDULER=1 ;;
    --no-hooks) NO_HOOKS=1 ;;
    --no-rules) NO_RULES=1 ;;
    --standalone|--core-only) T3_MODE="standalone" ;;
    --with-t3) T3_MODE="with-t3" ;;
    -h|--help)
      cat <<'EOF'
Usage: ./install.sh [options]

Options:
  --status        Check installed scripts, hooks, rules, caveman, scheduler, and T3 sync
  --dry-run       Print planned actions without changing files
  --standalone    Install standalone Antigravity backend (agy-idle-compact, no T3)
  --with-t3       Force T3 Code backend (t3-antigravity-idle-compact + instance sync)
  --no-scheduler  Skip systemd (Linux) / launchd (macOS) timer setup (alias: --no-systemd)
  --no-hooks      Skip merging entries into ~/.gemini/config/hooks.json
  --no-rules      Skip appending the Work Efficiently block to ~/.gemini/config/GEMINI.md
  --uninstall     Remove installed scripts, scheduler units, and hook entries
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
  esac
done

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

detect_agy_bin() {
  if [ -n "${AGY_BIN:-}" ]; then
    if [ -x "$AGY_BIN" ]; then
      printf '%s\n' "$AGY_BIN"
      return 0
    fi
    return 1
  fi
  if command -v agy >/dev/null 2>&1; then
    command -v agy
    return 0
  fi
  if [ -x "${HOME}/.local/bin/agy" ]; then
    printf '%s\n' "${HOME}/.local/bin/agy"
    return 0
  fi
  return 1
}

detect_app_data_dir() {
  local gemini_dir="${AGY_GEMINI_DIR:-${HOME}/.gemini}"
  if [ -n "${AGY_APP_DATA_DIR:-}" ]; then
    printf '%s\n' "${gemini_dir}/${AGY_APP_DATA_DIR}"
    return 0
  fi
  local cand
  for cand in antigravity-cli antigravity antigravity-ide; do
    if [ -f "${gemini_dir}/${cand}/conversation_summaries.db" ]; then
      printf '%s\n' "${gemini_dir}/${cand}"
      return 0
    fi
  done
  return 1
}

resolve_rules_file() {
  if [ -e "$RULES_FILE" ] || [ -L "$RULES_FILE" ]; then
    printf '%s\n' "$RULES_FILE"
  elif [ -e "$LEGACY_RULES_FILE" ] || [ -L "$LEGACY_RULES_FILE" ]; then
    printf '%s\n' "$LEGACY_RULES_FILE"
  else
    printf '%s\n' "$RULES_FILE"
  fi
}

if [ "$STATUS" -eq 1 ]; then
  echo "antigravity-kit status (${OS_NAME})"
  echo ""
  echo "Binaries (${BIN_DIR}):"
  for b in agy-hook agy-idle-compact t3-antigravity-idle-compact t3-antigravity-sync-instances; do
    if [ -x "${BIN_DIR}/${b}" ]; then
      echo "  [ok] ${b}"
    else
      echo "  [--] ${b} (not installed)"
    fi
  done

  echo ""
  echo "Hooks (${HOOKS_FILE}):"
  if [ -f "$HOOKS_FILE" ]; then
    python3 - "$HOOKS_FILE" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
try:
    data = json.loads(p.read_text(encoding="utf-8"))
except Exception as exc:
    print(f"  [ERR] invalid JSON: {exc}")
    sys.exit(1)
for k in ("agy-superpowers", "agy-high-context-compact", "t3-high-context-compact"):
    mark = "ok" if k in data else "--"
    print(f"  [{mark}] {k}")
PY
  else
    echo "  [--] hooks.json not found"
  fi

  EFFECTIVE_RULES_FILE="$(resolve_rules_file)"
  echo ""
  echo "Rules (${EFFECTIVE_RULES_FILE}):"
  if [ -f "$EFFECTIVE_RULES_FILE" ] && grep -Eiq '(##[[:space:]]+Work Efficiently|Every turn re-sends the whole conversation)' "$EFFECTIVE_RULES_FILE"; then
    echo "  [ok] Work Efficiently present"
  else
    echo "  [--] Work Efficiently not found"
  fi

  echo ""
  echo "Standalone runtime:"
  if AGY_FOUND="$(detect_agy_bin 2>/dev/null)"; then
    echo "  [ok] agy CLI: ${AGY_FOUND}"
  else
    echo "  [--] agy CLI: not found (standalone scheduler skipped)"
  fi
  if DATA_DIR_FOUND="$(detect_app_data_dir 2>/dev/null)"; then
    if [ -f "${DATA_DIR_FOUND}/conversation_summaries.db" ]; then
      echo "  [ok] data dir: ${DATA_DIR_FOUND} (conversation_summaries.db found)"
    else
      echo "  [--] data dir: ${DATA_DIR_FOUND} (conversation_summaries.db not found)"
    fi
  else
    echo "  [--] data dir: no conversation_summaries.db under ${AGY_GEMINI_DIR:-${HOME}/.gemini}/{antigravity-cli,antigravity,antigravity-ide}"
  fi

  echo ""
  echo "Optional shell compression (caveman-engine):"
  if [ -x "${HOME}/.caveman/bin/caveman-engine" ] || command -v caveman-engine >/dev/null 2>&1; then
    echo "  [ok] caveman-engine detected"
  else
    echo "  [--] not installed (compression stays cleanly off)"
  fi

  echo ""
  echo "Scheduler:"
  if [ "$OS_NAME" = "Darwin" ]; then
    if [ -f "$LAUNCHD_PLIST" ]; then
      loaded="$(launchctl list 2>/dev/null | grep -c "$LAUNCHD_LABEL" || true)"
      echo "  [ok] launchd plist installed (loaded=${loaded})"
    else
      echo "  [--] launchd plist not installed"
    fi
  elif command -v systemctl >/dev/null 2>&1; then
    for unit in t3-antigravity-idle-compact.timer agy-idle-compact.timer; do
      state="$(systemctl --user is-active "$unit" 2>/dev/null || true)"
      if [ "$state" = "active" ]; then
        echo "  [ok] ${unit} (active)"
      elif [ -f "${SYSTEMD_DIR}/${unit}" ]; then
        echo "  [!!] ${unit} (${state:-inactive})"
      fi
    done
  else
    echo "  [--] no systemd/launchd detected"
  fi

  if [ -d "${T3_USERDATA}/providers/antigravity" ]; then
    echo ""
    echo "T3 Code Antigravity instances:"
    python3 - "${T3_USERDATA}/providers/antigravity" "$GEMINI_CONFIG" <<'PY'
import os, pathlib, sys
root = pathlib.Path(sys.argv[1])
gcfg = pathlib.Path(sys.argv[2])
insts = [d for d in sorted(root.iterdir()) if d.is_dir() and (d / "config").is_dir()]
print(f"  found {len(insts)} instance(s)")
for inst in insts:
    missing = []
    for name in ("GEMINI.md", "hooks.json", "mcp_config.json", "skills"):
        if (gcfg / name).exists() and not os.path.lexists(inst / "config" / name):
            missing.append(name)
    if missing:
        print(f"  [!!] {inst.name[:12]} missing: {', '.join(missing)}")
    else:
        print(f"  [ok] {inst.name[:12]} synced")
PY
  fi
  exit 0
fi

if [ "$UNINSTALL" -eq 1 ]; then
  if [ "$NO_SCHEDULER" -eq 0 ]; then
    if [ "$OS_NAME" = "Darwin" ]; then
      if [ -f "$LAUNCHD_PLIST" ]; then
        run launchctl bootout "gui/$(id -u)" "$LAUNCHD_PLIST" 2>/dev/null || true
        run rm -f "$LAUNCHD_PLIST"
      fi
    elif command -v systemctl >/dev/null 2>&1; then
      run systemctl --user disable --now t3-antigravity-idle-compact.timer 2>/dev/null || true
      run systemctl --user disable --now agy-idle-compact.timer 2>/dev/null || true
    fi
  fi
  for f in \
    "${SYSTEMD_DIR}/t3-antigravity-idle-compact.service" \
    "${SYSTEMD_DIR}/t3-antigravity-idle-compact.timer" \
    "${SYSTEMD_DIR}/agy-idle-compact.service" \
    "${SYSTEMD_DIR}/agy-idle-compact.timer" \
    "${BIN_DIR}/agy-hook" \
    "${BIN_DIR}/agy-idle-compact" \
    "${BIN_DIR}/t3-antigravity-idle-compact" \
    "${BIN_DIR}/t3-antigravity-sync-instances"; do
    if [ -e "$f" ] || [ -L "$f" ]; then
      run rm -f "$f"
    fi
  done
  if [ -f "$HOOKS_FILE" ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
      echo "[dry-run] remove antigravity-kit entries from ${HOOKS_FILE}"
    else
      python3 - "$HOOKS_FILE" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
data = json.loads(p.read_text(encoding="utf-8"))
changed = False
for k in ("agy-superpowers", "agy-high-context-compact", "t3-high-context-compact"):
    if k in data:
        del data[k]
        changed = True
if changed:
    p.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"updated {p}")
PY
    fi
  fi
  if [ "$NO_SCHEDULER" -eq 0 ] && [ "$OS_NAME" != "Darwin" ] && command -v systemctl >/dev/null 2>&1; then
    run systemctl --user daemon-reload 2>/dev/null || true
  fi
  echo "Uninstall complete."
  exit 0
fi

WITH_T3=0
if [ "$T3_MODE" = "with-t3" ]; then
  WITH_T3=1
elif [ "$T3_MODE" = "auto" ]; then
  if [ -f "${T3_USERDATA}/statev2.sqlite" ] || [ -d "${T3_USERDATA}/providers/antigravity" ]; then
    WITH_T3=1
  fi
fi

if [ "$WITH_T3" -eq 1 ]; then
  echo "Mode: Antigravity + T3 Code backend"
else
  echo "Mode: Standalone Antigravity backend (native store + agy acp)"
fi

run mkdir -p "$BIN_DIR"
run install -m 0755 "${REPO_DIR}/bin/agy-hook" "${BIN_DIR}/agy-hook"

if [ "$WITH_T3" -eq 1 ]; then
  run install -m 0755 "${REPO_DIR}/bin/t3-antigravity-idle-compact" "${BIN_DIR}/t3-antigravity-idle-compact"
  run install -m 0755 "${REPO_DIR}/bin/t3-antigravity-sync-instances" "${BIN_DIR}/t3-antigravity-sync-instances"
else
  run install -m 0755 "${REPO_DIR}/bin/agy-idle-compact" "${BIN_DIR}/agy-idle-compact"
fi

if [ "$NO_HOOKS" -eq 0 ]; then
  run mkdir -p "$GEMINI_CONFIG"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] merge hooks into ${HOOKS_FILE} (with_t3=${WITH_T3})"
  else
    python3 - "$HOOKS_FILE" "$BIN_DIR" "$WITH_T3" <<'PY'
import json, pathlib, shutil, sys, time

hooks_path = pathlib.Path(sys.argv[1])
bin_dir = pathlib.Path(sys.argv[2])
with_t3 = sys.argv[3] == "1"

if hooks_path.is_file():
    backup = hooks_path.with_name(f"hooks.json.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    shutil.copy2(hooks_path, backup)
    data = json.loads(hooks_path.read_text(encoding="utf-8"))
else:
    data = {}

data["agy-superpowers"] = {
    "SessionStart": [
        {
            "type": "command",
            "command": f"{bin_dir}/agy-hook session-start",
            "timeout": 5,
        }
    ],
    "PreToolUse": [
        {
            "matcher": "run_command",
            "hooks": [
                {
                    "type": "command",
                    "command": f"{bin_dir}/agy-hook pre-tool",
                    "timeout": 5,
                }
            ],
        }
    ],
}

if with_t3:
    data.pop("agy-high-context-compact", None)
    data["t3-high-context-compact"] = {
        "Stop": [
            {
                "type": "command",
                "command": f"{bin_dir}/t3-antigravity-idle-compact --stop-hook",
                "timeout": 5,
            }
        ]
    }
else:
    data.pop("t3-high-context-compact", None)
    data["agy-high-context-compact"] = {
        "Stop": [
            {
                "type": "command",
                "command": f"{bin_dir}/agy-idle-compact --stop-hook",
                "timeout": 5,
            }
        ]
    }

hooks_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
print(f"updated {hooks_path}")
PY
  fi
fi

if [ "$NO_RULES" -eq 0 ]; then
  EFFECTIVE_RULES_FILE="$(resolve_rules_file)"
  run mkdir -p "$(dirname "$EFFECTIVE_RULES_FILE")"
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] ensure Work Efficiently rule is present in ${EFFECTIVE_RULES_FILE}"
  else
    python3 - "$EFFECTIVE_RULES_FILE" "${REPO_DIR}/examples/GEMINI.md" <<'PY'
import pathlib, re, sys

rules_path = pathlib.Path(sys.argv[1])
snippet = pathlib.Path(sys.argv[2]).read_text(encoding="utf-8").strip()
marker_re = re.compile(r"(##\s+Work Efficiently|Every turn re-sends the whole conversation)", re.IGNORECASE)

if rules_path.exists():
    existing = rules_path.read_text(encoding="utf-8")
    if marker_re.search(existing):
        print(f"kept {rules_path} (Work Efficiently already present)")
    else:
        sep = "\n\n" if existing.strip() else ""
        target = rules_path.resolve() if rules_path.is_symlink() else rules_path
        target.write_text(existing.rstrip() + sep + snippet + "\n", encoding="utf-8")
        print(f"appended Work Efficiently to {rules_path}")
else:
    rules_path.write_text(snippet + "\n", encoding="utf-8")
    print(f"created {rules_path}")
PY
  fi
fi

if [ "$NO_SCHEDULER" -eq 0 ]; then
  if [ "$WITH_T3" -eq 0 ] && ! detect_agy_bin >/dev/null 2>&1; then
    echo "[skip] agy CLI not found; skipping standalone idle-compact scheduler (install agy CLI or use --with-t3, then re-run ./install.sh)"
  elif [ "$OS_NAME" = "Darwin" ]; then
    run mkdir -p "$LAUNCHD_DIR" "${HOME}/Library/Logs"
    if [ "$DRY_RUN" -eq 1 ]; then
      echo "[dry-run] render and load launchd agent ${LAUNCHD_PLIST} (with_t3=${WITH_T3})"
    else
      python3 - "${REPO_DIR}/launchd/com.antigravitykit.idle-compact.plist.tmpl" "$LAUNCHD_PLIST" "$LAUNCHD_LABEL" "$BIN_DIR" "$HOME" "$WITH_T3" <<'PY'
import pathlib, sys

tmpl_path, out_path, label, bin_dir, home, with_t3 = sys.argv[1:]
tmpl = pathlib.Path(tmpl_path).read_text(encoding="utf-8")
if with_t3 == "1":
    exec_path = f"{bin_dir}/t3-antigravity-idle-compact"
    envs = [
        ("IDLE_COMPACT_MIN_TOKENS", "150000"),
        ("IDLE_COMPACT_IMMEDIATE_TOKENS", "400000"),
        ("IDLE_COMPACT_MIN_IDLE_SEC", "900"),
    ]
else:
    exec_path = f"{bin_dir}/agy-idle-compact"
    envs = [
        ("AGY_COMPACT_MIN_TOKENS", "150000"),
        ("AGY_COMPACT_IMMEDIATE_TOKENS", "400000"),
        ("AGY_COMPACT_MIN_IDLE_SEC", "900"),
        ("AGY_COMPACT_MAX_IDLE_SEC", "3600"),
    ]

env_xml = "\n".join(
    f"    <key>{k}</key>\n    <string>{v}</string>" for k, v in envs
)
rendered = (
    tmpl.replace("__LABEL__", label)
    .replace("__EXEC_PATH__", exec_path)
    .replace("__HOME__", home)
    .replace("__ENV_ENTRIES__", env_xml)
)
pathlib.Path(out_path).write_text(rendered, encoding="utf-8")
print(f"wrote {out_path}")
PY
      launchctl bootout "gui/$(id -u)" "$LAUNCHD_PLIST" 2>/dev/null || true
      launchctl bootstrap "gui/$(id -u)" "$LAUNCHD_PLIST"
      echo "loaded launchd agent ${LAUNCHD_LABEL}"
    fi
  elif command -v systemctl >/dev/null 2>&1; then
    run mkdir -p "$SYSTEMD_DIR"
    if [ "$WITH_T3" -eq 1 ]; then
      run install -m 0644 "${REPO_DIR}/systemd/t3-antigravity-idle-compact.service" "${SYSTEMD_DIR}/t3-antigravity-idle-compact.service"
      run install -m 0644 "${REPO_DIR}/systemd/t3-antigravity-idle-compact.timer" "${SYSTEMD_DIR}/t3-antigravity-idle-compact.timer"
      run systemctl --user daemon-reload
      run systemctl --user enable --now t3-antigravity-idle-compact.timer
    else
      run install -m 0644 "${REPO_DIR}/systemd/agy-idle-compact.service" "${SYSTEMD_DIR}/agy-idle-compact.service"
      run install -m 0644 "${REPO_DIR}/systemd/agy-idle-compact.timer" "${SYSTEMD_DIR}/agy-idle-compact.timer"
      run systemctl --user daemon-reload
      run systemctl --user enable --now agy-idle-compact.timer
    fi
  fi
fi

if [ "$WITH_T3" -eq 1 ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    "${REPO_DIR}/bin/t3-antigravity-sync-instances" --dry-run
  else
    "${BIN_DIR}/t3-antigravity-sync-instances"
  fi
fi

echo "Install complete. Run './install.sh --status' to verify."
