# -*- mode: python ; coding: utf-8 -*-
# 新版打包配置：捆绑 profiles/config/fonts/static；不捆绑 models（1.8G，ASR/OCR 需要时另行放置）。

block_cipher = None

datas = [
    ('profiles/*.json', 'profiles'),
    ('config/*.txt', 'config'),
    ('config/*.json', 'config'),
    ('config/*.ini', 'config'),
    ('fonts/*.ttf', 'fonts'),
    ('fonts/*.otf', 'fonts'),
    ('static/*', 'static'),
    ('logo.ico', '.'),
]

hiddenimports = [
    'PyQt6.QtCore', 'PyQt6.QtGui', 'PyQt6.QtWidgets',
]

a = Analysis(['main.py'],
             pathex=[],
             binaries=[],
             datas=datas,
             hiddenimports=hiddenimports,
             hookspath=[],
             hooksconfig={},
             runtime_hooks=[],
             excludes=['torch', 'transformers', 'tkinter', 'matplotlib', 'scipy',
                       'pandas', 'pytest', 'PyQt5', 'PySide6'],
             win_no_prefer_redirects=False,
             win_private_assemblies=False,
             cipher=block_cipher,
             noarchive=False)
pyz = PYZ(a.pure, a.zipped_data,
          cipher=block_cipher)

exe = EXE(pyz,
          a.scripts,
          a.binaries,
          a.zipfiles,
          a.datas,
          [],
          exclude_binaries=True,
          name='AutoSubtitle',
          debug=False,
          bootloader_ignore_signals=False,
          strip=False,
          upx=False,
          upx_exclude=[],
          runtime_tmpdir=None,
          console=True,
          disable_windowed_traceback=False,
          target_arch=None,
          codesign_identity=None,
          entitlements_file=None, icon='logo.ico')


coll = COLLECT(exe,
               a.binaries,
               a.zipfiles,
               a.datas,
               strip=False,
               upx=False,
               upx_exclude=[],
               name='AutoSubtitle')
