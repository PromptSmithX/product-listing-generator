# onedir/windowed; never include repository .env or mutable user files.
from pathlib import Path
import runpy
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
runpy.run_path(str(root / 'packaging/build_assets.py'), run_name='__main__')
datas, binaries, hidden = [], [], []
for package in ('webview', 'pythonnet', 'clr_loader', 'tzdata', 'openpyxl', 'PIL',
                'google.genai', 'certifi', 'pydantic', 'pydantic_core', 'uvicorn'):
    package_data, package_bins, package_imports = collect_all(package)
    datas += package_data
    binaries += package_bins
    hidden += package_imports
datas += copy_metadata('pywebview') + copy_metadata('google-genai')
datas += [(str(root / source), dest) for source, dest in (
    ('app/templates', 'app/templates'), ('app/static', 'app/static'),
    ('app/migrations', 'app/migrations'), ('prompts', 'prompts'), ('.env.example', '.'))]
hidden += collect_submodules('app') + ['clr', 'webview.platforms.edgechromium', 'webview.platforms.winforms']
a = Analysis([str(root / 'app/desktop.py')], pathex=[str(root)],
             binaries=binaries, datas=datas, hiddenimports=hidden,
             hookspath=[], runtime_hooks=[], excludes=['pytest', 'tkinter', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6'], noarchive=False)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='ProductListingGenerator',
          console=False, debug=False, icon=str(root / 'packaging/app.ico'),
          version=str(root / 'build/version_info.txt'))
coll = COLLECT(exe, a.binaries, a.datas, name='ProductListingGenerator')
