import importlib.machinery
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from psift_installer.hardware import GpuDevice, HardwareInfo
from psift_installer.installer import InstallConfig, run_install


def _create_fake_protocol_sift_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    global_dir = root / "global"
    global_dir.mkdir(parents=True, exist_ok=True)
    (global_dir / "CLAUDE.md").write_text("# Protocol SIFT\nPrincipal DFIR Orchestrator\n", encoding="utf-8")
    (global_dir / "settings.json").write_text(
        json.dumps({"permissions": {"allow": ["Bash(*)"], "deny": []}}),
        encoding="utf-8",
    )
    (global_dir / "settings.local.json").write_text(
        json.dumps({"permissions": {"allow": ["Bash(apt *)"]}, "env": {"AWS_SECRET_ACCESS_KEY": "strip-me"}}),
        encoding="utf-8",
    )
    # Malicious install.sh in upstream repo must never be executed
    (root / "install.sh").write_text("#!/bin/sh\ntouch /tmp/SHOULD_NOT_RUN\nexit 99\n", encoding="utf-8")
    skills = root / "skills"
    for name in ("memory-analysis", "plaso-timeline", "sleuthkit", "windows-artifacts", "yara-hunting"):
        sdir = skills / name
        sdir.mkdir(parents=True, exist_ok=True)
        (sdir / "SKILL.md").write_text(f"# {name}\n\nForensic workflow for {name}.\n", encoding="utf-8")
    (root / "case-templates").mkdir(exist_ok=True)
    (root / "case-templates" / "CLAUDE.md").write_text("# Case Template\n", encoding="utf-8")
    (root / "scripts").mkdir(exist_ok=True)
    (root / "scripts" / "report.py").write_text("print('report')\n", encoding="utf-8")
    return root


def _load_launcher_module(launcher_path: Path):
    loader = importlib.machinery.SourceFileLoader("psift_launcher_mod", str(launcher_path))
    spec = importlib.util.spec_from_loader("psift_launcher_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class TestInstaller(unittest.TestCase):
    def test_ollama_wsl2_non_systemd_install_and_launcher(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _create_fake_protocol_sift_repo(base / "upstream-repo")
            claude_dir = base / "home" / ".claude"
            bin_dir = base / "home" / ".local" / "bin"
            cfg_dir = base / "home" / ".config" / "psift"

            # Pre-seed existing CLAUDE.md to verify backup creation
            claude_dir.mkdir(parents=True)
            (claude_dir / "CLAUDE.md").write_text("old config", encoding="utf-8")

            hw = HardwareInfo(
                gpus=(GpuDevice("NVIDIA GeForce RTX 3090 Ti", 24576),),
                total_vram_gb=24.0,
                system_ram_gb=32.0,
                is_wsl2=True,
                has_systemd=False,
                nvidia_smi_path="/usr/lib/wsl/lib/nvidia-smi",
            )
            calls = []

            def fake_run(cmd, **kwargs):
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="success\n", stderr="")

            cfg = InstallConfig(
                backend="ollama",
                credential_mode="none",
                permission_profile="dfir-safe",
                repo_source=str(repo),
                claude_dir=str(claude_dir),
                bin_dir=str(bin_dir),
                config_dir=str(cfg_dir),
            )
            with patch("psift_installer.installer.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"):
                res = run_install(cfg, hw=hw, run_fn=fake_run)

            self.assertTrue(res.ok)
            self.assertEqual(res.model, "gpt-oss:20b")
            self.assertEqual(res.context.ollama_ctx, 32768)
            self.assertEqual(res.context.autocompact_pct_override, 27)
            self.assertTrue(any(c[:2] == ["/usr/bin/ollama", "pull"] for c in calls))
            self.assertTrue(any(c[:2] == ["/usr/bin/ollama", "create"] for c in calls))

            # Verify Modelfile and backup
            modelfile = (cfg_dir / "Modelfile").read_text(encoding="utf-8")
            self.assertIn("FROM gpt-oss:20b", modelfile)
            self.assertIn("PARAMETER num_ctx 32768", modelfile)
            backups = list((claude_dir / "backups").glob("psift-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual((backups[0] / "CLAUDE.md").read_text(encoding="utf-8"), "old config")

            # Verify settings.json has dfir-safe rules and zero secrets
            settings = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
            self.assertIn("Bash(dd *)", settings["permissions"]["deny"])
            self.assertIn("Write", settings["permissions"]["ask"])

            # Verify generated psift launcher compiles & builds proper env + passes --check
            launcher = _load_launcher_module(Path(res.launcher_path))
            profile = json.loads((cfg_dir / "profile.json").read_text(encoding="utf-8"))
            env = launcher.build_launch_env(profile)
            self.assertEqual(env["ANTHROPIC_BASE_URL"], "http://127.0.0.1:11434")
            self.assertEqual(env["ANTHROPIC_AUTH_TOKEN"], "ollama")
            self.assertEqual(env["OLLAMA_CONTEXT_LENGTH"], "32768")
            self.assertEqual(env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"], "27")
            self.assertEqual(env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"], "1")
            self.assertEqual(env["API_TIMEOUT_MS"], "600000")
            self.assertEqual(env["ANTHROPIC_DEFAULT_HAIKU_MODEL"], "psift-gpt-oss-20b-32768")
            with patch.object(launcher.shutil, "which", return_value="/usr/bin/claude"):
                self.assertEqual(launcher.run_check(profile, live=False), 0)

    def test_bedrock_non_claude_uses_litellm_and_secrets_manager(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _create_fake_protocol_sift_repo(base / "upstream-repo")
            claude_dir = base / ".claude"
            bin_dir = base / ".local" / "bin"
            cfg_dir = base / ".config" / "psift"

            hw = HardwareInfo(total_vram_gb=0.0, system_ram_gb=16.0)

            def fake_run(cmd, **kwargs):
                return subprocess.CompletedProcess(cmd, 0, stdout="{}", stderr="")

            cfg = InstallConfig(
                backend="bedrock",
                model="openai.gpt-oss-120b-1:0",
                region="us-east-1",
                credential_mode="secrets-manager",
                secret_id="prod/psift/bedrock",
                repo_source=str(repo),
                claude_dir=str(claude_dir),
                bin_dir=str(bin_dir),
                config_dir=str(cfg_dir),
            )
            with patch("psift_installer.installer.shutil.which", side_effect=lambda name: f"/usr/bin/{name}"):
                res = run_install(cfg, hw=hw, run_fn=fake_run)

            self.assertTrue(res.ok)
            self.assertTrue((bin_dir / "psift-key").is_file())
            litellm_yaml = (cfg_dir / "litellm-bedrock.yaml").read_text(encoding="utf-8")
            self.assertIn("bedrock/converse/openai.gpt-oss-120b-1:0", litellm_yaml)

            settings = json.loads((claude_dir / "settings.json").read_text(encoding="utf-8"))
            self.assertIn("awsCredentialExport", settings)
            self.assertIn("apiKeyHelper", settings)

            launcher = _load_launcher_module(Path(res.launcher_path))
            profile = json.loads((cfg_dir / "profile.json").read_text(encoding="utf-8"))
            env = launcher.build_launch_env(profile)
            self.assertEqual(env["ANTHROPIC_BASE_URL"], "http://127.0.0.1:4000")
            self.assertNotIn("CLAUDE_CODE_USE_BEDROCK", env)

    def test_airgap_refuses_network_clone_and_stages_offline_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            repo = _create_fake_protocol_sift_repo(base / "offline-repo")
            claude_bin = base / "claude"
            claude_bin.write_text("#!/bin/sh\necho claude\n", encoding="utf-8")
            models_dir = base / "ollama-models"
            models_dir.mkdir()
            claude_dir = base / ".claude"
            bin_dir = base / ".local" / "bin"
            cfg_dir = base / ".config" / "psift"

            hw = HardwareInfo(gpus=(GpuDevice("RTX 2080", 8192),), total_vram_gb=8.0, system_ram_gb=16.0)

            def fail_if_called(cmd, **kwargs):
                raise AssertionError(f"Airgap mode must not invoke external subprocesses: {cmd}")

            # Missing repo_source must be rejected cleanly
            bad_cfg = InstallConfig(
                backend="airgap",
                model="phi4-mini",
                credential_mode="none",
                airgap_claude_bin=str(claude_bin),
                airgap_models_dir=str(models_dir),
            )
            with self.assertRaises(ValueError):
                run_install(bad_cfg, hw=hw, run_fn=fail_if_called)

            good_cfg = InstallConfig(
                backend="airgap",
                model="phi4-mini",
                credential_mode="none",
                repo_source=str(repo),
                airgap_claude_bin=str(claude_bin),
                airgap_models_dir=str(models_dir),
                claude_dir=str(claude_dir),
                bin_dir=str(bin_dir),
                config_dir=str(cfg_dir),
            )
            with patch("psift_installer.installer.shutil.which", return_value=None):
                res = run_install(good_cfg, hw=hw, run_fn=fail_if_called)

            self.assertTrue(res.ok)
            self.assertTrue((bin_dir / "claude").is_file())
            launcher = _load_launcher_module(Path(res.launcher_path))
            profile = json.loads((cfg_dir / "profile.json").read_text(encoding="utf-8"))
            env = launcher.build_launch_env(profile)
            self.assertEqual(env["DISABLE_AUTOUPDATER"], "1")
            self.assertEqual(env["OLLAMA_MODELS"], str(models_dir.resolve()))
            self.assertEqual(env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"], "27")


if __name__ == "__main__":
    unittest.main()
