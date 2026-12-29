"""
ARQUIVO: correções do coach nas linhas da semana de WOD.

POR QUE ELE EXISTE:
- qualquer linha pode ser corrigida na conferência, não só as que viraram dúvida.
- reorganizar o texto não pode apagar o que o coach já corrigiu.

PONTOS CRITICOS:
- o que o coach escreve é o que o aluno lê; reps e carga são relidos desse texto.
- a correção só é reaplicada quando a linha original continua no texto.
"""

from __future__ import annotations

import re
import unicodedata

from operations.services.wod_paste_markers import parse_scheme
from operations.services.wod_paste_parser import _build_block, _parse_movement_line, resolve_movement_slug


CUSTOM_SLUG = 'custom'

_LINE_FIELDS = (
    'movement_slug', 'movement_label_raw', 'sets', 'reps_spec', 'load_spec', 'load_rx_male_kg',
    'load_rx_female_kg', 'notes', 'coach_edit',
)


def _key(value) -> str:
    normalized = unicodedata.normalize('NFKD', str(value or ''))
    plain = ''.join(char for char in normalized if not unicodedata.combining(char)).lower()
    # Remover "%" ou mudar "10/12" para "10-12" também altera a prescrição.
    return re.sub(r'\s+', ' ', plain).strip()


def _block_percentage(block):
    if 'inherited_load_percentage_rm' in block:
        return block['inherited_load_percentage_rm']
    # Planos anteriores guardavam a carga do bloco apenas no formato escrito.
    return (parse_scheme(block.get('format_spec')) or {}).get('inherited_load_percentage_rm')


def _reread_prescription(label, block):
    """Relê reps e carga do texto novo; linha com mais de um exercício fica só como texto."""
    scratch = _build_block(block.get('kind') or 'metcon', sort_order=0)
    scratch['inherited_load_percentage_rm'] = _block_percentage(block)
    parsed = _parse_movement_line(label, scratch) or []
    if len(parsed) != 1 or parsed[0].get('emom_label'):
        return {}
    return parsed[0]


def edit_week_line(payload, *, day_index, block_index, movement_index, label, slug='', overrides=None):
    """Aplica a correção de uma linha no payload. Levanta LookupError se a linha não existe mais."""
    block = payload['days'][day_index]['blocks'][block_index]
    movement = block['movements'][movement_index]
    source = (movement.get('coach_edit') or {}).get('source') or movement.get('movement_label_raw') or ''
    if _key(label) != _key(movement.get('movement_label_raw')):
        reread = _reread_prescription(label, block)
        for field in ('sets', 'reps_spec', 'load_spec', 'load_rx_male_kg', 'load_rx_female_kg', 'load_percentage_rm'):
            movement[field] = reread.get(field)
        # A observação ficava fora da linha editada; só sai se deixou de ser descanso.
        kept_note = movement.get('notes') if movement.get('notes') != 'descanso' else None
        movement['notes'] = reread.get('notes') or kept_note
        if not slug:
            slug = reread.get('movement_slug') or ''
    movement['movement_label_raw'] = label
    movement['movement_slug'] = slug or resolve_movement_slug(label)
    for field, value in (overrides or {}).items():
        movement[field] = value or None
    movement['coach_edit'] = {'source': source}
    movement.pop('llm_resolved', None)
    movement.pop('llm_fix_note', None)
    return movement


def _iter_lines(payload):
    for day in (payload or {}).get('days', []) or []:
        for block in day.get('blocks', []) or []:
            for movement in block.get('movements', []) or []:
                yield day.get('weekday'), block, movement


def count_coach_edits(payload) -> int:
    return sum(1 for _weekday, _block, movement in _iter_lines(payload) if movement.get('coach_edit'))


def carry_coach_edits(previous_payload, new_payload) -> int:
    """Reaplica correções nas linhas que continuam iguais no texto reorganizado."""
    pending = {}
    for weekday, block, movement in _iter_lines(previous_payload):
        source = (movement.get('coach_edit') or {}).get('source')
        # Linhas repetidas no mesmo bloco casam pela ordem em que aparecem.
        key = (weekday, block.get('kind'), _key(source or movement.get('movement_label_raw')))
        pending.setdefault(key, []).append(movement if source else None)
    carried = 0
    for weekday, block, movement in _iter_lines(new_payload):
        queue = pending.get((weekday, block.get('kind'), _key(movement.get('movement_label_raw'))))
        corrected = queue.pop(0) if queue else None
        if corrected is None:
            continue
        for field in _LINE_FIELDS:
            movement[field] = corrected.get(field)
        # Só a carga explícita pertence à correção. O bloco pode ter mudado.
        movement['load_percentage_rm'] = (
            corrected.get('load_percentage_rm') if corrected.get('load_spec') else _block_percentage(block)
        )
        carried += 1
    return carried


__all__ = ['CUSTOM_SLUG', 'carry_coach_edits', 'count_coach_edits', 'edit_week_line']
