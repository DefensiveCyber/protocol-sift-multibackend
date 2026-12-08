"""AWS Bedrock model discovery and LiteLLM Converse proxy helpers."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from typing import Callable

from .catalog import is_model_origin_allowed
from .security import validate_aws_profile, validate_aws_region, validate_model_id


@dataclass(frozen=True)
class BedrockModelEntry:
    model_id: str
    provider: str
    name: str
    is_claude: bool
    is_inference_profile: bool
    requires_litellm: bool

    def to_dict(self) -> dict:
        return {
            "model_id": self.model_id,
            "provider": self.provider,
            "name": self.name,
            "is_claude": self.is_claude,
            "is_inference_profile": self.is_inference_profile,
            "requires_litellm": self.requires_litellm,
        }


def is_claude_bedrock_model(model_id: str) -> bool:
    return "anthropic.claude" in (model_id or "").lower()


def _infer_provider_from_id(model_id: str) -> str:
    low = (model_id or "").lower()
    if "anthropic" in low:
        return "Anthropic"
    if "amazon" in low:
        return "Amazon"
    if "meta" in low or "llama" in low:
        return "Meta"
    if "mistral" in low or "devstral" in low:
        return "Mistral AI"
    if "openai" in low or "gpt-oss" in low:
        return "OpenAI"
    if "cohere" in low:
        return "Cohere"
    if "ai21" in low:
        return "AI21 Labs"
    if "deepseek" in low:
        return "DeepSeek"
    if "qwen" in low:
        return "Qwen"
    return ""


def discover_bedrock_models(
    region: str,
    aws_profile: str = "",
    allow_any_provider: bool = False,
    run_fn: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> list[BedrockModelEntry]:
    """Query AWS Bedrock inference profiles and foundation models in the target region."""
    reg = validate_aws_region(region)
    base_cmd = ["aws", "--region", reg]
    if aws_profile:
        base_cmd.extend(["--profile", validate_aws_profile(aws_profile)])

    entries: dict[str, BedrockModelEntry] = {}

    # 1. Cross-region inference profiles (preferred for Claude and newer US/EU models)
    prof_cmd = [*base_cmd, "bedrock", "list-inference-profiles", "--output", "json"]
    prof_proc = run_fn(prof_cmd, capture_output=True, text=True, timeout=20, check=False)
    if prof_proc.returncode == 0 and prof_proc.stdout.strip():
        data = json.loads(prof_proc.stdout)
        for item in data.get("inferenceProfileSummaries", []):
            pid = item.get("inferenceProfileId", "")
            pname = item.get("inferenceProfileName", pid)
            status = item.get("status", "ACTIVE")
            if not pid or status != "ACTIVE":
                continue
            provider = _infer_provider_from_id(pid)
            if not allow_any_provider and pid.startswith(("apac.", "jp.", "cn.")):
                continue
            if not is_model_origin_allowed(pid, provider_name=provider, allow_any_provider=allow_any_provider):
                continue
            claude_flag = is_claude_bedrock_model(pid)
            entries[pid] = BedrockModelEntry(
                model_id=pid,
                provider=provider or "Unknown",
                name=pname,
                is_claude=claude_flag,
                is_inference_profile=True,
                requires_litellm=not claude_flag,
            )

    # 2. Foundation models in region (for on-demand models like OpenAI gpt-oss / Amazon Nova)
    fm_cmd = [
        *base_cmd,
        "bedrock",
        "list-foundation-models",
        "--by-output-modality",
        "TEXT",
        "--output",
        "json",
    ]
    fm_proc = run_fn(fm_cmd, capture_output=True, text=True, timeout=20, check=False)
    if fm_proc.returncode != 0 and prof_proc.returncode != 0:
        err = (fm_proc.stderr or prof_proc.stderr or "aws bedrock discovery failed").strip()
        raise RuntimeError(err)

    if fm_proc.returncode == 0 and fm_proc.stdout.strip():
        data = json.loads(fm_proc.stdout)
        for item in data.get("modelSummaries", []):
            mid = item.get("modelId", "")
            provider = item.get("providerName", _infer_provider_from_id(mid))
            name = item.get("modelName", mid)
            lifecycle = item.get("modelLifecycle", {}).get("status", "ACTIVE")
            if not mid or lifecycle not in ("ACTIVE", "LEGACY"):
                continue
            if not is_model_origin_allowed(mid, provider_name=provider, allow_any_provider=allow_any_provider):
                continue
            if mid not in entries:
                claude_flag = is_claude_bedrock_model(mid)
                entries[mid] = BedrockModelEntry(
                    model_id=mid,
                    provider=provider or "Unknown",
                    name=name,
                    is_claude=claude_flag,
                    is_inference_profile=False,
                    requires_litellm=not claude_flag,
                )

    return sorted(entries.values(), key=lambda e: (not e.is_claude, not e.is_inference_profile, e.model_id))


def render_litellm_bedrock_config(model_id: str, region: str) -> str:
    """Generate a loopback-only LiteLLM proxy config routing Anthropic /v1/messages to Bedrock Converse."""
    safe_model = validate_model_id(model_id)
    safe_region = validate_aws_region(region)
    # Map common Claude Code aliases plus explicit model ID to bedrock/converse/<model_id>
    target = f"bedrock/converse/{safe_model}"
    lines = [
        "model_list:",
        f"  - model_name: {safe_model}",
        "    litellm_params:",
        f"      model: {target}",
        f"      aws_region_name: {safe_region}",
        "litellm_settings:",
        "  drop_params: true",
        "  set_verbose: false",
        "general_settings:",
        "  telemetry: false",
    ]
    return "\n".join(lines) + "\n"
