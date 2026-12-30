"""Round 2 check, run inside the image by `make submission` as `python - <code.zip>`."""

import importlib
import importlib.metadata
import json
import platform
import sys
import zipfile
from pathlib import Path

from harbor.agents.base import BaseAgent

archive = zipfile.ZipFile(sys.argv[1])
names: set[str] = {name for name in archive.namelist() if not name.endswith("/")}
required = {"submission.json", "Dockerfile", "pyproject.toml", "README.md", "bao_cao_ky_thuat.pdf"}
assert required <= names, f"missing in code.zip: {required - names}"
leaked = {name for name in names if ".env" in name or "api-keys" in name}
assert not leaked, f"secret files in code.zip: {leaked}"

module, cls = json.loads(archive.read("submission.json"))["agent_import_path"].split(":")
assert issubclass(getattr(importlib.import_module(module), cls), BaseAgent), "the agent must extend BaseAgent"

package = module.split(".")[0]
in_zip: dict[str, bytes] = {name: archive.read(name) for name in names if name.startswith(f"{package}/")}
in_image: dict[str, bytes] = {str(path): path.read_bytes() for path in Path(package).rglob("*") if path.is_file()}
different = {name for name in in_zip.keys() | in_image.keys() if in_zip.get(name) != in_image.get(name)}
assert in_zip and not different, f"code.zip and image differ: {different}"

assert platform.python_version().startswith("3.12."), platform.python_version()
assert importlib.metadata.version("harbor") == "0.27.0"
print(f"OK {module}:{cls}, {len(in_zip)} files match, python {platform.python_version()}")
