"""Core multi-backend installer, launcher generator, and diagnostic checker."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from .bedrock import (
    discover_bedrock_models,
    is_claude_bedrock_model,
    render_litellm_bedrock_config,
)
from .catalog import (
    CATALOG_BY_TAG,
    ContextRecommendation,
    is_model_origin_allowed,
    recommend_context,
    select_tier_and_default_model,
    validate_backend,
)
from .frontmatter import ensure_skill_frontmatter, validate_frontmatter
from .hardware import HardwareInfo, detect_hardware
from .security import (
    CREDENTIAL_MODES,
    FORBIDDEN_PERSISTED_ENV_KEYS,
    PERMISSION_PROFILES,
    apply_permission_profile,
    render_psift_key_script,
    safe_resolve_inside,
    validate_aws_profile,
    validate_aws_region,
    validate_model_id,
    validate_secret_id,
)

DEFAULT_REPO_URL = "https://github.com/teamdfir/protocol-sift.git"
DEFAULT_BEDROCK_CLAUDE_MODEL = "us.anthropic.claude-sonnet-4-20250514-v1:0"


@dataclass
class InstallConfig:
    backend: str
    model: str = ""
    region: str = "us-east-1"
    aws_profile: str = ""
    credential_mode: str = "aws-sso"
    secret_id: str = ""
    permission_profile: str = "upstream"
    skills_frontmatter: bool = True
    allow_any_provider: bool = False
    allow_low_mem: bool = False
    context_window: Optional[int] = None
    litellm_port: int = 4000
    ollama_host: str = "127.0.0.1:11434"
    repo_source: str = ""
    repo_url: str = DEFAULT_REPO_URL
    airgap_claude_bin: str = ""
    airgap_ollama_archive: str = ""
    airgap_models_dir: str = ""
    airgap_litellm_wheelhouse: str = ""
    claude_dir: str = ""
    bin_dir: str = ""
    config_dir: str = ""
    systemd_dropin_dir: str = "/etc/systemd/system/ollama.service.d"
    dry_run: bool = False

    def resolved_claude_dir(self) -> Path:
        return Path(self.claude_dir).expanduser() if self.claude_dir else Path.home() / ".claude"

    def resolved_bin_dir(self) -> Path:
        return Path(self.bin_dir).expanduser() if self.bin_dir else Path.home() / ".local" / "bin"

    def resolved_config_dir(self) -> Path:
        return Path(self.config_dir).expanduser() if self.config_dir else Path.home() / ".config" / "psift"


@dataclass
class InstallResult:
    ok: bool
    backend: str
    model: str
    active_model_alias: str
    profile_path: str
    launcher_path: str
    settings_path: str
    context: ContextRecommendation
    hardware: HardwareInfo
    warnings: list[str] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "backend": self.backend,
            "model": self.model,
            "active_model_alias": self.active_model_alias,
            "profile_path": self.profile_path,
            "launcher_path": self.launcher_path,
            "settings_path": self.settings_path,
            "context": asdict(self.context),
            "hardware": self.hardware.to_dict(),
            "warnings": self.warnings,
            "logs": self.logs,
        }


def validate_config(cfg: InstallConfig) -> None:
    """Validate configuration fields up front before touching disk or network."""
    backend = validate_backend(cfg.backend)

    if cfg.permission_profile not in PERMISSION_PROFILES:
        raise ValueError(f"Invalid permission profile {cfg.permission_profile!r}; expected {PERMISSION_PROFILES}.")

    if cfg.credential_mode not in CREDENTIAL_MODES:
        raise ValueError(f"Invalid credential mode {cfg.credential_mode!r}; expected {CREDENTIAL_MODES}.")

    if cfg.context_window is not None and (cfg.context_window < 4096 or cfg.context_window > 262144):
        raise ValueError(f"context_window ({cfg.context_window}) must be between 4096 and 262144.")

    if not (1024 <= cfg.litellm_port <= 65535):
        raise ValueError(f"litellm_port ({cfg.litellm_port}) must be in [1024, 65535].")

    if cfg.model:
        validate_model_id(cfg.model)
        if not is_model_origin_allowed(cfg.model, allow_any_provider=cfg.allow_any_provider):
            raise ValueError(
                f"Model {cfg.model!r} is blocked by the default US/EU provenance policy. "
                "Pass --allow-any-provider (ALLOW_ANY_PROVIDER=1) to override."
            )

    if backend == "bedrock":
        validate_aws_region(cfg.region)
        if cfg.aws_profile:
            validate_aws_profile(cfg.aws_profile)
        if cfg.credential_mode not in ("aws-sso", "secrets-manager", "env"):
            raise ValueError("Bedrock credential_mode must be one of: aws-sso, secrets-manager, env.")
        if cfg.credential_mode == "secrets-manager" and not cfg.secret_id:
            raise ValueError("secret_id is required when credential_mode='secrets-manager'.")
        if cfg.secret_id:
            validate_secret_id(cfg.secret_id)

    if backend == "airgap":
        if not cfg.repo_source:
            raise ValueError("Airgap mode refuses network git clone; repo_source is required.")
        if not cfg.airgap_models_dir:
            raise ValueError("Airgap mode requires airgap_models_dir pointing to pre-staged Ollama models.")
        if not cfg.model:
            raise ValueError("Airgap mode requires an explicit --model tag matching your pre-staged models.")
        if not cfg.airgap_claude_bin:
            raise ValueError("Airgap mode requires airgap_claude_bin pointing to the offline Claude Code binary.")


def _log(logs: list[str], log_cb: Optional[Callable[[str], None]], message: str) -> None:
    logs.append(message)
    if log_cb:
        log_cb(message)


def _backup_existing_claude_files(claude_dir: Path, logs: list[str], log_cb: Optional[Callable[[str], None]]) -> Optional[Path]:
    targets = ["CLAUDE.md", "settings.json", "skills", "templates", "scripts"]
    existing = [claude_dir / name for name in targets if (claude_dir / name).exists()]
    if not existing:
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_dir = claude_dir / "backups" / f"psift-{stamp}"
    backup_dir.mkdir(parents=True, exist_ok=True)
    for src in existing:
        dst = backup_dir / src.name
        if src.is_dir():
            shutil.copytree(src, dst, symlinks=False)
        else:
            shutil.copy2(src, dst)
    _log(logs, log_cb, f"Backed up existing ~/.claude files to {backup_dir}")
    return backup_dir


def _find_first_repo_file(repo_root: Path, candidates: tuple[str, ...]) -> Optional[Path]:
    for rel in candidates:
        resolved = safe_resolve_inside(repo_root, rel)
        if resolved.is_file():
            return resolved
    return None


def _deploy_untrusted_repo_assets(
    repo_root: Path,
    claude_dir: Path,
    skills_frontmatter: bool,
    permission_profile: str,
    credential_mode: str,
    key_helper_path: Optional[Path],
    aws_profile: str,
    logs: list[str],
    log_cb: Optional[Callable[[str], None]],
) -> dict[str, Any]:
    """Copy protocol-sift assets as strictly untrusted data (never executed)."""
    if not repo_root.is_dir():
        raise FileNotFoundError(f"protocol-sift source directory does not exist: {repo_root}")

    claude_dir.mkdir(parents=True, exist_ok=True)

    # 1. CLAUDE.md (upstream places it at global/CLAUDE.md; support root CLAUDE.md too)
    src_claude_md = _find_first_repo_file(repo_root, ("global/CLAUDE.md", "CLAUDE.md"))
    if src_claude_md is None:
        raise FileNotFoundError(f"Expected global/CLAUDE.md or CLAUDE.md inside {repo_root}")
    shutil.copy2(src_claude_md, claude_dir / "CLAUDE.md")
    _log(logs, log_cb, f"Installed CLAUDE.md from {src_claude_md.relative_to(repo_root.resolve())} (data copy only)")

    # 2. settings.json (upstream places it at global/settings.json)
    src_settings = _find_first_repo_file(repo_root, ("global/settings.json", "settings.json"))
    if src_settings is not None:
        raw_settings = json.loads(src_settings.read_text(encoding="utf-8"))
    else:
        raw_settings = {}
    settings_data = apply_permission_profile(raw_settings, profile=permission_profile)

    if credential_mode == "secrets-manager" and key_helper_path is not None:
        settings_data["awsCredentialExport"] = f"{key_helper_path} aws-export"
        settings_data["apiKeyHelper"] = f"{key_helper_path} api-key"
    elif credential_mode == "keyring" and key_helper_path is not None:
        settings_data["apiKeyHelper"] = str(key_helper_path)
    elif credential_mode == "aws-sso" and aws_profile:
        settings_data["awsAuthRefresh"] = f"aws sso login --profile {validate_aws_profile(aws_profile)}"

    settings_out = claude_dir / "settings.json"
    settings_out.write_text(json.dumps(settings_data, indent=2) + "\n", encoding="utf-8")
    _log(logs, log_cb, f"Wrote settings.json (permission profile={permission_profile})")

    # Optional global/settings.local.json
    src_local_settings = _find_first_repo_file(repo_root, ("global/settings.local.json", "settings.local.json"))
    if src_local_settings is not None:
        local_raw = json.loads(src_local_settings.read_text(encoding="utf-8"))
        local_clean = apply_permission_profile(local_raw, profile="upstream")
        (claude_dir / "settings.local.json").write_text(json.dumps(local_clean, indent=2) + "\n", encoding="utf-8")
        _log(logs, log_cb, "Wrote settings.local.json (sanitized)")

    # 3. skills/*/SKILL.md
    src_skills_dir = safe_resolve_inside(repo_root, "skills")
    if not src_skills_dir.is_dir():
        raise FileNotFoundError(f"Expected skills/ directory inside {repo_root}")

    dest_skills_dir = claude_dir / "skills"
    dest_skills_dir.mkdir(parents=True, exist_ok=True)
    installed_skills: list[str] = []

    for child in sorted(src_skills_dir.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        skill_md_rel = Path("skills") / child.name / "SKILL.md"
        src_skill_md = safe_resolve_inside(repo_root, skill_md_rel)
        if not src_skill_md.is_file():
            continue
        content = src_skill_md.read_text(encoding="utf-8")
        if skills_frontmatter:
            content = ensure_skill_frontmatter(content, child.name)
        target_dir = dest_skills_dir / child.name
        target_dir.mkdir(parents=True, exist_ok=True)
        (target_dir / "SKILL.md").write_text(content, encoding="utf-8")
        installed_skills.append(child.name)

    if not installed_skills:
        raise ValueError(f"No valid skills/*/SKILL.md files found inside {repo_root}")
    _log(logs, log_cb, f"Deployed {len(installed_skills)} skills (frontmatter={skills_frontmatter}): {', '.join(installed_skills)}")

    # 4. Optional templates / case-templates / scripts (copied as read-only data, never executed by installer)
    for optional_dir in ("case-templates", "case-template", "templates", "scripts"):
        opt_candidate = repo_root / optional_dir
        if not opt_candidate.exists() or opt_candidate.is_symlink():
            continue
        safe_opt = safe_resolve_inside(repo_root, optional_dir)
        if safe_opt.is_dir():
            dest_opt = claude_dir / optional_dir
            if dest_opt.exists():
                shutil.rmtree(dest_opt)
            _copy_safe_tree(repo_root, safe_opt, dest_opt)
            _log(logs, log_cb, f"Copied optional {optional_dir}/ assets")

    return settings_data


def _copy_safe_tree(repo_root: Path, src_dir: Path, dst_dir: Path) -> None:
    dst_dir.mkdir(parents=True, exist_ok=True)
    for item in src_dir.iterdir():
        if item.is_symlink():
            continue
        rel = item.resolve().relative_to(repo_root.resolve())
        safe_item = safe_resolve_inside(repo_root, rel)
        target = dst_dir / item.name
        if safe_item.is_dir():
            _copy_safe_tree(repo_root, safe_item, target)
        elif safe_item.is_file():
            shutil.copy2(safe_item, target)


def _extract_or_copy_airgap_binary(src: Path, dst_bin: Path, binary_name: str) -> Path:
    if not src.exists():
        raise FileNotFoundError(f"Airgap binary/archive not found: {src}")
    dst_bin.parent.mkdir(parents=True, exist_ok=True)
    if src.is_file() and (src.name.endswith(".tar.gz") or src.name.endswith(".tgz")):
        with tarfile.open(src, "r:gz") as tf:
            member = None
            for m in tf.getmembers():
                if not m.isfile():
                    continue
                if Path(m.name).name == binary_name:
                    member = m
                    break
            if member is None:
                raise FileNotFoundError(f"Could not find {binary_name!r} inside archive {src}")
            extracted = tf.extractfile(member)
            if extracted is None:
                raise RuntimeError(f"Failed extracting {binary_name} from {src}")
            dst_bin.write_bytes(extracted.read())
    elif src.is_file():
        shutil.copy2(src, dst_bin)
    else:
        raise ValueError(f"Airgap binary path must be a file or .tar.gz/.tgz archive: {src}")
    os.chmod(dst_bin, 0o755)
    return dst_bin


def _sanitize_model_alias(model: str, ctx: int) -> str:
    slug = re.sub(r"[^a-zA-Z0-9._-]+", "-", model).strip("-").lower()
    return f"psift-{slug}-{ctx}"


def _render_modelfile(base_model: str, ctx: int) -> str:
    return f"FROM {base_model}\nPARAMETER num_ctx {ctx}\n"


def _render_systemd_dropin(ctx_rec: ContextRecommendation, models_dir: str = "") -> str:
    lines = ["[Service]"]
    lines.append(f'Environment="OLLAMA_CONTEXT_LENGTH={ctx_rec.ollama_ctx}"')
    lines.append(f'Environment="OLLAMA_FLASH_ATTENTION={"1" if ctx_rec.flash_attention else "0"}"')
    lines.append(f'Environment="OLLAMA_KV_CACHE_TYPE={ctx_rec.kv_cache_type}"')
    if models_dir:
        lines.append(f'Environment="OLLAMA_MODELS={models_dir}"')
    return "\n".join(lines) + "\n"


def render_psift_launcher(profile: dict[str, Any]) -> str:
    """Render the self-contained ~/.local/bin/psift Python launcher script."""
    profile_json = json.dumps(profile, indent=2)
    return f"""#!/usr/bin/env python3
\"\"\"protocol-sift multi-backend launcher and diagnostic verifier (psift).\"\"\"

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

EMBEDDED_PROFILE = {profile_json!r}


def load_profile() -> dict:
    cfg_path = Path(os.environ.get("PSIFT_PROFILE_PATH", Path.home() / ".config" / "psift" / "profile.json"))
    if cfg_path.is_file():
        return json.loads(cfg_path.read_text(encoding="utf-8"))
    return json.loads(EMBEDDED_PROFILE)


def http_ready(url: str, timeout: float = 1.5) -> tuple[bool, str]:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="ignore")
            return (200 <= resp.status < 400), body
    except Exception as exc:
        return False, str(exc)


def start_managed_ollama(profile: dict, env: dict[str, str]) -> subprocess.Popen | None:
    host = profile.get("ollama_host", "127.0.0.1:11434")
    tags_url = f"http://{{host}}/api/tags"
    ready, _ = http_ready(tags_url)
    if ready:
        return None
    ollama_bin = profile.get("ollama_bin") or shutil.which("ollama") or "ollama"
    serve_env = env.copy()
    serve_env["OLLAMA_HOST"] = host
    proc = subprocess.Popen(
        [ollama_bin, "serve"],
        env=serve_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(30):
        ok, _ = http_ready(tags_url, timeout=1.0)
        if ok:
            return proc
        if proc.poll() is not None:
            raise RuntimeError(f"ollama serve exited prematurely with code {{proc.returncode}}")
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for Ollama at {{tags_url}}")


def start_managed_litellm(profile: dict, env: dict[str, str]) -> subprocess.Popen | None:
    port = int(profile.get("litellm_port", 4000))
    health_url = f"http://127.0.0.1:{{port}}/health/liveliness"
    ready, _ = http_ready(health_url)
    if ready:
        return None
    litellm_bin = shutil.which("litellm") or "litellm"
    cfg_file = profile.get("litellm_config_path", "")
    proc = subprocess.Popen(
        [litellm_bin, "--host", "127.0.0.1", "--port", str(port), "--config", cfg_file],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(30):
        ok, _ = http_ready(health_url, timeout=1.0)
        if ok:
            return proc
        if proc.poll() is not None:
            raise RuntimeError(f"litellm proxy exited prematurely with code {{proc.returncode}}")
        time.sleep(0.5)
    raise RuntimeError(f"Timed out waiting for LiteLLM proxy at {{health_url}}")


def build_launch_env(profile: dict) -> dict[str, str]:
    env = os.environ.copy()
    backend = profile["backend"]
    ctx = int(profile["context"]["ollama_ctx"])
    env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(profile["context"]["auto_compact_window"])
    pct = profile["context"].get("autocompact_pct_override")
    if pct is not None:
        env["CLAUDE_AUTOCOMPACT_PCT_OVERRIDE"] = str(pct)
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["API_TIMEOUT_MS"] = "600000"

    if backend in ("ollama", "airgap"):
        host = profile.get("ollama_host", "127.0.0.1:11434")
        model_alias = profile.get("active_model_alias") or profile.get("model") or ""
        env["ANTHROPIC_BASE_URL"] = f"http://{{host}}"
        env["ANTHROPIC_AUTH_TOKEN"] = "ollama"
        env["ANTHROPIC_API_KEY"] = ""
        env["OLLAMA_CONTEXT_LENGTH"] = str(ctx)
        env["OLLAMA_FLASH_ATTENTION"] = "1" if profile["context"].get("flash_attention", True) else "0"
        env["OLLAMA_KV_CACHE_TYPE"] = profile["context"].get("kv_cache_type", "q8_0")
        if model_alias:
            env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] = model_alias
            env["ANTHROPIC_DEFAULT_SONNET_MODEL"] = model_alias
            env["ANTHROPIC_DEFAULT_OPUS_MODEL"] = model_alias
            env["CLAUDE_CODE_SUBAGENT_MODEL"] = model_alias
        if profile.get("models_dir"):
            env["OLLAMA_MODELS"] = profile["models_dir"]
        if backend == "airgap":
            env["DISABLE_AUTOUPDATER"] = "1"
    elif backend == "bedrock":
        env["AWS_REGION"] = profile.get("region", "us-east-1")
        if profile.get("aws_profile"):
            env["AWS_PROFILE"] = profile["aws_profile"]
        if profile.get("requires_litellm"):
            port = int(profile.get("litellm_port", 4000))
            env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{{port}}"
            env["ANTHROPIC_AUTH_TOKEN"] = "litellm-bedrock-local"
            env["ANTHROPIC_API_KEY"] = ""
        else:
            env["CLAUDE_CODE_USE_BEDROCK"] = "1"
    return env


def prewarm_ollama_model(profile: dict) -> None:
    \"\"\"Pre-load the Ollama model into VRAM before Claude Code sends its first prompt.\"\"\"
    host = profile.get("ollama_host", "127.0.0.1:11434")
    model_alias = profile.get("active_model_alias") or profile.get("model")
    if not model_alias:
        return
    url = f"http://{{host}}/api/generate"
    payload = json.dumps({{"model": model_alias, "prompt": "", "keep_alive": "10m", "stream": False}}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={{"Content-Type": "application/json"}}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            resp.read()
    except Exception as exc:
        print(f"psift: warning: model pre-warm failed ({{exc}})", file=sys.stderr)


def run_check(profile: dict, live: bool = False) -> int:
    errors = []
    warnings = []
    claude_dir = Path(profile.get("claude_dir", Path.home() / ".claude"))
    settings_path = claude_dir / "settings.json"
    if not (claude_dir / "CLAUDE.md").is_file():
        errors.append(f"Missing {{claude_dir / 'CLAUDE.md'}}")
    if not settings_path.is_file():
        errors.append(f"Missing {{settings_path}}")
    else:
        raw_settings = settings_path.read_text(encoding="utf-8")
        try:
            parsed = json.loads(raw_settings)
            env_blk = parsed.get("env", {{}})
            for forbidden in ("ANTHROPIC_API_KEY", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
                if forbidden in env_blk:
                    errors.append(f"Secret key {{forbidden}} found in settings.json")
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid settings.json: {{exc}}")

    skills_dir = claude_dir / "skills"
    skill_files = sorted(skills_dir.glob("*/SKILL.md")) if skills_dir.is_dir() else []
    if not skill_files:
        errors.append(f"No skills found under {{skills_dir}}")
    elif profile.get("skills_frontmatter", True):
        for sf in skill_files:
            txt = sf.read_text(encoding="utf-8")
            if not re.match(r"\\A---\\r?\\n.*?\\r?\\n---", txt, re.DOTALL):
                errors.append(f"Skill missing YAML frontmatter: {{sf}}")

    claude_bin = profile.get("claude_bin") or shutil.which("claude")
    if not claude_bin:
        warnings.append("claude CLI binary not found on PATH or configured path")

    backend = profile["backend"]
    if backend == "bedrock" and profile.get("credential_mode") == "secrets-manager":
        key_bin = Path(profile.get("key_helper_path", ""))
        if not key_bin.is_file():
            errors.append(f"Missing secret helper script: {{key_bin}}")

    if live:
        if backend in ("ollama", "airgap"):
            host = profile.get("ollama_host", "127.0.0.1:11434")
            ok, body = http_ready(f"http://{{host}}/api/tags", timeout=3.0)
            if not ok:
                errors.append(f"Live check: Ollama unreachable at http://{{host}}/api/tags ({{body}})")
            else:
                try:
                    tags = json.loads(body)
                    names = [m.get("name", "") for m in tags.get("models", [])]
                    target = profile.get("active_model_alias") or profile.get("model")
                    if target and not any(target in n or n.startswith(target.split(":")[0]) for n in names):
                        warnings.append(f"Live check: target model {{target!r}} not listed in /api/tags ({{names}})")
                    elif target:
                        try:
                            show_req = urllib.request.Request(
                                f"http://{{host}}/api/show",
                                data=json.dumps({{"model": target}}).encode("utf-8"),
                                headers={{"Content-Type": "application/json"}},
                                method="POST",
                            )
                            with urllib.request.urlopen(show_req, timeout=3.0) as sresp:
                                sdata = json.loads(sresp.read().decode("utf-8"))
                            caps = sdata.get("capabilities")
                            if isinstance(caps, list) and "tools" not in caps:
                                errors.append(f"Live check: model {{target!r}} does not declare Ollama 'tools' capability (capabilities={{caps}}); Claude Code requires tool support.")
                        except Exception:
                            pass
                except json.JSONDecodeError:
                    warnings.append("Live check: could not parse Ollama /api/tags JSON")
        elif backend == "bedrock":
            aws_bin = shutil.which("aws")
            if not aws_bin:
                errors.append("Live check: aws CLI not found")
            else:
                env = build_launch_env(profile)
                proc = subprocess.run([aws_bin, "sts", "get-caller-identity"], env=env, capture_output=True, text=True, check=False)
                if proc.returncode != 0:
                    errors.append(f"Live check: AWS STS failed: {{proc.stderr.strip()}}")

    print(f"psift check: backend={{backend}} model={{profile.get('active_model_alias') or profile.get('model')}}")
    print(f"  context: ollama_ctx={{profile['context']['ollama_ctx']}} autocompact_pct={{profile['context'].get('autocompact_pct_override')}}")
    for w in warnings:
        print(f"  WARN: {{w}}")
    for e in errors:
        print(f"  ERROR: {{e}}", file=sys.stderr)
    if errors:
        return 1
    if warnings:
        return 2
    print("  OK: configuration validated.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="psift", description="Launch Claude Code with protocol-sift multi-backend config")
    parser.add_argument("--check", action="store_true", help="Validate installation and exit")
    parser.add_argument("--live", action="store_true", help="Perform live backend connectivity checks with --check")
    parser.add_argument("--print-env", action="store_true", help="Print resolved launch environment variables (no secrets) and exit")
    args, claude_args = parser.parse_known_args(argv)

    profile = load_profile()
    if args.check:
        return run_check(profile, live=args.live)

    env = build_launch_env(profile)
    if args.print_env:
        for k in sorted(k for k in env if k.startswith(("ANTHROPIC_", "CLAUDE_", "OLLAMA_", "AWS_REGION", "AWS_PROFILE", "DISABLE_"))):
            v = "<empty>" if env[k] == "" else env[k]
            print(f"{{k}}={{v}}")
        return 0

    child_proc = None
    try:
        backend = profile["backend"]
        if backend in ("ollama", "airgap"):
            child_proc = start_managed_ollama(profile, env)
            prewarm_ollama_model(profile)
        elif backend == "bedrock" and profile.get("requires_litellm"):
            child_proc = start_managed_litellm(profile, env)

        claude_bin = profile.get("claude_bin") or shutil.which("claude")
        if not claude_bin:
            print("psift: claude CLI binary not found.", file=sys.stderr)
            return 1

        model_arg = profile.get("active_model_alias") or profile.get("model")
        cmd = [claude_bin]
        if model_arg and "--model" not in claude_args:
            cmd.extend(["--model", model_arg])
        if backend in ("ollama", "airgap") and "--disallowedTools" not in claude_args:
            cmd.extend(["--disallowedTools", "ListAgents,SendMessage,WebFetch,WebSearch,NotebookEdit"])
        cmd.extend(claude_args)
        res = subprocess.run(cmd, env=env, check=False)
        return res.returncode
    finally:
        if child_proc is not None and child_proc.poll() is None:
            child_proc.terminate()
            try:
                child_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child_proc.kill()


if __name__ == "__main__":
    sys.exit(main())
"""


def run_install(
    cfg: InstallConfig,
    hw: Optional[HardwareInfo] = None,
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    log_cb: Optional[Callable[[str], None]] = None,
) -> InstallResult:
    """Execute the multi-backend protocol-sift installation."""
    validate_config(cfg)
    logs: list[str] = []
    warnings: list[str] = []

    hw_info = hw if hw is not None else detect_hardware(run_fn=run_fn)
    warnings.extend(hw_info.warnings)
    backend = validate_backend(cfg.backend)
    _log(logs, log_cb, f"Hardware: {hw_info.compute_mode.upper()} effective={hw_info.effective_memory_gb} GB (WSL2={hw_info.is_wsl2}, systemd={hw_info.has_systemd})")

    claude_dir = cfg.resolved_claude_dir()
    bin_dir = cfg.resolved_bin_dir()
    config_dir = cfg.resolved_config_dir()

    # Resolve model + context + backend-specific routing
    selected_model = cfg.model
    active_model_alias = selected_model
    requires_litellm = False
    litellm_cfg_path = ""
    modelfile_path = ""
    ollama_bin = shutil.which("ollama") or ""
    claude_bin = shutil.which("claude") or ""

    if backend == "ollama":
        if not selected_model:
            if cfg.allow_low_mem and hw_info.effective_memory_gb < 7.5:
                selected_model = "phi4-mini"
                warnings.append("Low-memory override active: defaulting to phi4-mini (expect CPU/swap pressure).")
            else:
                tier, spec = select_tier_and_default_model(hw_info)
                selected_model = spec.tag
                _log(logs, log_cb, f"Selected tier={tier} default model={selected_model} ({spec.notes})")
        elif not cfg.allow_low_mem:
            spec = CATALOG_BY_TAG.get(selected_model)
            if spec and hw_info.effective_memory_gb < (7.5 if spec.min_vram_gb == 8 else spec.min_vram_gb):
                warnings.append(
                    f"Model {selected_model} recommends >= {spec.min_vram_gb} GB, detected {hw_info.effective_memory_gb} GB."
                )

        ctx_rec = recommend_context(hw_info, model_tag=selected_model, explicit_ctx=cfg.context_window)
        active_model_alias = _sanitize_model_alias(selected_model, ctx_rec.ollama_ctx)
        _log(logs, log_cb, ctx_rec.note)

    elif backend == "airgap":
        ctx_rec = recommend_context(hw_info, model_tag=selected_model, explicit_ctx=cfg.context_window)
        active_model_alias = selected_model
        _log(logs, log_cb, f"Airgap mode: zero network calls; using pre-staged model={selected_model}, {ctx_rec.note}")

    else:  # bedrock
        if not selected_model:
            try:
                discovered = discover_bedrock_models(
                    region=cfg.region,
                    aws_profile=cfg.aws_profile,
                    allow_any_provider=cfg.allow_any_provider,
                    run_fn=run_fn,
                )
                claude_candidates = [m for m in discovered if m.is_claude]
                if claude_candidates:
                    selected_model = claude_candidates[0].model_id
                elif discovered:
                    selected_model = discovered[0].model_id
                else:
                    selected_model = DEFAULT_BEDROCK_CLAUDE_MODEL
            except Exception as exc:
                warnings.append(f"Bedrock discovery skipped ({exc}); defaulting to {DEFAULT_BEDROCK_CLAUDE_MODEL}.")
                selected_model = DEFAULT_BEDROCK_CLAUDE_MODEL
        active_model_alias = selected_model
        requires_litellm = not is_claude_bedrock_model(selected_model)
        # Bedrock models support 200K+ native context; respect explicit override if provided.
        ctx_val = cfg.context_window if cfg.context_window is not None else 200_000
        ctx_rec = recommend_context(hw_info, model_tag=selected_model, explicit_ctx=ctx_val)
        _log(logs, log_cb, f"Bedrock model={selected_model} (requires_litellm={requires_litellm}, region={cfg.region})")

    if cfg.dry_run:
        _log(logs, log_cb, "[dry-run] Validation and planning succeeded; no files modified.")
        return InstallResult(
            ok=True,
            backend=backend,
            model=selected_model,
            active_model_alias=active_model_alias,
            profile_path=str(config_dir / "profile.json"),
            launcher_path=str(bin_dir / "psift"),
            settings_path=str(claude_dir / "settings.json"),
            context=ctx_rec,
            hardware=hw_info,
            warnings=warnings,
            logs=logs,
        )

    bin_dir.mkdir(parents=True, exist_ok=True)
    config_dir.mkdir(parents=True, exist_ok=True)

    # Acquire repo source (network clone strictly forbidden in airgap)
    temp_clone_dir: Optional[Path] = None
    try:
        if cfg.repo_source:
            repo_root = Path(cfg.repo_source).expanduser().resolve()
        else:
            if backend == "airgap":
                raise RuntimeError("Airgap mode strictly forbids git clone.")
            temp_clone_dir = Path(tempfile.mkdtemp(prefix="psift-repo-"))
            clone_target = temp_clone_dir / "protocol-sift"
            _log(logs, log_cb, f"Cloning {cfg.repo_url} (shallow, untrusted data)...")
            proc = run_fn(
                ["git", "clone", "--depth", "1", cfg.repo_url, str(clone_target)],
                capture_output=True,
                text=True,
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"git clone failed: {proc.stderr.strip()}")
            repo_root = clone_target

        # Secret helper script (zero secrets persisted on disk)
        key_helper_path: Optional[Path] = None
        if cfg.credential_mode in ("secrets-manager", "keyring"):
            key_helper_path = bin_dir / "psift-key"
            script_text = render_psift_key_script(
                credential_mode=cfg.credential_mode,
                region=cfg.region,
                secret_id=cfg.secret_id,
                aws_profile=cfg.aws_profile,
            )
            key_helper_path.write_text(script_text, encoding="utf-8")
            os.chmod(key_helper_path, 0o700)
            _log(logs, log_cb, f"Installed runtime secret helper at {key_helper_path} (mode 0700)")

        _backup_existing_claude_files(claude_dir, logs, log_cb)
        _deploy_untrusted_repo_assets(
            repo_root=repo_root,
            claude_dir=claude_dir,
            skills_frontmatter=cfg.skills_frontmatter,
            permission_profile=cfg.permission_profile,
            credential_mode=cfg.credential_mode,
            key_helper_path=key_helper_path,
            aws_profile=cfg.aws_profile,
            logs=logs,
            log_cb=log_cb,
        )

        # Backend-specific setup
        if backend == "airgap":
            claude_bin = str(_extract_or_copy_airgap_binary(Path(cfg.airgap_claude_bin).expanduser(), bin_dir / "claude", "claude"))
            _log(logs, log_cb, f"Staged offline claude binary -> {claude_bin}")
            if cfg.airgap_ollama_archive:
                ollama_bin = str(
                    _extract_or_copy_airgap_binary(
                        Path(cfg.airgap_ollama_archive).expanduser(), bin_dir / "ollama", "ollama"
                    )
                )
                _log(logs, log_cb, f"Staged offline ollama binary -> {ollama_bin}")
            models_dir = str(Path(cfg.airgap_models_dir).expanduser().resolve())
            if not Path(models_dir).is_dir():
                raise FileNotFoundError(f"Airgap models directory not found: {models_dir}")
        else:
            models_dir = ""

        if backend == "ollama":
            if not ollama_bin:
                raise RuntimeError(
                    "Ollama binary not found on PATH. Install Ollama in a root terminal "
                    "(`curl -fsSL https://ollama.com/install.sh | sh`) or supply airgap binaries."
                )

            temp_ollama_proc: Optional[subprocess.Popen] = None
            try:
                if run_fn is subprocess.run:
                    tags_url = f"http://{cfg.ollama_host}/api/tags"
                    reachable = False
                    try:
                        with urllib.request.urlopen(tags_url, timeout=1.5) as resp:
                            reachable = 200 <= resp.status < 400
                    except Exception:
                        reachable = False
                    if not reachable:
                        _log(logs, log_cb, "Starting temporary `ollama serve` for model pull/create (no running daemon detected)...")
                        serve_env = os.environ.copy()
                        serve_env["OLLAMA_HOST"] = cfg.ollama_host
                        temp_ollama_proc = subprocess.Popen(
                            [ollama_bin, "serve"],
                            env=serve_env,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                        for _ in range(30):
                            try:
                                with urllib.request.urlopen(tags_url, timeout=1.0) as resp:
                                    if 200 <= resp.status < 400:
                                        reachable = True
                                        break
                            except Exception:
                                pass
                            if temp_ollama_proc.poll() is not None:
                                raise RuntimeError(f"ollama serve exited with code {temp_ollama_proc.returncode}")
                            time.sleep(0.5)
                        if not reachable:
                            raise RuntimeError(f"Timed out waiting for temporary ollama serve at {tags_url}")

                _log(logs, log_cb, f"Pulling Ollama model {selected_model}...")
                if run_fn is subprocess.run and log_cb is print:
                    pull_proc = subprocess.run([ollama_bin, "pull", selected_model], check=False)
                else:
                    pull_proc = run_fn([ollama_bin, "pull", selected_model], capture_output=True, text=True, check=False)
                if pull_proc.returncode != 0:
                    err_detail = (getattr(pull_proc, "stderr", "") or "").strip()
                    raise RuntimeError(f"ollama pull {selected_model} failed{': ' + err_detail if err_detail else ''}")

                mf_path = config_dir / "Modelfile"
                mf_path.write_text(_render_modelfile(selected_model, ctx_rec.ollama_ctx), encoding="utf-8")
                modelfile_path = str(mf_path)
                create_proc = run_fn(
                    [ollama_bin, "create", active_model_alias, "-f", modelfile_path],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if create_proc.returncode != 0:
                    warnings.append(
                        f"ollama create {active_model_alias} failed ({create_proc.stderr.strip()}); "
                        f"falling back to base tag {selected_model} with OLLAMA_CONTEXT_LENGTH."
                    )
                    active_model_alias = selected_model
                else:
                    _log(logs, log_cb, f"Created context-pinned Ollama alias {active_model_alias} (num_ctx={ctx_rec.ollama_ctx})")
                if run_fn is subprocess.run:
                    try:
                        show_req = urllib.request.Request(
                            f"http://{cfg.ollama_host}/api/show",
                            data=json.dumps({"model": active_model_alias}).encode("utf-8"),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        )
                        with urllib.request.urlopen(show_req, timeout=3.0) as sresp:
                            sdata = json.loads(sresp.read().decode("utf-8"))
                        caps = sdata.get("capabilities")
                        if isinstance(caps, list) and "tools" not in caps:
                            raise RuntimeError(
                                f"Ollama model {selected_model!r} does not support native 'tools' (capabilities={caps}); "
                                "Claude Code requires a tool-capable model (e.g. gpt-oss:20b, mistral-nemo, llama3.1:8b, phi4-mini)."
                            )
                    except urllib.error.URLError:
                        pass
            finally:
                if temp_ollama_proc is not None and temp_ollama_proc.poll() is None:
                    temp_ollama_proc.terminate()
                    try:
                        temp_ollama_proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        temp_ollama_proc.kill()

            # Write systemd drop-in only if systemd is genuinely active and writable; otherwise launcher handles env.
            dropin_dir = Path(cfg.systemd_dropin_dir)
            if hw_info.has_systemd and os.access(dropin_dir.parent if not dropin_dir.exists() else dropin_dir, os.W_OK):
                dropin_dir.mkdir(parents=True, exist_ok=True)
                (dropin_dir / "10-psift.conf").write_text(_render_systemd_dropin(ctx_rec), encoding="utf-8")
                _log(logs, log_cb, f"Wrote systemd drop-in {dropin_dir / '10-psift.conf'}")
            elif hw_info.has_systemd:
                warnings.append(
                    f"Systemd is active but {dropin_dir} is not writable without root; "
                    "psift launcher will pass OLLAMA_CONTEXT_LENGTH when starting Ollama, or add a systemd drop-in as root."
                )

        if backend == "bedrock" and requires_litellm:
            cfg_file = config_dir / "litellm-bedrock.yaml"
            cfg_file.write_text(render_litellm_bedrock_config(selected_model, cfg.region), encoding="utf-8")
            litellm_cfg_path = str(cfg_file)
            _log(logs, log_cb, f"Wrote loopback LiteLLM Bedrock Converse config -> {litellm_cfg_path}")
            if not shutil.which("litellm"):
                warnings.append("litellm CLI not found on PATH; install `pipx install 'litellm[proxy]'` before running non-Claude Bedrock models.")

        profile_data: dict[str, Any] = {
            "version": 1,
            "backend": backend,
            "model": selected_model,
            "active_model_alias": active_model_alias,
            "region": cfg.region,
            "aws_profile": cfg.aws_profile,
            "credential_mode": cfg.credential_mode,
            "permission_profile": cfg.permission_profile,
            "skills_frontmatter": cfg.skills_frontmatter,
            "allow_any_provider": cfg.allow_any_provider,
            "requires_litellm": requires_litellm,
            "litellm_port": cfg.litellm_port,
            "litellm_config_path": litellm_cfg_path,
            "modelfile_path": modelfile_path,
            "ollama_host": cfg.ollama_host,
            "ollama_bin": ollama_bin,
            "claude_bin": claude_bin,
            "models_dir": models_dir,
            "claude_dir": str(claude_dir),
            "key_helper_path": str(key_helper_path) if key_helper_path else "",
            "context": asdict(ctx_rec),
        }

        profile_path = config_dir / "profile.json"
        profile_path.write_text(json.dumps(profile_data, indent=2) + "\n", encoding="utf-8")

        launcher_path = bin_dir / "psift"
        launcher_path.write_text(render_psift_launcher(profile_data), encoding="utf-8")
        os.chmod(launcher_path, 0o755)
        _log(logs, log_cb, f"Installed launcher -> {launcher_path}")

        return InstallResult(
            ok=True,
            backend=backend,
            model=selected_model,
            active_model_alias=active_model_alias,
            profile_path=str(profile_path),
            launcher_path=str(launcher_path),
            settings_path=str(claude_dir / "settings.json"),
            context=ctx_rec,
            hardware=hw_info,
            warnings=warnings,
            logs=logs,
        )
    finally:
        if temp_clone_dir and temp_clone_dir.exists():
            shutil.rmtree(temp_clone_dir, ignore_errors=True)
