from src.utils.transcription_providers import _linux_capacity


def test_whisper_respects_parent_cpu_and_child_memory_limits(tmp_path):
    proc = tmp_path / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "meminfo").write_text("MemAvailable: 8388608 kB\n")
    (proc / "self/cgroup").write_text("0::/app/worker\n")
    root = tmp_path / "cgroup"
    worker = root / "app/worker"
    worker.mkdir(parents=True)
    (worker / "cpu.max").write_text("max 100000\n")
    (worker.parent / "cpu.max").write_text("250000 100000\n")
    (worker / "memory.max").write_text(str(2 * 1024**3))
    (worker / "memory.current").write_text(str(768 * 1024**2))
    (worker.parent / "memory.max").write_text("max\n")

    assert _linux_capacity(8, proc, root) == (2, 1280 * 1024**2)
