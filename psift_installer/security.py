"""Security controls: untrusted-repo path checks, permission profiles, and zero-secret helpers."""

from __future__ import annotations

import copy
import re
from pathlib import Path
from typing import Any


PERMISSION_PROFILES = ("upstream", "dfir-safe")
CREDENTIAL_MODES = ("aws-sso", "secrets-manager", "env", "keyring", "none")

_SAFE_REGION_RE = re.compile(r"^[a-z]{2}(-[a-z]+)+-\d+$")
_SAFE_PROFILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_SECRET_ID_RE = re.compile(r"^[A-Za-z0-9/_+=.@-]{1,256}$")
_SAFE_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,160}$")

# Sensitive keys that must never be persisted into ~/.claude/settings.json
FORBIDDEN_PERSISTED_ENV_KEYS = frozenset({
    "ANTHROPIC_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "OPENAI_API_KEY",
    "LITELLM_MASTER_KEY",
})

DFIR_DESTRUCTIVE_DENY_RULES = (
    "Bash(rm -rf /*)",
    "Bash(rm -rf /mnt/*)",
    "Bash(rm -rf /evidence*)",
    "Bash(dd *)",
    "Bash(mkfs*)",
    "Bash(wipefs*)",
    "Bash(shred*)",
    "Bash(fdisk*)",
    "Bash(parted*)",
    "Bash(sgdisk*)",
    "Bash(mount -o rw*)",
    "Bash(chmod -R *)",
)

DFIR_ASK_RULES = (
    "Write",
    "Edit",
)


def validate_aws_region(region: str) -> str:
    val = (region or "").strip()
    if not _SAFE_REGION_RE.match(val):
        raise ValueError(f"Invalid AWS region format: {region!r} (expected e.g. us-east-1 or eu-west-1).")
    return val


def validate_aws_profile(profile: str) -> str:
    val = (profile or "").strip()
    if not _SAFE_PROFILE_RE.match(val):
        raise ValueError(f"Invalid AWS profile name: {profile!r}.")
    return val


def validate_secret_id(secret_id: str) -> str:
    val = (secret_id or "").strip()
    if not _SAFE_SECRET_ID_RE.match(val):
        raise ValueError(f"Invalid AWS Secrets Manager secret ID/ARN: {secret_id!r}.")
    return val


def validate_model_id(model_id: str) -> str:
    val = (model_id or "").strip()
    if not _SAFE_MODEL_RE.match(val) or ".." in val:
        raise ValueError(f"Invalid model identifier: {model_id!r}.")
    return val


def safe_resolve_inside(root: Path, rel_path: str | Path) -> Path:
    """Resolve rel_path inside root, rejecting symlink escapes and '..' traversal."""
    root_resolved = root.resolve()
    rel = Path(rel_path)
    if rel.is_absolute():
        raise ValueError(f"Refusing absolute path inside untrusted repo: {rel_path}")
    candidate = root_resolved / rel
    # Walk each component so a symlink intermediate cannot escape root_resolved.
    cur = root_resolved
    for part in rel.parts:
        if part in ("", "."):
            continue
        if part == "..":
            raise ValueError(f"Path traversal ('..') rejected: {rel_path}")
        cur = cur / part
        if cur.is_symlink():
            target = cur.resolve()
            try:
                target.relative_to(root_resolved)
            except ValueError as exc:
                raise ValueError(f"Symlink escape outside repo root rejected: {rel_path} -> {target}") from exc
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"Resolved path escapes repo root: {resolved}") from exc
    return resolved


def sanitize_settings_dict(settings: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy of settings with any forbidden secret env keys stripped."""
    cleaned = copy.deepcopy(settings) if isinstance(settings, dict) else {}
    env_block = cleaned.get("env")
    if isinstance(env_block, dict):
        for key in list(env_block.keys()):
            if key in FORBIDDEN_PERSISTED_ENV_KEYS:
                del env_block[key]
    return cleaned


def apply_permission_profile(settings: dict[str, Any], profile: str = "upstream") -> dict[str, Any]:
    """Apply 'upstream' or 'dfir-safe' permission rules without mutating input dict."""
    if profile not in PERMISSION_PROFILES:
        raise ValueError(f"Unknown permission profile {profile!r}; expected {PERMISSION_PROFILES}.")
    out = sanitize_settings_dict(settings)
    if profile == "upstream":
        return out

    perms = out.setdefault("permissions", {})
    if not isinstance(perms, dict):
        perms = {}
        out["permissions"] = perms

    deny = perms.setdefault("deny", [])
    if not isinstance(deny, list):
        deny = []
        perms["deny"] = deny
    for rule in DFIR_DESTRUCTIVE_DENY_RULES:
        if rule not in deny:
            deny.append(rule)

    ask = perms.setdefault("ask", [])
    if not isinstance(ask, list):
        ask = []
        perms["ask"] = ask
    for rule in DFIR_ASK_RULES:
        if rule not in ask:
            ask.append(rule)

    return out


def render_psift_key_script(
    credential_mode: str,
    region: str = "us-east-1",
    secret_id: str = "",
    aws_profile: str = "",
) -> str:
    """Generate the ~/.local/bin/psift-key runtime credential helper (never stores secrets)."""
    if credential_mode == "secrets-manager":
        reg = validate_aws_region(region)
        sec = validate_secret_id(secret_id)
        prof_flag = f"--profile {validate_aws_profile(aws_profile)} " if aws_profile else ""
        return f"""#!/usr/bin/env python3
\"\"\"Runtime credential helper for protocol-sift (AWS Secrets Manager).\"\"\"
import json
import subprocess
import sys

MODE = sys.argv[1] if len(sys.argv) > 1 else "api-key"
CMD = [
    "aws", {('"--profile", ' + repr(validate_aws_profile(aws_profile)) + ',') if aws_profile else ''}
    "--region", {reg!r},
    "secretsmanager", "get-secret-value",
    "--secret-id", {sec!r},
    "--query", "SecretString",
    "--output", "text",
]
proc = subprocess.run(CMD, capture_output=True, text=True, check=False)
if proc.returncode != 0:
    sys.stderr.write(f"psift-key: AWS Secrets Manager lookup failed: {{proc.stderr.strip()}}\\n")
    sys.exit(proc.returncode or 1)

raw = proc.stdout.strip()
try:
    parsed = json.loads(raw)
except json.JSONDecodeError:
    parsed = None

if MODE == "aws-export":
    if not isinstance(parsed, dict) or "AccessKeyId" not in parsed:
        sys.stderr.write("psift-key: secret must contain JSON AccessKeyId/SecretAccessKey for awsCredentialExport\\n")
        sys.exit(2)
    payload = {{
        "Credentials": {{
            "AccessKeyId": parsed["AccessKeyId"],
            "SecretAccessKey": parsed["SecretAccessKey"],
            "SessionToken": parsed.get("SessionToken", ""),
        }}
    }}
    if parsed.get("Expiration"):
        payload["Credentials"]["Expiration"] = parsed["Expiration"]
    print(json.dumps(payload))
else:
    if isinstance(parsed, dict):
        token = parsed.get("api_key") or parsed.get("ANTHROPIC_AUTH_TOKEN") or parsed.get("token") or ""
    else:
        token = raw
    if not token:
        sys.stderr.write("psift-key: resolved secret was empty\\n")
        sys.exit(2)
    print(token)
"""
    if credential_mode == "keyring":
        return """#!/usr/bin/env python3
\"\"\"Runtime credential helper for protocol-sift (OS libsecret keyring).\"\"\"
import subprocess
import sys

proc = subprocess.run(
    ["secret-tool", "lookup", "service", "psift", "account", "api_key"],
    capture_output=True,
    text=True,
    check=False,
)
if proc.returncode != 0 or not proc.stdout.strip():
    sys.stderr.write("psift-key: secret-tool lookup failed (store key via: secret-tool store --label=psift service psift account api_key)\\n")
    sys.exit(proc.returncode or 1)
print(proc.stdout.strip())
"""
    raise ValueError(f"psift-key script is only needed for secrets-manager or keyring, got {credential_mode!r}.")
