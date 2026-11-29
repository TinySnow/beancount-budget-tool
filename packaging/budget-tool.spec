"""PyInstaller one-file console build for Windows/macOS."""

from pathlib import Path
import os
import sys

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

root = Path(SPECPATH).parent
hidden = collect_submodules("budget_tool")
hidden += collect_submodules(
    "beancount", filter=lambda name: not name.endswith("_test")
)
hidden += collect_submodules("textual")
hidden += ["yaml"]

datas = collect_data_files("textual")
datas += collect_data_files("beancount", includes=["VERSION"])
for distribution in ("beancount-budget", "beancount", "PyYAML", "textual"):
    datas += copy_metadata(distribution)

analysis = Analysis(
    [str(root / "packaging" / "entry.py")],
    pathex=[str(root / "src")],
    datas=datas,
    hiddenimports=hidden,
    excludes=["pytest", "tests"],
)
archive = PYZ(analysis.pure)
exe = EXE(
    archive,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="budget-tool",
    console=True,
    upx=False,
    runtime_tmpdir=(
        r"%LOCALAPPDATA%\BudgetTool\Runtime"
        if sys.platform == "win32"
        else None
    ),
)
