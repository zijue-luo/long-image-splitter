# PyInstaller spec — builds a single-file Windows executable.
#   python -m PyInstaller long-image-splitter.spec
# Output: dist/long-image-splitter.exe (no Python install needed to run).

import os
import sys
import glob

block_cipher = None

# Search both the active prefix and the base prefix: in a venv built from a
# conda interpreter, sys.prefix is the venv but Tcl/Tk and conda DLLs live
# under sys.base_prefix (the conda root).
_prefixes = list(dict.fromkeys([sys.prefix, sys.base_prefix]))

# --- Make conda's shared DLLs discoverable during analysis -----------------
# Anaconda packages link against shared DLLs that live in <prefix>/Library/bin
# (tiff.dll, openjp2.dll, zlib.dll, ...). When the env isn't "activated", that
# folder is not on PATH, so PyInstaller's dependency walker silently drops them,
# yielding at runtime: ImportError: DLL load failed while importing _imaging.
# (pip-installed Pillow bundles its own DLLs, so this is a no-op there.)
for _p in _prefixes:
    for _bindir in (
        os.path.join(_p, 'Library', 'bin'),
        os.path.join(_p, 'Library', 'mingw-w64', 'bin'),
        os.path.join(_p, 'DLLs'),
    ):
        if os.path.isdir(_bindir):
            os.environ['PATH'] = _bindir + os.pathsep + os.environ.get('PATH', '')

# --- Tcl/Tk bundling fix (Anaconda layout) --------------------------------
# On Anaconda, _tkinter.pyd lives in <prefix>/DLLs but the Tcl/Tk runtime
# DLLs (tcl86t.dll, tk86t.dll) and library folders (tcl8.6, tk8.6) live under
# <prefix>/Library. PyInstaller's stock tkinter hook looks beside _tkinter.pyd
# and misses them, producing at runtime:
#   ImportError: DLL load failed while importing _tkinter
# Collect the DLLs as binaries and the script libraries as datas explicitly.
_tk_binaries = []
_tk_datas = []

for _dll in ('tcl86t.dll', 'tk86t.dll', 'tcl86.dll', 'tk86.dll'):
    for _p in _prefixes:
        for _cand in (
            os.path.join(_p, 'Library', 'bin', _dll),
            os.path.join(_p, 'DLLs', _dll),
        ):
            if os.path.isfile(_cand):
                _tk_binaries.append((_cand, '.'))
                break
        else:
            continue
        break

# Tcl/Tk script libraries — Tk needs these at init time. PyInstaller's runtime
# expects them under _tcl_data / _tk_data, which is where its hook places them.
for _p in _prefixes:
    for _libroot in (os.path.join(_p, 'Library', 'lib'), os.path.join(_p, 'tcl')):
        for _tcl in glob.glob(os.path.join(_libroot, 'tcl8.6')):
            _tk_datas.append((_tcl, '_tcl_data'))
        for _tk in glob.glob(os.path.join(_libroot, 'tk8.6')):
            _tk_datas.append((_tk, '_tk_data'))

a = Analysis(
    ['gui.py'],
    pathex=[],
    binaries=_tk_binaries,
    # Ship the bundled jpegtran (exe + dll + license) inside the build so JPEG
    # saves stay lossless on machines without libjpeg-turbo installed.
    datas=[('vendor/jpegtran', 'vendor/jpegtran')] + _tk_datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # Trim weight: these are never imported by the app.
    excludes=[
        'matplotlib', 'pytest', 'pandas', 'IPython', 'notebook',
        'tkinter.test', 'test', 'unittest',
    ],
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='long-image-splitter',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,            # GUI app: no console window
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
