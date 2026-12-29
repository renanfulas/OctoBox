"""
ARQUIVO: aviso de quando o texto colado não pôde ser lido.

POR QUE ELE EXISTE:
- uma lista com vinte linhas rejeitadas não ajuda. O coach precisa de uma causa e do
  que escrever para resolver.
"""

from __future__ import annotations

import re

from operations.services.wod_paste_markers import match_block_header, parse_scheme


_EXAMPLE_LIMIT = 3


def _looks_like_workout(line: str) -> bool:
    return bool(re.search(r'\d', line) or parse_scheme(line) or match_block_header(line))


def _shorten(line: str) -> str:
    return line if len(line) <= 80 else f'{line[:79]}…'


def describe_reading_problem(payload, parse_errors, *, source_text='', has_duplicates=False) -> dict | None:
    """Uma causa, uma instrução e no máximo três exemplos; None quando a leitura serve."""
    payload = payload or {}
    was_read_empty = bool(source_text) and 'days' in payload and not payload['days']
    if not parse_errors and not was_read_empty:
        return None
    if has_duplicates:
        return {
            'kind': 'duplicate_day', 'title': 'O mesmo dia aparece mais de uma vez.',
            'text': 'Junte os treinos desse dia num lugar só e organize de novo.', 'examples': [], 'more': 0,
        }
    outside = [
        warning.get('line_text', '') for warning in payload.get('parse_warnings') or []
        if 'fora de um dia' in (warning.get('message') or '')
    ]
    if payload.get('source_format') or (parse_errors and not outside):
        return {
            'kind': 'format', 'title': 'Não deu para ler tudo com segurança.',
            'text': 'Corrija no texto abaixo e organize de novo.',
            'examples': list(parse_errors[:_EXAMPLE_LIMIT]), 'more': max(0, len(parse_errors) - _EXAMPLE_LIMIT),
        }
    if payload.get('days'):
        return {
            'kind': 'missing_day', 'title': 'Uma parte do treino está sem dia.',
            'text': 'Escreva o dia da semana acima destas linhas e organize de novo:',
            'examples': [_shorten(line) for line in outside[:_EXAMPLE_LIMIT]],
            'more': max(0, len(outside) - _EXAMPLE_LIMIT),
        }
    if any(_looks_like_workout(line) for line in outside):
        return {
            'kind': 'no_day', 'title': 'De qual dia é este treino?',
            'text': 'Toque no dia. Se colou a semana toda, escreva Segunda, Terça e os outros dias acima de cada treino.',
            'examples': [], 'more': 0,
        }
    return {
        'kind': 'no_workout', 'title': 'Não achei um treino neste texto.',
        'text': 'Escreva o dia e, embaixo, os exercícios. Exemplo: Segunda, WOD, 10 burpees, cada um numa linha.',
        'examples': [], 'more': 0,
    }


__all__ = ['describe_reading_problem']
