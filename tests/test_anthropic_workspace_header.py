"""A chave de producao exige `anthropic-workspace-id`; sem ele a API devolve 400."""

from pathlib import Path
from unittest import mock

from shared_support.anthropic_headers import anthropic_workspace_headers

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {'.venv', 'venv', 'node_modules', 'tests', '.claude', '.agents', 'docs', 'scripts'}


def _api_callers():
    for path in ROOT.rglob('*.py'):
        parts = path.relative_to(ROOT).parts
        if SKIP_DIRS.intersection(parts) or path.name.startswith('test'):
            continue
        source = path.read_text(encoding='utf-8', errors='ignore')
        if 'api.anthropic.com' in source:
            yield path.relative_to(ROOT).as_posix(), source


def test_every_api_caller_sends_the_workspace_header():
    callers = dict(_api_callers())

    assert callers, 'nenhum chamador da API encontrado'
    missing = [
        name for name, source in callers.items()
        if "'anthropic-workspace-id'" not in source and '**anthropic_workspace_headers()' not in source
    ]
    assert missing == []


def test_header_follows_the_environment():
    with mock.patch.dict('os.environ', {'ANTHROPIC_WORKSPACE_ID': ' wrkspc_test '}):
        assert anthropic_workspace_headers() == {'anthropic-workspace-id': 'wrkspc_test'}
    with mock.patch.dict('os.environ', {'ANTHROPIC_WORKSPACE_ID': ''}):
        assert anthropic_workspace_headers() == {}
