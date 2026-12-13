# -*- mode: python -*-
# PyInstaller build recipe for OmniClicker.
#   Fast-starting folder build (default):  python -m PyInstaller OmniClicker.spec
#   Single portable .exe (slower start):   set OC_ONEFILE=1 && python -m PyInstaller OmniClicker.spec
import os

ONEFILE = os.environ.get("OC_ONEFILE", "0") == "1"
here = os.path.abspath(SPECPATH)

a = Analysis(
    [os.path.join(here, "omniclicker.py")],
    pathex=[here],
    hiddenimports=["pynput.keyboard._win32", "pynput.mouse._win32", "pystray._win32"],
    excludes=["matplotlib", "scipy", "pandas", "PIL.AvifImagePlugin", "PIL._avif"],
)
# Drop big binaries the app never uses (video decoding, AVIF images).
DROP = ("opencv_videoio_ffmpeg", "_avif")
a.binaries = [b for b in a.binaries if not any(d in os.path.basename(b[0]).lower() for d in DROP)]

pyz = PYZ(a.pure)
icon = os.path.join(here, "icon.ico")

if ONEFILE:
    exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name="OmniClicker", console=False, icon=icon, upx=False)
else:
    exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="OmniClicker", console=False, icon=icon, upx=False)
    coll = COLLECT(exe, a.binaries, a.datas, name="OmniClicker", upx=False)
