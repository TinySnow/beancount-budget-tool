"""Exercise the frozen CLI from a Unicode directory outside the checkout."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def run(binary: Path, *args: str, code: int = 0, cwd: Path) -> str:
    environment = os.environ.copy()
    for key in ("PYTHONHOME", "PYTHONPATH"):
        environment.pop(key, None)
    environment["PATH"] = (
        str(Path(os.environ["SystemRoot"]) / "System32")
        if os.name == "nt"
        else "/usr/bin:/bin"
    )
    result = subprocess.run(
        [str(binary), *args],
        cwd=cwd,
        env=environment,
        capture_output=True,
        encoding="utf-8",
        timeout=120,
    )
    if result.returncode != code:
        raise AssertionError(
            f"{args}: exit {result.returncode}\n{result.stdout}\n{result.stderr}"
        )
    return result.stdout


def main() -> None:
    executable = Path(sys.argv[1]).resolve()
    onedir = "--onedir" in sys.argv[2:]
    source = Path(__file__).resolve().parents[1]
    with TemporaryDirectory(prefix="budget-tool-smoke-") as temporary:
        directory = (Path(temporary) / "独立运行 空格").resolve()
        directory.mkdir()
        binary = directory / executable.name
        if onedir:
            shutil.copytree(executable.parent, directory, dirs_exist_ok=True)
        else:
            shutil.copy2(executable, binary)

        run(binary, "--help", cwd=directory)
        run(
            binary,
            "report",
            "--config",
            str(source / "examples/example_01/config.yml"),
            "--month",
            "2026-10",
            cwd=directory,
        )
        run(
            binary,
            "issues",
            "--config",
            str(source / "examples/example_01/config.yml"),
            "--month",
            "2026-10",
            cwd=directory,
        )
        payload = json.loads(
            run(
                binary,
                "export",
                "--config",
                str(source / "examples/example_01/config.yml"),
                "--month",
                "2026-10",
                cwd=directory,
            )
        )
        assert payload["status"] == "certified", payload
        print("Standalone smoke passed.")


if __name__ == "__main__":
    main()
