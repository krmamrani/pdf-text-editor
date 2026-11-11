# -*- mode: python ; coding: utf-8 -*-
# PyInstaller recipe for the one-file Windows build.
#   python -m PyInstaller --noconfirm --clean --distpath dist_onefile --workpath work "installer/PDF Text Editor.spec"
# Copy dist_onefile/PDF Text Editor.exe to download/, then build the installer.
# The exe is NOT code-signed.
import os
import re

ROOT = os.path.dirname(SPECPATH)
PKG = os.path.join(ROOT, "pdf_text_editor")
ICON = os.path.join(PKG, "icon.ico")

with open(os.path.join(PKG, "__init__.py"), encoding="utf-8") as f:
    VERSION = re.search(r'__version__\s*=\s*"([^"]+)"', f.read()).group(1)
nums = [int(n) for n in re.findall(r"\d+", VERSION)[:3]] + [0, 0, 0]
NUMS = tuple(nums[:3]) + (0,)

version_file = os.path.join(workpath, "version_info.txt")
os.makedirs(workpath, exist_ok=True)
with open(version_file, "w", encoding="utf-8") as f:
    f.write(f"""VSVersionInfo(
  ffi=FixedFileInfo(filevers={NUMS}, prodvers={NUMS}, mask=0x3f, flags=0x0, OS=0x40004,
                    fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[
    StringFileInfo([StringTable('040904B0', [
      StringStruct('FileDescription', 'PDF Text Editor'),
      StringStruct('FileVersion', '{VERSION}'),
      StringStruct('InternalName', 'PDF Text Editor'),
      StringStruct('OriginalFilename', 'PDF Text Editor.exe'),
      StringStruct('ProductName', 'PDF Text Editor'),
      StringStruct('ProductVersion', '{VERSION}')])]),
    VarFileInfo([VarStruct('Translation', [1033, 1200])])
  ]
)
""")

a = Analysis(
    [os.path.join(ROOT, "run_editor.py")],
    pathex=[ROOT],
    binaries=[],
    datas=[(ICON, ".")],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pymupdf.layout", "pymupdf4llm", "onnxruntime", "numpy", "matplotlib", "pandas"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="PDF Text Editor",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=[ICON],
    version=version_file,
)
