# -*- mode: python ; coding: utf-8 -*-
# Spec de PyInstaller para Factura MELI.
#
# Empaqueta la app en UN SOLO ejecutable, con Python, Tkinter, cryptography,
# requests, qrcode, Pillow y fpdf2 adentro. El usuario final no instala nada:
# ni Python, ni OpenSSL, ni ninguna librería.
#
# Uso local (en la plataforma en la que quieras generar el ejecutable):
#   pip install -r requirements.txt pyinstaller
#   pyinstaller FacturaMELI.spec
#
# El .exe real de Windows se genera automáticamente en GitHub Actions
# (ver .github/workflows/build-windows.yml), porque PyInstaller no permite
# cross-compilar: para un .exe de Windows hay que correrlo en Windows.

from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = ['fpdf', 'PIL._tkinter_finder']
for paquete in ('cryptography',):
    d, b, h = collect_all(paquete)
    datas += d
    binaries += b
    hiddenimports += h

a = Analysis(
    ['app.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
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
    name='FacturaMELI',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,        # sin consola: ventana de escritorio pura
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,             # poné acá la ruta a un .ico si querés un ícono propio
)
