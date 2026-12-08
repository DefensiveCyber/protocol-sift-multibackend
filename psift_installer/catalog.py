"""Backend definitions, hardware tiers, US/EU model catalog, and origin filtering."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from .hardware import HardwareInfo


ALLOWED_BACKENDS = ("bedrock", "ollama", "airgap")
DISALLOWED_PUBLIC_BACKENDS = ("anthropic",)

# Approved US/EU Bedrock inference providers by default.
US_EU_BEDROCK_PROVIDERS = frozenset({
    "anthropic",
    "amazon",
    "meta",
    "mistral ai",
    "mistral",
    "openai",
    "cohere",
    "ai21 labs",
    "ai21",
    "stability ai",
})

# Providers and model families blocked by default under US/EU provenance policy.
NON_US_EU_PATTERNS = (
    r"qwen",
    r"deepseek",
    r"yi[-_:/]",
    r"^yi$",
    r"baichuan",
    r"chatglm",
    r"glm[-_0-9]",
    r"^glm$",
    r"zhipu",
    r"internlm",
    r"minimax",
    r"moonshot",
    r"kimi",
    r"hunyuan",
    r"ernie",
    r"doubao",
    r"bytedance",
    r"seed[-_]",
    r"stepfun",
    r"skywork",
    r"aquila",
    r"bailing",
    r"telechat",
    r"sensechat",
)
_NON_US_EU_RE = re.compile("|".join(NON_US_EU_PATTERNS), re.IGNORECASE)

# Claude Code enforces a 100k minimum floor on CLAUDE_CODE_AUTO_COMPACT_WINDOW,
# and CLAUDE_AUTOCOMPACT_PCT_OVERRIDE is a percentage of that active window (not 200k).
CLAUDE_CODE_COMPACT_FLOOR = 100_000


@dataclass(frozen=True)
class LocalModelSpec:
    tag: str
    vendor: str
    origin: str
    min_vram_gb: int
    approx_weights_gb: float
    default_ctx: int
    tier: str
    notes: str

    def to_dict(self) -> dict:
        return {
            "tag": self.tag,
            "vendor": self.vendor,
            "origin": self.origin,
            "min_vram_gb": self.min_vram_gb,
            "approx_weights_gb": self.approx_weights_gb,
            "default_ctx": self.default_ctx,
            "tier": self.tier,
            "notes": self.notes,
        }


LOCAL_MODEL_CATALOG: tuple[LocalModelSpec, ...] = (
    LocalModelSpec(
        tag="phi4-mini",
        vendor="Microsoft",
        origin="US",
        min_vram_gb=8,
        approx_weights_gb=2.5,
        default_ctx=32768,
        tier="8gb",
        notes="Default for 8 GB GPUs (RTX 2080 / 4060 Laptop): supports Ollama tools and fits 32K ctx cleanly.",
    ),
    LocalModelSpec(
        tag="llama3.1:8b",
        vendor="Meta",
        origin="US",
        min_vram_gb=8,
        approx_weights_gb=4.9,
        default_ctx=24576,
        tier="8gb",
        notes="8B US model with native Ollama tools; fits 8 GB cards at 24K ctx with q8_0 KV cache.",
    ),
    LocalModelSpec(
        tag="granite3.3:8b",
        vendor="IBM",
        origin="US",
        min_vram_gb=8,
        approx_weights_gb=4.9,
        default_ctx=24576,
        tier="8gb",
        notes="8B US enterprise model with native Ollama tools and 128K training window.",
    ),
    LocalModelSpec(
        tag="mistral:7b",
        vendor="Mistral AI",
        origin="EU",
        min_vram_gb=8,
        approx_weights_gb=4.1,
        default_ctx=24576,
        tier="8gb",
        notes="EU 7B model with native Ollama tools; baseline triage only.",
    ),
    LocalModelSpec(
        tag="gpt-oss:20b",
        vendor="OpenAI",
        origin="US",
        min_vram_gb=16,
        approx_weights_gb=13.8,
        default_ctx=32768,
        tier="16gb",
        notes="Default for 16 GB and 24 GB (verified 100% GPU at 32K ctx on RTX 3090 Ti; supports tools).",
    ),
    LocalModelSpec(
        tag="mistral-nemo",
        vendor="Mistral AI",
        origin="EU",
        min_vram_gb=16,
        approx_weights_gb=7.1,
        default_ctx=32768,
        tier="16gb",
        notes="12B EU/NVIDIA model with native Ollama tools and ample KV headroom on 16-24 GB GPUs.",
    ),
    LocalModelSpec(
        tag="mistral-small3.2",
        vendor="Mistral AI",
        origin="EU",
        min_vram_gb=32,
        approx_weights_gb=15.0,
        default_ctx=32768,
        tier="32gb",
        notes="24B dense EU model; needs >= 32 GB VRAM at 32K ctx (24 GB display cards OOM on KV cache).",
    ),
    LocalModelSpec(
        tag="devstral",
        vendor="Mistral AI",
        origin="EU",
        min_vram_gb=32,
        approx_weights_gb=14.5,
        default_ctx=32768,
        tier="32gb",
        notes="Agentic 24B dense EU CLI model; needs >= 32 GB VRAM at 24K-32K ctx.",
    ),
    LocalModelSpec(
        tag="gpt-oss:120b",
        vendor="OpenAI",
        origin="US",
        min_vram_gb=80,
        approx_weights_gb=65.0,
        default_ctx=131072,
        tier="80gb",
        notes="Flagship US open-weight model for 80 GB+ VRAM or high-RAM workstations.",
    ),
)

CATALOG_BY_TAG = {m.tag: m for m in LOCAL_MODEL_CATALOG}


@dataclass(frozen=True)
class ContextRecommendation:
    ollama_ctx: int
    auto_compact_window: int
    autocompact_pct_override: Optional[int]
    kv_cache_type: str
    flash_attention: bool
    note: str


def validate_backend(backend: str) -> str:
    norm = (backend or "").strip().lower()
    if norm in DISALLOWED_PUBLIC_BACKENDS:
        raise ValueError(
            "Backend 'anthropic' (direct public Anthropic API) is disabled by security policy. "
            "Use 'bedrock', 'ollama', or 'airgap'."
        )
    if norm not in ALLOWED_BACKENDS:
        raise ValueError(f"Unsupported backend {backend!r}. Expected one of: {', '.join(ALLOWED_BACKENDS)}.")
    return norm


def is_model_origin_allowed(model_id: str, provider_name: str = "", allow_any_provider: bool = False) -> bool:
    """Enforce US/EU origin filter unless allow_any_provider is True."""
    if allow_any_provider:
        return True
    cleaned_id = (model_id or "").strip().lower()
    # Strip registry / org prefixes such as hf.co/org/model
    leaf = cleaned_id.split("/")[-1]
    if _NON_US_EU_RE.search(cleaned_id) or _NON_US_EU_RE.search(leaf):
        return False
    if provider_name:
        prov_norm = provider_name.strip().lower()
        if _NON_US_EU_RE.search(prov_norm):
            return False
        if prov_norm not in US_EU_BEDROCK_PROVIDERS:
            return False
    return True


def select_tier_and_default_model(hw: HardwareInfo) -> tuple[str, LocalModelSpec]:
    """Choose hardware tier and default US/EU local model from detected GPU VRAM or RAM."""
    mem = hw.effective_memory_gb
    # Allow ~3-5% headroom below nominal GiB (e.g. RTX 3090 Ti reports 23.99 GiB).
    if mem >= 78.0:
        return "80gb", CATALOG_BY_TAG["gpt-oss:120b"]
    if mem >= 23.0:
        return "24gb", CATALOG_BY_TAG["gpt-oss:20b"]
    if mem >= 15.0:
        return "16gb", CATALOG_BY_TAG["gpt-oss:20b"]
    if mem >= 7.5:
        return "8gb", CATALOG_BY_TAG["phi4-mini"]
    raise ValueError(
        f"Detected {mem:.1f} GB effective memory ({hw.compute_mode}), below the 8 GB minimum tier. "
        "Specify --model explicitly with --allow-low-mem or use 'bedrock'."
    )


def recommend_context(
    hw: HardwareInfo,
    model_tag: str = "",
    explicit_ctx: Optional[int] = None,
) -> ContextRecommendation:
    """Compute Ollama num_ctx + Claude Code compaction overrides to prevent silent truncation."""
    spec = CATALOG_BY_TAG.get(model_tag)
    if explicit_ctx is not None:
        if explicit_ctx < 4096 or explicit_ctx > 262144:
            raise ValueError(f"Context window {explicit_ctx} out of supported range [4096, 262144].")
        ctx = int(explicit_ctx)
    else:
        mem = hw.effective_memory_gb
        if hw.compute_mode == "cpu":
            ctx = 32768
        elif mem >= 78.0:
            ctx = 131072
        elif mem >= 23.0:
            # 24 GB display-attached GPUs (~22.7 GiB usable) OOM at 65536 with gpt-oss:20b;
            # default to 32768 (matching Ollama's own 24 GiB heuristic), overridable via --context-window.
            ctx = spec.default_ctx if spec else 32768
        elif mem >= 15.0:
            ctx = 32768
        elif mem >= 7.5:
            ctx = spec.default_ctx if spec else 32768
        else:
            ctx = 16384

    # CLAUDE_CODE_AUTO_COMPACT_WINDOW ignores values < 100000, and CLAUDE_AUTOCOMPACT_PCT_OVERRIDE
    # is evaluated as a percentage of that 100k floor. Target ~85% of Ollama's actual window
    # while staying safely above Claude Code's ~15.3k startup baseline.
    if ctx < CLAUDE_CODE_COMPACT_FLOOR:
        compact_win = CLAUDE_CODE_COMPACT_FLOOR
        pct = max(20, min(90, int(ctx * 85 / compact_win)))
        note = (
            f"Ollama ctx={ctx}; exporting CLAUDE_AUTOCOMPACT_PCT_OVERRIDE={pct}% "
            f"(~{int(compact_win * pct / 100)} tokens of {compact_win} floor)."
        )
    else:
        pct = None
        compact_win = ctx
        note = f"Ollama ctx={ctx}; CLAUDE_CODE_AUTO_COMPACT_WINDOW={ctx}."

    return ContextRecommendation(
        ollama_ctx=ctx,
        auto_compact_window=compact_win,
        autocompact_pct_override=pct,
        kv_cache_type="q8_0",
        flash_attention=True,
        note=note,
    )


def compatible_models_for_hardware(hw: HardwareInfo) -> list[dict]:
    """Return catalog entries annotated with whether they fit the detected hardware."""
    mem = hw.effective_memory_gb
    thresholds = {8: 7.5, 16: 15.0, 24: 23.0, 32: 30.0, 80: 78.0}
    out: list[dict] = []
    for spec in LOCAL_MODEL_CATALOG:
        min_req = thresholds.get(spec.min_vram_gb, float(spec.min_vram_gb))
        fits = mem >= min_req
        entry = spec.to_dict()
        entry["fits_detected_hardware"] = fits
        out.append(entry)
    return out
