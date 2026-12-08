import subprocess
import unittest

from psift_installer.hardware import (
    detect_hardware,
    detect_systemd,
    detect_wsl2,
    find_nvidia_smi,
    parse_meminfo_gb,
    parse_nvidia_smi_csv,
)


class TestHardwareDetection(unittest.TestCase):
    def test_find_nvidia_smi_wsl_fallback(self):
        path = find_nvidia_smi(
            which_fn=lambda _: None,
            exists_fn=lambda p: p == "/usr/lib/wsl/lib/nvidia-smi",
        )
        self.assertEqual(path, "/usr/lib/wsl/lib/nvidia-smi")

    def test_detect_wsl2_and_non_systemd(self):
        self.assertTrue(detect_wsl2(env={"WSL_DISTRO_NAME": "Ubuntu-24.04"}, exists_fn=lambda _: False))
        self.assertTrue(
            detect_wsl2(
                env={},
                exists_fn=lambda _: False,
                read_text_fn=lambda _: "Linux version 5.15.153.1-microsoft-standard-WSL2",
            )
        )
        self.assertFalse(detect_systemd(exists_fn=lambda _: False))
        self.assertFalse(
            detect_systemd(
                exists_fn=lambda p: p == "/run/systemd/system",
                read_text_fn=lambda _: "init\n",
            )
        )
        self.assertTrue(
            detect_systemd(
                exists_fn=lambda p: p == "/run/systemd/system",
                read_text_fn=lambda _: "systemd\n",
            )
        )

    def test_parse_meminfo_and_gpu_csv(self):
        ram = parse_meminfo_gb("MemTotal:       32768000 kB\nMemFree: 1000 kB\n")
        self.assertAlmostEqual(ram, 31.25, places=2)
        gpus = parse_nvidia_smi_csv("NVIDIA GeForce RTX 3090 Ti, 24576\nNVIDIA GeForce RTX 2080, 8192\n")
        self.assertEqual(len(gpus), 2)
        self.assertEqual(gpus[0].vram_gb, 24.0)
        self.assertEqual(gpus[1].vram_gb, 8.0)

    def test_detect_hardware_wsl2_3090ti_without_systemd(self):
        def fake_run(cmd, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, stdout="NVIDIA GeForce RTX 3090 Ti, 24576\n", stderr="")

        def fake_read(path):
            if path == "/proc/meminfo":
                return "MemTotal:       16777216 kB\n"
            if path == "/proc/version":
                return "Linux version 6.6.36-microsoft-standard-WSL2"
            return ""

        hw = detect_hardware(
            run_fn=fake_run,
            read_text_fn=fake_read,
            exists_fn=lambda p: p == "/proc/sys/fs/binfmt_misc/WSLInterop",
            is_exec_fn=lambda p: p == "/usr/lib/wsl/lib/nvidia-smi",
            which_fn=lambda _: None,
            env={"WSL_DISTRO_NAME": "Ubuntu-24.04"},
        )
        self.assertTrue(hw.is_wsl2)
        self.assertFalse(hw.has_systemd)
        self.assertEqual(hw.nvidia_smi_path, "/usr/lib/wsl/lib/nvidia-smi")
        self.assertEqual(hw.total_vram_gb, 24.0)
        self.assertEqual(hw.effective_memory_gb, 24.0)
        self.assertEqual(hw.compute_mode, "gpu")
        self.assertTrue(any("systemd" in w for w in hw.warnings))


if __name__ == "__main__":
    unittest.main()
