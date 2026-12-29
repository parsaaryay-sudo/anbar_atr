# -*- mode: python ; coding: utf-8 -*-

a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=[],
    datas=[('web', 'web'), ('assets', 'assets')],
    hiddenimports=['jdatetime', 'openpyxl', 'socks', 'webview'],
    excludes=['streamlit', 'plotly', 'psycopg2'],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='AnbarAtr', console=False, icon='assets/icon.ico')
coll = COLLECT(exe, a.binaries, a.zipfiles, a.datas, name='AnbarAtr')
