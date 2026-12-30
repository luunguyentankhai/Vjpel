"""Run read_pdf and read_excel on every file in tasks/, with local commands standing in for the container.
Needs poppler-utils and openpyxl on this machine. Run: python -m vjpel.check_documents"""

import asyncio
import subprocess
import time
from pathlib import Path

from harbor.environments.base import ExecResult

from vjpel.tools import Toolbox


class LocalEnvironment:
    async def exec(self, command: str, timeout_sec: int | None = None) -> ExecResult:
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, timeout=timeout_sec)
        return ExecResult(stdout=done.stdout, stderr=done.stderr, return_code=done.returncode)


async def main() -> None:
    box = Toolbox(LocalEnvironment(), time.monotonic() + 3600, shell_timeout=90, max_output=12_000)
    failed, counts = [], {"xlsx": 0, "pdf": 0, "scanned": 0}
    for path in sorted(Path("tasks").rglob("*.xlsx")):
        result = await box.call("read_excel", f'{{"path": "{path}", "sheet": "", "start_row": "1"}}')
        counts["xlsx"] += 1
        if result.text.startswith("LỖI"):
            failed.append((path, result.text))
    for path in sorted(Path("tasks").rglob("*.pdf")):
        result = await box.call("read_pdf", f'{{"path": "{path}", "pages": "", "mode": "auto"}}')
        counts["pdf"] += 1
        counts["scanned"] += bool(result.image_urls)
        if result.text.startswith("LỖI"):
            failed.append((path, result.text))
    print(counts, f"{len(failed)} lỗi")
    for path, text in failed[:10]:
        print(path, text[:300])
    assert not failed


if __name__ == "__main__":
    asyncio.run(main())
