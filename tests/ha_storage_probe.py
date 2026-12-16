"""Run with an installed HA Core. All mutations are confined to a temporary directory."""

import asyncio
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter_ns, process_time
from uuid import UUID

from homeassistant.util.file import write_utf8_file_atomic

from custom_components.ha_aqara_devices.safety import WINDOW, SafetyFile, digest

SENSORS = [f"fixture-{index}" for index in range(8)]
OWNER = digest(["local"])
WARMUP = 30
SAMPLES = 500


def token(cursor):
    return f"{UUID(int=1)}:{UUID(int=2)}:{cursor}:{UUID(int=cursor+10)}"


async def crash(path, stage):
    store = SafetyFile(path, asyncio.to_thread, write_utf8_file_atomic)
    journal = await store.async_load(OWNER, SENSORS)
    journal.observe(SENSORS[0], 1, historical=True)
    candidate = replace(journal.delivery, checkpoint=token(1))

    def stop(*args, **kwargs):
        if stage == "after":
            write_utf8_file_atomic(*args, **kwargs)
        os._exit(73)  # Only the isolated child, before returning to the event loop.

    store._write = stop
    await journal.commit(candidate)


def write_bytes():
    return int(Path("/proc/self/io").read_text().split("\nwrite_bytes: ")[1].split()[0])


async def probe(directory):
    for stage in ("before", "after"):
        path = directory / stage
        proc = await asyncio.to_thread(
            subprocess.run, [sys.executable, __file__, stage, str(path)], check=False, timeout=30,
        )
        assert proc.returncode == 73
        journal = await SafetyFile(path, asyncio.to_thread, write_utf8_file_atomic).async_load(OWNER, SENSORS)
        assert journal.unresolved(SENSORS[0]) == (stage == "after")
        assert journal.delivery.checkpoint == (token(1) if stage == "after" else None)
        assert journal.blocked
    print("Crash before and after atomic replacement preserved incident and receipt together")
    path = directory / "bench"
    journal = await SafetyFile(path, asyncio.to_thread, write_utf8_file_atomic).async_load(OWNER, SENSORS)
    for did in SENSORS:
        journal.observe(did, 1, receipt=digest([did]))
    window = tuple(digest([i])[:32] for i in range(WINDOW))
    cursor = 0
    for page in (1, 16):
        samples = []
        for i in range(SAMPLES + WARMUP):
            if i == WARMUP:
                start_bytes = write_bytes()
                start_cpu = process_time()
            start = perf_counter_ns()
            cursor += page
            async with journal.lock:
                await journal.commit(replace(journal.delivery, checkpoint=token(cursor), seen=window))
            if i >= WARMUP:
                samples.append((perf_counter_ns() - start) / 1e6)
        cpu = process_time() - start_cpu
        written = write_bytes() - start_bytes
        cuts = quantiles(samples, n=100)
        print(f"{page} rows/commit, {SAMPLES} commits, {path.stat().st_size} bytes, "
              f"p50/95/99 ms {median(samples):.3f}/{cuts[94]:.3f}/{cuts[98]:.3f}, "
              f"CPU ms/commit {1000*cpu/SAMPLES:.3f}, Linux write_bytes/row {written/SAMPLES/page:.1f}")
        assert path.stat().st_mode & 0o777 == 0o600


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] in ("before", "after"):
        asyncio.run(crash(Path(sys.argv[2]), sys.argv[1]))
    else:
        with TemporaryDirectory() as folder:
            asyncio.run(probe(Path(folder)))
