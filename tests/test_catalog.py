import unittest

from psift_installer.catalog import (
    is_model_origin_allowed,
    recommend_context,
    select_tier_and_default_model,
    validate_backend,
)
from psift_installer.hardware import GpuDevice, HardwareInfo


class TestCatalogAndPolicy(unittest.TestCase):
    def test_anthropic_backend_rejected(self):
        with self.assertRaises(ValueError):
            validate_backend("anthropic")
        self.assertEqual(validate_backend("bedrock"), "bedrock")
        self.assertEqual(validate_backend("ollama"), "ollama")
        self.assertEqual(validate_backend("airgap"), "airgap")

    def test_origin_filter_blocks_non_us_eu_and_allows_override(self):
        for bad in ("qwen3-coder:30b", "deepseek-r1:14b", "hf.co/Qwen/Qwen2.5", "glm-4", "minimax-m1"):
            self.assertFalse(is_model_origin_allowed(bad), f"Expected blocked: {bad}")
            self.assertTrue(is_model_origin_allowed(bad, allow_any_provider=True))

        self.assertFalse(is_model_origin_allowed("us.deepseek.r1-v1:0", provider_name="DeepSeek"))
        for good in ("gpt-oss:20b", "mistral-nemo", "llama3.1:8b", "phi4-mini", "mistral-small3.2", "devstral"):
            self.assertTrue(is_model_origin_allowed(good), f"Expected allowed: {good}")

    def test_8gb_gpu_tier_rtx2080_and_4060(self):
        hw = HardwareInfo(
            gpus=(GpuDevice("NVIDIA GeForce RTX 2080", 8192),),
            total_vram_gb=8.0,
            system_ram_gb=32.0,
        )
        tier, spec = select_tier_and_default_model(hw)
        self.assertEqual(tier, "8gb")
        self.assertEqual(spec.tag, "phi4-mini")
        ctx = recommend_context(hw, model_tag=spec.tag)
        self.assertEqual(ctx.ollama_ctx, 32768)
        self.assertEqual(ctx.auto_compact_window, 100000)
        self.assertEqual(ctx.autocompact_pct_override, 27)

    def test_24gb_gpu_tier_rtx3090ti(self):
        # Real RTX 3090 Ti reports ~24564 MiB (23.99 GB) in nvidia-smi
        hw = HardwareInfo(
            gpus=(GpuDevice("NVIDIA GeForce RTX 3090 Ti", 24564),),
            total_vram_gb=23.99,
            system_ram_gb=16.0,
        )
        tier, spec = select_tier_and_default_model(hw)
        self.assertEqual(tier, "24gb")
        self.assertEqual(spec.tag, "gpt-oss:20b")
        ctx = recommend_context(hw, model_tag=spec.tag)
        self.assertEqual(ctx.ollama_ctx, 32768)
        self.assertEqual(ctx.autocompact_pct_override, 27)

    def test_80gb_gpu_tier_and_explicit_ctx_override(self):
        hw = HardwareInfo(
            gpus=(GpuDevice("NVIDIA A100 80GB", 81920),),
            total_vram_gb=80.0,
            system_ram_gb=128.0,
        )
        tier, spec = select_tier_and_default_model(hw)
        self.assertEqual(tier, "80gb")
        self.assertEqual(spec.tag, "gpt-oss:120b")
        ctx = recommend_context(hw, model_tag=spec.tag)
        self.assertEqual(ctx.ollama_ctx, 131072)
        self.assertIsNone(ctx.autocompact_pct_override)
        self.assertEqual(ctx.auto_compact_window, 131072)

        explicit = recommend_context(hw, model_tag=spec.tag, explicit_ctx=49152)
        self.assertEqual(explicit.ollama_ctx, 49152)
        self.assertIsNotNone(explicit.autocompact_pct_override)


if __name__ == "__main__":
    unittest.main()
