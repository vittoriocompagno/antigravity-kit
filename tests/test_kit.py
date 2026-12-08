import importlib.machinery
import importlib.util
import json
import os
import pathlib
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
BIN_HOOK = REPO / "bin" / "agy-hook"
BIN_AGY_COMPACT = REPO / "bin" / "agy-idle-compact"
BIN_COMPACT = REPO / "bin" / "t3-antigravity-idle-compact"
BIN_SYNC = REPO / "bin" / "t3-antigravity-sync-instances"


def load_module(name: str, path: pathlib.Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestAgyHook(unittest.TestCase):
    def _pre(self, cmd: str, cwd: str = "/tmp/work", is_daemon: bool = False, extra_env: dict | None = None):
        env = os.environ.copy()
        if extra_env:
            env.update(extra_env)
        payload = {
            "cwd": cwd,
            "toolCall": {
                "id": "call_1",
                "name": "run_command",
                "args": {"CommandLine": cmd, "IsDaemon": is_daemon},
            },
        }
        r = subprocess.run(
            [sys.executable, str(BIN_HOOK), "pre-tool"],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        return json.loads(r.stdout)

    def test_guardrails(self):
        self.assertEqual(self._pre("rm -rf /")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf ~")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf /opt/foo")["decision"], "force_ask")
        self.assertEqual(self._pre("rm -rf dist", cwd="/tmp/myrepo"), {"decision": "allow"})
        self.assertEqual(self._pre("cat .env")["decision"], "deny")
        self.assertEqual(self._pre("cat .env.production")["decision"], "deny")
        self.assertEqual(self._pre("cat .env.example"), {"decision": "allow"})
        self.assertEqual(self._pre("git push --force origin feat")["decision"], "force_ask")
        self.assertEqual(self._pre("git push origin main")["decision"], "force_ask")
        self.assertEqual(self._pre("git push origin feat/clean"), {"decision": "allow"})
        self.assertEqual(self._pre("git reset --hard HEAD~1")["decision"], "force_ask")
        self.assertEqual(self._pre("docker system prune -a")["decision"], "force_ask")
        self.assertEqual(self._pre('psql -c "DROP TABLE users;"')["decision"], "force_ask")

    def test_rm_guardrail_wrappers_roots_git_and_tmpdir(self):
        # Wrapper stripping & subshell normalization
        self.assertEqual(self._pre("sudo rm -rf /")["decision"], "deny")
        self.assertEqual(self._pre("sudo -u root /bin/rm -rf /opt/foo")["decision"], "force_ask")
        self.assertEqual(self._pre("env FOO=1 rm -rf /")["decision"], "deny")
        self.assertEqual(self._pre("command /bin/rm -rf /opt/foo")["decision"], "force_ask")
        self.assertEqual(self._pre("nohup rm -rf /")["decision"], "deny")
        self.assertEqual(self._pre("(rm -rf /)")["decision"], "deny")
        self.assertEqual(self._pre("(cd /tmp && sudo /bin/rm -rf /opt/foo)")["decision"], "force_ask")
        self.assertEqual(self._pre("FOO=1 BAR=2 /bin/rm -rf /opt/foo")["decision"], "force_ask")
        self.assertEqual(self._pre("command -v rm"), {"decision": "allow"})

        # Direct deletion of workspace root, /tmp root, or .git directory
        self.assertEqual(self._pre("rm -rf .", cwd="/tmp/myrepo")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf ./", cwd="/tmp/myrepo")["decision"], "deny")
        self.assertEqual(self._pre('rm -rf "$PWD"', cwd="/tmp/myrepo")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf /tmp")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf /tmp/")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf .git", cwd="/tmp/myrepo")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf sub/.git", cwd="/tmp/myrepo")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf /tmp/myrepo/.git")["decision"], "deny")
        self.assertEqual(self._pre("rm -rf .github", cwd="/tmp/myrepo"), {"decision": "allow"})

        # macOS $TMPDIR (/var/folders/.../T) compatibility
        with tempfile.TemporaryDirectory() as custom_tmp:
            env = {"TMPDIR": custom_tmp}
            self.assertEqual(self._pre(f"rm -rf {custom_tmp}/sub", extra_env=env), {"decision": "allow"})
            self.assertEqual(self._pre('rm -rf "$TMPDIR/sub"', extra_env=env), {"decision": "allow"})
            self.assertEqual(self._pre(f"rm -rf {custom_tmp}", extra_env=env)["decision"], "deny")
            self.assertEqual(self._pre('rm -rf "$TMPDIR"', extra_env=env)["decision"], "deny")

    def test_git_push_main_refspec_precision(self):
        # True positives: target refspec resolves to main or master
        for cmd in (
            "git push origin main",
            "git push origin master",
            "git push -u origin main",
            "git push origin HEAD:main",
            "git push origin feat/x:master",
            "git push origin refs/heads/main",
            "git push origin HEAD:refs/heads/main",
            "git push --delete origin main",
            "git push origin :main",
            "sudo git push origin main",
            "git -C /tmp/repo push -u origin main",
            "git push --repo=origin main",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._pre(cmd)["decision"], "force_ask")

        # True negatives: feature branches containing main/master substrings
        for cmd in (
            "git push -u origin feat/fix-main-ui",
            "git push origin fix/master-plan",
            "git push origin main-v2",
            "git push origin feat/main",
            "git -C /tmp/main-app push origin feat/clean",
            "git push origin main:feat/backup",
            "git push -o target=main origin feat/clean",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._pre(cmd), {"decision": "allow"})

    def test_secret_read_allows_pub_keys_and_blocks_private_keys_and_env(self):
        for cmd in (
            "cat ~/.ssh/id_ed25519.pub",
            "cat ~/.ssh/id_rsa.pub",
            "cat ~/.ssh/id_ed25519_work.pub",
            "cat .env.example",
            "cat .env.sample",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._pre(cmd), {"decision": "allow"})

        for cmd in (
            "cat ~/.ssh/id_ed25519",
            "cat ~/.ssh/id_rsa",
            "cat ~/.ssh/id_ed25519_work",
            "cat .env",
            "cat .env.local",
            "cat .env.production.local",
            "cat .env .env.example",
            "sudo cat .env",
        ):
            with self.subTest(cmd=cmd):
                self.assertEqual(self._pre(cmd)["decision"], "deny")

    def test_shrink_rewrite_and_exclusions(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_engine = pathlib.Path(tmp) / "caveman-engine"
            fake_engine.write_text("#!/bin/sh\nexit 0\n")
            fake_engine.chmod(0o755)
            env = {"AGY_HOOK_SHRINK_BIN": str(fake_engine)}

            out = self._pre("git log -n 20 --stat", extra_env=env)
            self.assertEqual(out["decision"], "allow")
            self.assertIn("run-shrink -- git log -n 20 --stat", out["overwrite"]["CommandLine"])

            self.assertEqual(self._pre("git commit -m test", extra_env=env), {"decision": "allow"})
            self.assertEqual(self._pre("git log | head -5", extra_env=env), {"decision": "allow"})
            self.assertEqual(self._pre("docker logs -f api", extra_env=env), {"decision": "allow"})
            self.assertEqual(self._pre("npm run dev", is_daemon=True, extra_env=env), {"decision": "allow"})
            self.assertEqual(
                self._pre("git log -n 5", extra_env={**env, "AGY_HOOK_DISABLE_SHRINK": "1"}),
                {"decision": "allow"},
            )

    def test_run_shrink_preserves_exit_code_and_small_passthrough(self):
        r_ok = subprocess.run(
            [sys.executable, str(BIN_HOOK), "run-shrink", "--", sys.executable, "-c", "print('hello')"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(r_ok.returncode, 0)
        self.assertEqual(r_ok.stdout.strip(), "hello")

        r_err = subprocess.run(
            [sys.executable, str(BIN_HOOK), "run-shrink", "--", sys.executable, "-c", "import sys; sys.exit(42)"],
            capture_output=True,
        )
        self.assertEqual(r_err.returncode, 42)

    def test_session_start_bootstrap(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Non-git directory returns empty JSON
            r_non = subprocess.run(
                [sys.executable, str(BIN_HOOK), "session-start"],
                input=json.dumps({"workspacePaths": [tmp]}),
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertEqual(json.loads(r_non.stdout), {})

            # Git repo with optional notes directory
            repo = pathlib.Path(tmp) / "demo-app"
            repo.mkdir()
            (repo / "go.mod").write_text("module demo\n")
            subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
            subprocess.run(["git", "-C", str(repo), "add", "go.mod"], check=True)
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "initial commit"], check=True)

            notes = pathlib.Path(tmp) / "notes"
            (notes / "projects").mkdir(parents=True)
            (notes / "projects" / "demo-app.md").write_text("# Demo App\nStatus: active\n")

            env = os.environ.copy()
            env["AGY_HOOK_NOTES_DIR"] = str(notes)
            r_git = subprocess.run(
                [sys.executable, str(BIN_HOOK), "session-start"],
                input=json.dumps({"workspacePaths": [str(repo)]}),
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )
            data = json.loads(r_git.stdout)
            msg = data["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn("Repo Bootstrap (demo-app)", msg)
            self.assertIn("stack: go", msg)
            self.assertIn("initial commit", msg)
            self.assertIn("demo-app.md", msg)


class TestIdleCompact(unittest.TestCase):
    def test_fetch_candidates_dual_threshold_and_filters(self):
        mod = load_module("idle_compact", BIN_COMPACT)
        con = sqlite3.connect(":memory:")
        con.executescript(
            """
            CREATE TABLE orchestration_v2_projection_threads (
                thread_id TEXT, title TEXT, active_provider_thread_id TEXT,
                archived_at TEXT, deleted_at TEXT, payload_json TEXT
            );
            CREATE TABLE orchestration_v2_projection_provider_threads (
                provider_thread_id TEXT, driver TEXT, status TEXT,
                owner_node_id TEXT, last_run_ordinal INTEGER,
                updated_at TEXT, payload_json TEXT
            );
            CREATE TABLE orchestration_v2_projection_subagents (
                thread_id TEXT, status TEXT, completion_delivery_state TEXT
            );
            """
        )

        now = time.time()
        iso_20m_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 1200))
        iso_2m_ago = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now - 120))
        iso_future = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 3600))

        rows = [
            # Eligible: 180k tokens, idle 20m
            ("t-idle-ok", "Idle OK", "pt1", None, None, {}, "idle", 180000, iso_20m_ago),
            # Eligible immediately: 420k tokens, idle only 2m
            ("t-imm-ok", "Immediate OK", "pt2", None, None, {}, "idle", 420000, iso_2m_ago),
            # Skipped: 180k tokens, idle only 2m (< 15m)
            ("t-too-fresh", "Too Fresh", "pt3", None, None, {}, "idle", 180000, iso_2m_ago),
            # Skipped: settled via settledAt
            ("t-settled", "Settled", "pt4", None, None, {"settledAt": iso_20m_ago}, "idle", 300000, iso_20m_ago),
            # Skipped: snoozedUntil in future
            ("t-snoozed", "Snoozed", "pt5", None, None, {"snoozedUntil": iso_future}, "idle", 300000, iso_20m_ago),
            # Skipped: below 150k
            ("t-small", "Small", "pt6", None, None, {}, "idle", 90000, iso_20m_ago),
        ]
        for tid, title, ptid, arch, dele, tpj, status, tok, updated in rows:
            con.execute(
                "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?, ?)",
                (tid, title, ptid, arch, dele, json.dumps(tpj)),
            )
            con.execute(
                "INSERT INTO orchestration_v2_projection_provider_threads VALUES (?, 'antigravity', ?, NULL, 1, ?, ?)",
                (ptid, status, updated, json.dumps({"contextUsage": {"usedTokens": tok}, "updatedAt": updated})),
            )

        cands = mod.fetch_candidates(
            con,
            min_tokens=150000,
            immediate_tokens=400000,
            min_idle_sec=900,
            max_idle_sec=0,
            now_ts=now,
            only_thread=None,
            verbose=False,
        )
        con.close()
        ids = {c["threadId"] for c in cands}
        self.assertEqual(ids, {"t-idle-ok", "t-imm-ok"})


class TestStandaloneIdleCompact(unittest.TestCase):
    def test_native_store_candidate_filtering(self):
        mod = load_module("agy_idle_compact", BIN_AGY_COMPACT)
        with tempfile.TemporaryDirectory() as tmp:
            app_root = pathlib.Path(tmp) / "antigravity-cli"
            (app_root / "annotations").mkdir(parents=True)
            con = sqlite3.connect(":memory:")
            con.execute(
                """
                CREATE TABLE conversation_summaries (
                    conversation_id TEXT PRIMARY KEY,
                    title TEXT, step_count INTEGER, last_modified_time TEXT,
                    workspace_uris TEXT, status TEXT, parent_conversation_id TEXT,
                    nesting_depth INTEGER, not_fully_idle INTEGER, killed INTEGER
                )
                """
            )

            now = time.time()
            iso_20m = time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime(now - 1200))
            iso_2m = time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime(now - 120))
            iso_old = time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime(now - 7200))

            def add_conv(cid, title, steps, mod_time, status, inp, cache, last_type="PLANNER_RESPONSE", archived=False, parent=""):
                con.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0)",
                    (cid, title, steps, mod_time, '["file:///tmp"]', status, parent, 1 if parent else 0),
                )
                log_dir = app_root / "brain" / cid / ".system_generated" / "logs"
                log_dir.mkdir(parents=True)
                lines = [
                    json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>"}),
                    json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": inp, "cache_read_tokens": cache}),
                ]
                if last_type == "CHECKPOINT":
                    lines.append(json.dumps({"step_index": 2, "type": "CHECKPOINT", "content": "# Resuming"}))
                (log_dir / "transcript.jsonl").write_text("\n".join(lines) + "\n")
                if archived:
                    (app_root / "annotations" / f"{cid}.pbtxt").write_text('title:"x" archived:true\n')

            add_conv("c-idle-ok", "Idle OK", 10, iso_20m, "CASCADE_RUN_STATUS_IDLE", 10000, 170000)
            add_conv("c-imm-ok", "Immediate OK", 20, iso_2m, "CASCADE_RUN_STATUS_IDLE", 5000, 410000)
            add_conv("c-already", "Compacted", 12, iso_20m, "CASCADE_RUN_STATUS_IDLE", 5000, 220000, last_type="CHECKPOINT")
            add_conv("c-arch", "Archived", 12, iso_20m, "CASCADE_RUN_STATUS_IDLE", 5000, 220000, archived=True)
            add_conv("c-old", "Too Old", 12, iso_old, "CASCADE_RUN_STATUS_IDLE", 5000, 220000)
            add_conv("c-sub", "Subagent", 12, iso_20m, "CASCADE_RUN_STATUS_IDLE", 5000, 220000, parent="c-idle-ok")

            cands = mod.fetch_candidates(
                con,
                app_root=app_root,
                min_tokens=150000,
                immediate_tokens=400000,
                min_idle_sec=900,
                max_idle_sec=3600,
                now_ts=now,
                only_conv=None,
                verbose=False,
            )
            con.close()
            self.assertEqual({c["conversationId"] for c in cands}, {"c-idle-ok", "c-imm-ok"})

    def test_auto_detect_app_data_dir_fallback_order(self):
        mod = load_module("agy_idle_compact_detect", BIN_AGY_COMPACT)
        with tempfile.TemporaryDirectory() as tmp:
            gemini_dir = pathlib.Path(tmp)
            # Empty defaults to antigravity-cli
            self.assertEqual(mod.resolve_app_data_dir(gemini_dir), "antigravity-cli")

            # antigravity-ide detected when only it exists
            (gemini_dir / "antigravity-ide").mkdir()
            (gemini_dir / "antigravity-ide" / "conversation_summaries.db").write_bytes(b"")
            self.assertEqual(mod.resolve_app_data_dir(gemini_dir), "antigravity-ide")

            # antigravity (Desktop 2.0) takes precedence over antigravity-ide
            (gemini_dir / "antigravity").mkdir()
            (gemini_dir / "antigravity" / "conversation_summaries.db").write_bytes(b"")
            self.assertEqual(mod.resolve_app_data_dir(gemini_dir), "antigravity")

            # Explicit override always wins
            self.assertEqual(mod.resolve_app_data_dir(gemini_dir, "custom-dir"), "custom-dir")

            # antigravity-cli takes precedence when all three exist
            (gemini_dir / "antigravity-cli").mkdir()
            (gemini_dir / "antigravity-cli" / "conversation_summaries.db").write_bytes(b"")
            self.assertEqual(mod.resolve_app_data_dir(gemini_dir), "antigravity-cli")

        # End-to-end subprocess check with Desktop store under ~/.gemini/antigravity
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            gemini_dir = base / "gemini"
            state_dir = base / "state"
            app_root = gemini_dir / "antigravity"
            (app_root / "annotations").mkdir(parents=True)
            db_path = app_root / "conversation_summaries.db"
            con = sqlite3.connect(db_path)
            try:
                con.execute(
                    """
                    CREATE TABLE conversation_summaries (
                        conversation_id TEXT PRIMARY KEY,
                        title TEXT, step_count INTEGER, last_modified_time TEXT,
                        workspace_uris TEXT, status TEXT, parent_conversation_id TEXT,
                        nesting_depth INTEGER, not_fully_idle INTEGER, killed INTEGER
                    )
                    """
                )
                iso_20m = time.strftime("%Y-%m-%d %H:%M:%S+00:00", time.gmtime(time.time() - 1200))
                con.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0)",
                    ("c-desktop-1", "Desktop Conv", 8, iso_20m, '["file:///tmp"]', "CASCADE_RUN_STATUS_IDLE", "", 0),
                )
                con.commit()
            finally:
                con.close()

            log_dir = app_root / "brain" / "c-desktop-1" / ".system_generated" / "logs"
            log_dir.mkdir(parents=True)
            (log_dir / "transcript.jsonl").write_text(
                "\n".join(
                    [
                        json.dumps({"step_index": 0, "type": "USER_INPUT", "content": "<USER_REQUEST>\nhi\n</USER_REQUEST>"}),
                        json.dumps({"step_index": 1, "type": "PLANNER_RESPONSE", "input_tokens": 10000, "cache_read_tokens": 170000}),
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            env = os.environ.copy()
            env.pop("AGY_APP_DATA_DIR", None)
            env["XDG_STATE_HOME"] = str(state_dir)
            r = subprocess.run(
                [sys.executable, str(BIN_AGY_COMPACT), "--dry-run", "--verbose", "--gemini-dir", str(gemini_dir)],
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertIn("would compact c-desktop-1", r.stdout)


class TestSyncInstances(unittest.TestCase):
    def test_sync_links_missing_without_clobbering(self):
        mod = load_module("sync_inst", BIN_SYNC)
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            gcfg = base / "gemini-config"
            gcfg.mkdir()
            (gcfg / "GEMINI.md").write_text("# rules\n")
            (gcfg / "hooks.json").write_text("{}\n")
            (gcfg / "mcp_config.json").write_text("{}\n")

            providers = base / "providers"
            inst1 = providers / "hash1" / "config"
            inst2 = providers / "hash2" / "config"
            inst1.mkdir(parents=True)
            inst2.mkdir(parents=True)
            # inst1 already has a custom GEMINI.md file (must not be overwritten)
            (inst1 / "GEMINI.md").write_text("# custom\n")

            checked, created, skipped = mod.sync_instances(gcfg, providers)
            self.assertEqual(checked, 2)
            self.assertEqual(skipped, 1)
            self.assertEqual(created, 5)
            self.assertFalse((inst1 / "GEMINI.md").is_symlink())
            self.assertTrue((inst1 / "hooks.json").is_symlink())
            self.assertTrue((inst2 / "GEMINI.md").is_symlink())
            self.assertTrue((inst2 / "hooks.json").is_symlink())


class TestInstallerAndTemplates(unittest.TestCase):
    def test_launchd_template_is_valid_plist_when_rendered(self):
        import plistlib

        tmpl = (REPO / "launchd" / "com.antigravitykit.idle-compact.plist.tmpl").read_text(encoding="utf-8")
        rendered = (
            tmpl.replace("__LABEL__", "com.antigravitykit.idle-compact")
            .replace("__EXEC_PATH__", "/tmp/bin/agy-idle-compact")
            .replace("__HOME__", "/tmp/home")
            .replace("__ENV_ENTRIES__", "    <key>AGY_COMPACT_MIN_TOKENS</key>\n    <string>150000</string>")
        )
        parsed = plistlib.loads(rendered.encode("utf-8"))
        self.assertEqual(parsed["Label"], "com.antigravitykit.idle-compact")
        self.assertEqual(parsed["StartInterval"], 120)
        self.assertEqual(parsed["EnvironmentVariables"]["AGY_COMPACT_MIN_TOKENS"], "150000")

    def test_install_status_and_uninstall_in_temp_home(self):
        with tempfile.TemporaryDirectory() as fake_home:
            env = os.environ.copy()
            env["HOME"] = fake_home
            subprocess.run(["bash", str(REPO / "install.sh"), "--no-scheduler"], env=env, check=True, capture_output=True)
            st = subprocess.run(["bash", str(REPO / "install.sh"), "--status"], env=env, text=True, check=True, capture_output=True)
            self.assertIn("[ok] agy-hook", st.stdout)
            self.assertIn("[ok] agy-idle-compact", st.stdout)
            self.assertIn("[ok] agy-superpowers", st.stdout)
            self.assertIn("[ok] Work Efficiently present", st.stdout)
            subprocess.run(["bash", str(REPO / "install.sh"), "--uninstall", "--no-scheduler"], env=env, check=True, capture_output=True)
            self.assertFalse((pathlib.Path(fake_home) / ".local/bin/agy-hook").exists())

    def test_install_skips_scheduler_when_agy_cli_missing_and_status_reports_runtime(self):
        with tempfile.TemporaryDirectory() as fake_home:
            home = pathlib.Path(fake_home)
            desktop_db = home / ".gemini" / "antigravity" / "conversation_summaries.db"
            desktop_db.parent.mkdir(parents=True)
            desktop_db.write_bytes(b"")

            env = os.environ.copy()
            env["HOME"] = fake_home
            env["AGY_BIN"] = "/nonexistent/agy"
            env.pop("AGY_APP_DATA_DIR", None)

            res = subprocess.run(
                ["bash", str(REPO / "install.sh")],
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertIn("[skip] agy CLI not found", res.stdout)
            self.assertFalse((home / "Library" / "LaunchAgents" / "com.antigravitykit.idle-compact.plist").exists())
            self.assertFalse((home / ".config" / "systemd" / "user" / "agy-idle-compact.timer").exists())

            st = subprocess.run(
                ["bash", str(REPO / "install.sh"), "--status"],
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertIn("agy CLI: not found", st.stdout)
            self.assertIn("antigravity (conversation_summaries.db found)", st.stdout)

            fake_agy = home / "bin" / "agy"
            fake_agy.parent.mkdir(parents=True)
            fake_agy.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_agy.chmod(0o755)
            env["AGY_BIN"] = str(fake_agy)
            dry = subprocess.run(
                ["bash", str(REPO / "install.sh"), "--dry-run"],
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertNotIn("[skip] agy CLI not found", dry.stdout)

    def test_install_reuses_existing_legacy_gemini_md_and_symlink(self):
        # Plain ~/.gemini/GEMINI.md reused idempotently without creating ~/.gemini/config/GEMINI.md
        with tempfile.TemporaryDirectory() as fake_home:
            home = pathlib.Path(fake_home)
            legacy_rules = home / ".gemini" / "GEMINI.md"
            legacy_rules.parent.mkdir(parents=True)
            legacy_rules.write_text("# User Rules\n", encoding="utf-8")

            env = os.environ.copy()
            env["HOME"] = fake_home
            subprocess.run(
                ["bash", str(REPO / "install.sh"), "--no-scheduler", "--no-hooks"],
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertFalse((home / ".gemini" / "config" / "GEMINI.md").exists())
            content = legacy_rules.read_text(encoding="utf-8")
            self.assertIn("# User Rules", content)
            self.assertIn("## Work Efficiently", content)

            # Second run must be idempotent
            subprocess.run(
                ["bash", str(REPO / "install.sh"), "--no-scheduler", "--no-hooks"],
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertEqual(legacy_rules.read_text(encoding="utf-8").count("## Work Efficiently"), 1)

            st = subprocess.run(
                ["bash", str(REPO / "install.sh"), "--status"],
                env=env,
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertIn("[ok] Work Efficiently present", st.stdout)

        # Symlinked ~/.gemini/GEMINI.md preserves symlink and appends to target
        with tempfile.TemporaryDirectory() as fake_home:
            home = pathlib.Path(fake_home)
            dotfiles_rules = home / "dotfiles" / "GEMINI.md"
            dotfiles_rules.parent.mkdir(parents=True)
            dotfiles_rules.write_text("# Dotfiles Rules\n", encoding="utf-8")
            legacy_rules = home / ".gemini" / "GEMINI.md"
            legacy_rules.parent.mkdir(parents=True)
            legacy_rules.symlink_to(dotfiles_rules)

            env = os.environ.copy()
            env["HOME"] = fake_home
            subprocess.run(
                ["bash", str(REPO / "install.sh"), "--no-scheduler", "--no-hooks"],
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertTrue(legacy_rules.is_symlink())
            self.assertFalse((home / ".gemini" / "config" / "GEMINI.md").exists())
            self.assertIn("## Work Efficiently", dotfiles_rules.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
