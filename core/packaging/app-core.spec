# PyInstaller recipe for the trading core (T25): one folder with app-core.exe and everything it needs, so the PC
# that runs it needs no Python. Built by scripts/build.ps1. One folder, not one file: a one-file program unpacks
# itself to a temp folder at every start, which is slower and is what antivirus programs distrust most.
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

CORE = Path(SPECPATH).parent

a = Analysis(
    [str(CORE / "packaging" / "entry.py")],
    pathex=[str(CORE)],
    datas=[
        (str(CORE / "content"), "content"),
        (str(CORE / "app" / "strategies" / "cards"), "app/strategies/cards"),
        (str(CORE.parent / "desktop" / "dist"), "ui"),  # the panel, served in server mode
        (str(CORE.parent / "bridges" / "mt4"), "bridges/mt4"),  # the helper the app puts into MetaTrader 4
        (os.environ["TC_BUILD_INFO"], "."),  # build.json: version and code hash, written by build.ps1
        # phone alerts: apprise looks for its services as files in its own folder
        *collect_data_files("apprise", include_py_files=True, excludes=["**/i18n/**"]),
    ],
    # modules the app loads by name or only when a feature is switched on
    hiddenimports=["MetaTrader5", "keyring.backends.Windows", "tzdata", *collect_submodules("apprise")],
    excludes=[
        "tkinter", "matplotlib", "IPython", "pytest", "_pytest", "hypothesis", "mypy", "mypyc", "pip", "setuptools",
        "PyInstaller", "pygments", "narwhals", "polars", "pyarrow.tests", "pandas.tests", "numpy.tests", "PIL",
        "pyarrow.flight", "pyarrow.substrait", "pyarrow.gandiva", "pyarrow.orc",
    ],  # fmt: skip
    noarchive=False,
)


def unwanted(name: str) -> bool:
    n = name.replace("\\", "/").lower()
    return (
        "/tests/" in n
        or n.endswith((".pdb", ".lib", ".hpp", ".h", ".pyx", ".pxd"))
        or any(k in n for k in ("arrow_flight", "arrow_substrait", "/gandiva"))
    )


a.binaries = [b for b in a.binaries if not unwanted(b[0])]
a.datas = [d for d in a.datas if not unwanted(d[0])]

pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="app-core",
    console=True,  # it speaks to the window over stdout; the window starts it without a console
    upx=False,  # compressed programs trigger antivirus warnings
    icon=str(CORE.parent / "desktop" / "src-tauri" / "icons" / "icon.ico"),
)
COLLECT(exe, a.binaries, a.datas, name="app-core", upx=False)
