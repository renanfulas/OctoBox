"""Motor de mudanças do treino: aplica, desfaz e descreve operações.

Puro: sem banco, sem IA, sem HTTP. Recebe o payload de partida e a lista de
mudanças e devolve o treino resultante. Desfazer é reaplicar a lista sem a
mudança desfeita, por isso nada aqui pode depender do relógio ou de estado
externo (a data de um reinício de bloco vem gravada na própria operação).

Cada dia e cada exercício do payload de partida recebe uma referência por
posição (`d1`, `d1.m3`); o que nasce de uma mudança recebe a referência pela
id da mudança (`n12-0`). As referências e marcas (chaves com `_`) só existem
na árvore em memória: `strip_tree` as remove antes de gravar.
"""

from __future__ import annotations

import re
from copy import deepcopy

from .dashboard import day_keyword, day_short_label
from .guided_workout import build_legacy_series
from .program_edit_ops import HANDLERS, WEEKDAYS, exercise_name  # noqa: F401
from .schema import validate_payload

# Texto que o aluno lê fala como o treinador: nada pode revelar o assistente.
_FORBIDDEN_STUDENT_TEXT = (
    re.compile(r'intelig[êe]ncia artificial|\bclaude\b|\banthropic\b|\bprompt\b|\bchat ?gpt\b|'
               r'\bagente\b|gerad[oa] (?:por|automaticamente)', re.I),
    re.compile(r'\bIA\b'),
)
_COACH_ONLY_KEYS = frozenset({'op', 'reason', 'ref', 'refs', 'day_ref', 'after_ref'})


def annotate(payload: dict) -> dict:
    """Cópia do payload com referência estável em cada dia e exercício."""
    tree = deepcopy(payload)
    for day_index, day in enumerate(tree.get('days') or [], start=1):
        day['_ref'] = f'd{day_index}'
        movement_index = 0
        for block in day.get('blocks') or []:
            for movement in block.get('movements') or []:
                movement_index += 1
                movement['_ref'] = f'd{day_index}.m{movement_index}'
    return tree


def strip_tree(tree: dict) -> dict:
    """Árvore -> payload publicável: sem marcas, blocos vazios ou dias vazios."""
    days = []
    for day in tree.get('days') or []:
        blocks = []
        for block in day.get('blocks') or []:
            movements = [_public_keys(movement) for movement in block.get('movements') or []]
            if not movements:
                continue
            clean = _public_keys(block)
            clean['movements'] = movements
            if len(movements) < 2 and clean.get('group_type') == 'biset':
                for key in ('group_type', 'rest_seconds', 'rest_spec'):
                    clean.pop(key, None)
            blocks.append(clean)
        if not blocks:
            continue
        clean_day = _public_keys(day)
        clean_day['blocks'] = blocks
        days.append(clean_day)
    payload = _public_keys(tree)
    payload['days'] = days
    return payload


def _public_keys(value: dict) -> dict:
    return {key: deepcopy(item) for key, item in value.items() if not key.startswith('_')}


def apply_changes(base_payload: dict, changes: list[dict]) -> tuple[dict, list[dict]]:
    """Aplica as mudanças não desfeitas sobre o payload de partida.

    Devolve a árvore anotada e um registro por mudança, em ordem, para a tela:
    `state` é `active`, `undone` ou `skipped` (o alvo não existe mais, p.ex.
    porque a mudança que criou o exercício foi desfeita).
    """
    tree = annotate(base_payload)
    records = []
    reordered = False
    for change in changes:
        op = change.get('op') or {}
        record = {
            'id': change.get('id', ''), 'reason': str(op.get('reason') or ''),
            'title': '', 'details': [], 'kind': 'changed', 'state': 'active',
        }
        handler = HANDLERS.get(op.get('op'))
        if change.get('undone'):
            record['state'] = 'undone'
            record['title'], record['details'] = change.get('title', ''), change.get('details', [])
        elif handler is None or not handler(tree, op, record):
            record['state'] = 'skipped'
            record['title'] = 'Mudança sem efeito: o alvo não está mais no treino'
        else:
            reordered = reordered or op.get('op') in ('add_day', 'update_day')
        records.append(record)
    days = tree.get('days') or []
    if reordered and all(day.get('day_id') in WEEKDAYS for day in days):
        days.sort(key=lambda day: WEEKDAYS.index(day['day_id']))
    return tree, records


def validate_result(payload: dict) -> list[str]:
    """Contrato do programa mais o que o app exige: um treino por dia da semana."""
    errors = validate_payload(payload)
    day_ids = [day.get('day_id') for day in payload.get('days') or []]
    if len(day_ids) != len(set(day_ids)):
        errors.append('days: dois treinos no mesmo dia da semana')
    return errors


def forbidden_student_text(ops: list[dict]) -> str:
    """Primeiro texto novo, visível ao aluno, que denunciaria o assistente."""
    def walk(value, key=''):
        if key in _COACH_ONLY_KEYS:
            return ''
        if isinstance(value, str):
            return value if any(pattern.search(value) for pattern in _FORBIDDEN_STUDENT_TEXT) else ''
        if isinstance(value, dict):
            items = value.items()
        elif isinstance(value, list):
            items = ((key, item) for item in value)
        else:
            return ''
        for child_key, child in items:
            found = walk(child, child_key)
            if found:
                return found
        return ''

    for op in ops:
        found = walk(op)
        if found:
            return found
    return ''


def has_guided_series(movement: dict) -> bool:
    if movement.get('guided_prescription'):
        return True
    rows = build_legacy_series(movement)
    return bool(rows) and rows[0]['role'] != 'legacy_unknown'


def day_heading(day: dict) -> tuple[str, str]:
    """(dia curto, palavra-chave) para as abas da tela do treinador."""
    day_id = day.get('day_id', '')
    title = day.get('display_title') or day_keyword(day_id=day_id, label=day.get('label', ''))
    return day_short_label(day_id), title
