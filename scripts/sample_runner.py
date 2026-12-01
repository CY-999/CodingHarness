"""Sample host resources on the isolated inference runner."""
import csv
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

with Path(sys.argv[1]).open("x", newline="", buffering=1) as stream:
    writer = csv.writer(stream)
    writer.writerow(["utc", "elapsed_seconds", "free_bytes", "mem_available_kib"])
    start = time.monotonic()
    while True:
        memory = Path("/proc/meminfo").read_text().splitlines()
        available = next(int(line.split()[1]) for line in memory if line.startswith("MemAvailable:"))
        writer.writerow([datetime.now(timezone.utc).isoformat(), round(time.monotonic() - start, 2),
                         shutil.disk_usage("/").free, available])
        time.sleep(2)
