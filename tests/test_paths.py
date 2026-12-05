import sys

from app import paths
from app.config import Settings
from app.services.key_pool import KeyPool


def test_source_paths_are_independent_of_cwd(tmp_path, monkeypatch):
    monkeypatch.delattr(sys, 'frozen', raising=False)
    monkeypatch.chdir(tmp_path)
    root = paths.user_dir()
    assert root == paths.resource_path('')
    assert paths.resource_path('app/templates/base.html').is_file()
    assert Settings.for_tests(DATA_DIR='data').DATA_DIR == root / 'data'
    assert KeyPool(Settings.for_tests()).env_path == root / '.env'


def test_frozen_resources_and_writable_configuration(tmp_path, monkeypatch):
    bundle = tmp_path / '_internal'
    executable = tmp_path / 'portable' / 'Listing.exe'
    executable.parent.mkdir()
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(sys, '_MEIPASS', str(bundle), raising=False)
    monkeypatch.setattr(sys, 'executable', str(executable))
    monkeypatch.chdir(tmp_path)
    assert paths.resource_path('app/migrations') == bundle / 'app/migrations'
    assert paths.resource_path('prompts') == bundle / 'prompts'
    assert paths.user_dir() == executable.parent
    (executable.parent / '.env').write_text('APP_RPM=7\nDATA_DIR=custom-data\n', encoding='utf-8')
    cfg = Settings()
    assert cfg.APP_RPM == 7
    assert cfg.DATA_DIR == executable.parent / 'custom-data'
    assert KeyPool(cfg).env_path == executable.parent / '.env'
