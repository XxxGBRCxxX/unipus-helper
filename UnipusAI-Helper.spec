# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks import collect_submodules

datas = [('unipus_helper/qml', 'unipus_helper/qml'), ('D:/DeepSeek Works/_work/github-stage/unipus-helper/algorithm/unipus_algorithm', 'unipus_algorithm'), ('config.example.json', '.')]
hiddenimports = ['unipus_algorithm']
datas += collect_data_files('selenium')
hiddenimports += collect_submodules('unipus_algorithm')
hiddenimports += collect_submodules('unipus_helper')
hiddenimports += collect_submodules('selenium')
hiddenimports += collect_submodules('openai')


a = Analysis(
    ['UnipusAI_Helper.py'],
    pathex=['D:/DeepSeek Works/_work/github-stage/unipus-helper/algorithm'],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['torch', 'whisper', 'numpy'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='UnipusAI-Helper',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='UnipusAI-Helper',
)
