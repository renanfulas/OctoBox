"""Cabecalho de workspace das chamadas a API da Anthropic.

A chave de producao nao e presa a um workspace: sem `anthropic-workspace-id` a
API responde 400 `invalid_request_error`, e quem chama cai no fallback sem
avisar. Todo modulo que chama a API precisa mandar este cabecalho (guarda em
tests/test_anthropic_workspace_header.py).
"""

import os


def anthropic_workspace_headers() -> dict[str, str]:
    workspace_id = os.getenv('ANTHROPIC_WORKSPACE_ID', '').strip()
    return {'anthropic-workspace-id': workspace_id} if workspace_id else {}
