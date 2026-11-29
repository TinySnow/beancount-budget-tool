"""PyInstaller console bundle for Windows/macOS.

BUDGET_BUNDLE_MODE=onedir builds a folder without runtime extraction.
"""

from pathlib import Path
import os

from PyInstaller.utils.hooks import (
    collect_data_files,
    collect_submodules,
    copy_metadata,
)

root = Path(SPECPATH).parent
mode = os.environ.get("BUDGET_BUNDLE_MODE", "onefile")
if mode not in {"onefile", "onedir"}:
    raise ValueError("BUDGET_BUNDLE_MODE must be onefile or onedir")
folder_bundle = mode == "onedir"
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
    [] if folder_bundle else analysis.binaries,
    [] if folder_bundle else analysis.datas,
    [],
    name="budget-tool",
    console=True,
    upx=False,
    exclude_binaries=folder_bundle,
)
if folder_bundle:
    COLLECT(
        exe,
        analysis.binaries,
        analysis.datas,
        name="budget-tool-portable",
        upx=False,
    )
