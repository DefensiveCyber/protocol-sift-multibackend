"""Idempotent Agent Skills (agentskills.io) YAML frontmatter parser and injector."""

from __future__ import annotations

import re
from typing import Optional


DEFAULT_SKILL_DESCRIPTIONS: dict[str, str] = {
    "memory-analysis": "Analyze volatile memory dumps using Volatility 3 plugins, process trees, network artifacts, and symbol resolution on SIFT.",
    "plaso-timeline": "Generate and filter forensic super-timelines with log2timeline.py, psort.py, and pinfo.py.",
    "sleuthkit": "Perform disk image and filesystem forensics using The Sleuth Kit (mmls, fls, icat, mactime, tsk_recover, ewfmount).",
    "windows-artifacts": "Triage Windows event logs, MFT, registry hives, Amcache, and Shimcache using Eric Zimmerman tools.",
    "yara-hunting": "Run YARA rule scans and indicator-of-compromise sweeps across forensic artifacts and memory dumps.",
}

_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?", re.DOTALL)
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def normalize_skill_name(raw_name: str) -> str:
    """Normalize a skill directory name to agentskills.io lowercase hyphenated slug."""
    slug = re.sub(r"[^a-z0-9]+", "-", (raw_name or "").strip().lower()).strip("-")
    if not slug:
        raise ValueError(f"Cannot derive valid skill slug from {raw_name!r}.")
    return slug[:64]


def _yaml_quote(value: str) -> str:
    """Safely single-line double-quote a YAML scalar string."""
    cleaned = " ".join((value or "").split())
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _extract_first_paragraph(body: str, skill_name: str) -> str:
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("```") or stripped.startswith("---"):
            continue
        if stripped.startswith("- ") or stripped.startswith("* "):
            stripped = stripped[2:].strip()
        if len(stripped) >= 12:
            return stripped[:240]
    return DEFAULT_SKILL_DESCRIPTIONS.get(
        skill_name,
        f"Forensic analysis workflow skill for {skill_name} on SANS SIFT.",
    )


def parse_frontmatter(markdown: str) -> tuple[dict[str, str], str]:
    """Parse minimal key: value YAML frontmatter if present; return (fields, body)."""
    match = _FRONTMATTER_RE.match(markdown)
    if not match:
        return {}, markdown
    raw_yaml = match.group(1)
    body = markdown[match.end():]
    fields: dict[str, str] = {}
    for line in raw_yaml.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or ":" not in s:
            continue
        key, val = s.split(":", 1)
        k = key.strip()
        v = val.strip()
        if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
            v = v[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        fields[k] = v
    return fields, body


def validate_frontmatter(markdown: str) -> list[str]:
    """Return a list of validation errors (empty list if valid agentskills.io frontmatter)."""
    errors: list[str] = []
    fields, _ = parse_frontmatter(markdown)
    if not fields:
        return ["Missing YAML frontmatter block (--- ... ---)."]
    name = fields.get("name", "")
    desc = fields.get("description", "")
    if not name:
        errors.append("Frontmatter missing required 'name' field.")
    elif not _SLUG_RE.match(name) or len(name) > 64:
        errors.append(f"Frontmatter 'name' ({name!r}) must be lowercase alphanumeric + hyphens (max 64 chars).")
    if not desc or len(desc.strip()) < 5:
        errors.append("Frontmatter missing non-empty 'description' field.")
    return errors


def ensure_skill_frontmatter(
    markdown: str,
    skill_dir_name: str,
    override_description: Optional[str] = None,
) -> str:
    """Idempotently ensure valid agentskills.io YAML frontmatter on SKILL.md content."""
    slug = normalize_skill_name(skill_dir_name)
    fields, body = parse_frontmatter(markdown)

    existing_desc = fields.get("description", "").strip()
    description = (
        override_description
        or existing_desc
        or DEFAULT_SKILL_DESCRIPTIONS.get(slug)
        or _extract_first_paragraph(body, slug)
    )

    ordered: dict[str, str] = {"name": slug, "description": description}
    for k, v in fields.items():
        if k not in ordered:
            ordered[k] = v

    yaml_lines = ["---"]
    for k, v in ordered.items():
        yaml_lines.append(f"{k}: {_yaml_quote(v)}")
    yaml_lines.append("---")

    body_clean = body.lstrip("\r\n")
    return "\n".join(yaml_lines) + "\n\n" + body_clean.rstrip() + "\n"
