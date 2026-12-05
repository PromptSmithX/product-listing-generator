# Build only when requested: python -m PyInstaller --clean packaging/app.spec
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

root = Path(SPECPATH).parent
webview_datas, webview_binaries, webview_imports = collect_all('webview')
a = Analysis(
    [str(root / 'app/desktop.py')],
    pathex=[str(root)],
    binaries=webview_binaries,
    datas=webview_datas + copy_metadata('pywebview') + [
        (str(root / 'app/templates'), 'app/templates'),
        (str(root / 'app/static'), 'app/static'),
        (str(root / 'app/migrations'), 'app/migrations'),
        (str(root / 'prompts'), 'prompts'),
        (str(root / '.env.example'), '.'),
    ],
    hiddenimports=webview_imports + collect_submodules('uvicorn') + [
        'app.main', 'app.routes.pages', 'webview.platforms.edgechromium',
        'webview.platforms.winforms', 'pythonnet', 'clr', 'tzdata',
    ],
    hookspath=[], runtime_hooks=[], excludes=[], noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True,
          name='ProductListingGenerator', console=False, debug=False)
coll = COLLECT(exe, a.binaries, a.datas, name='ProductListingGenerator')
