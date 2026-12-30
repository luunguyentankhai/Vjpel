"""Run read_doc on every document in tasks/, inside the task base image and without network, as in round 2.

Needs Docker, no tokens. Run: make check-docs"""

import asyncio
import json
import sys
import time
from collections import Counter
from pathlib import Path

from harbor.environments.base import ExecResult

from vjpel.config import Config
from vjpel.container import Container
from vjpel.tools import Toolbox

ROOT = Path(__file__).parent.parent
SUFFIXES = {".pdf", ".xlsx", ".docx", ".xml", ".csv", ".txt", ".json", ".log", ".png", ".jpg"}
PARALLEL = 8


class DockerEnvironment:
    """The parts of Harbor's environment that the harness uses, on one container of our own."""

    async def start(self, image: str) -> None:
        mount = f"{ROOT / 'tasks'}:/tasks:ro"
        started = await self._docker("run", "-d", "--rm", "--network", "none", "-v", mount, image, "sleep", "900")
        assert started.return_code == 0, started.stderr
        self.name = started.stdout.strip()

    async def stop(self) -> None:
        await self._docker("kill", self.name)

    async def upload_file(self, source_path: Path, target_path: str) -> None:
        copied = await self._docker("cp", str(source_path), f"{self.name}:{target_path}")
        assert copied.return_code == 0, copied.stderr

    async def exec(self, command: str, timeout_sec: int | None = None) -> ExecResult:
        return await asyncio.wait_for(self._docker("exec", self.name, "bash", "-c", command), timeout_sec)

    @staticmethod
    async def _docker(*args: str) -> ExecResult:
        pipe = asyncio.subprocess.PIPE
        process = await asyncio.create_subprocess_exec("docker", *args, stdout=pipe, stderr=pipe)
        out, err = await process.communicate()
        return ExecResult(stdout=out.decode(), stderr=err.decode(), return_code=process.returncode)


async def main() -> int:
    image = next(line for line in (ROOT / "IMAGES.txt").read_text().splitlines() if "env-base" in line)
    paths = sorted(p for p in ROOT.glob("tasks/*/*/environment/**/*") if p.suffix.lower() in SUFFIXES and p.is_file())
    environment = DockerEnvironment()
    await environment.start(image)
    counts, failed, gate = Counter(), [], asyncio.Semaphore(PARALLEL)
    try:
        await Container.install(environment)
        container = Container(environment, time.monotonic() + 800, Config.shell_timeout, Config.max_output)
        box = Toolbox(container, Config.session_path)

        async def check(path: Path) -> None:
            async with gate:
                result = await box.call("read_doc", json.dumps({"path": f"/{path.relative_to(ROOT)}"}))
            counts[path.suffix.lower()] += 1
            counts["with images"] += bool(result.image_urls)
            if result.text.startswith("LỖI") or not result.text.strip():
                failed.append(f"{path.relative_to(ROOT)}: {result.text[:300]}")

        await asyncio.gather(*map(check, paths))
    finally:
        await environment.stop()
    print(dict(counts), f"{len(failed)} lỗi", *failed[:10], sep="\n")
    return bool(failed)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
