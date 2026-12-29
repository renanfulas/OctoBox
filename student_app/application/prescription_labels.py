"""
ARQUIVO: texto curto da prescrição que o aluno lê em cada exercício.

POR QUE ELE EXISTE:
- séries, repetições e carga viram uma linha só, sem repetir o que o coach já
  escreveu no nome do exercício.
"""

from __future__ import annotations

from decimal import Decimal
import re

from student_app.models import WorkoutLoadType


def _movement_value(movement, field_name):
    if isinstance(movement, dict):
        return movement.get(field_name)
    return getattr(movement, field_name, None)


def _clean_number(value) -> str:
    """Número sem zeros à direita e com vírgula decimal ("75.00" -> "75", "9.50" -> "9,5")."""
    from decimal import InvalidOperation
    try:
        decimal_value = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return str(value)
    if decimal_value == decimal_value.to_integral():
        return str(int(decimal_value))
    normalized = format(decimal_value.normalize(), 'f').rstrip('0').rstrip('.')
    return normalized.replace('.', ',')


def _label_already_has_reps(movement, written):
    """O texto colado traz o número na linha: repetir "400 run" ou "Corrida 400m" confunde o aluno."""
    label = re.sub(r'(?<=\d)\.(?=\d{3}\b)', '', _movement_value(movement, 'movement_label') or '')
    return bool(written) and re.search(rf'(?<![\d.,]){re.escape(written)}(?!\d)', label) is not None


def build_student_prescription_label(*, movement):
    bits = []
    sets = _movement_value(movement, 'sets')
    reps = _movement_value(movement, 'reps')
    reps_spec = (_movement_value(movement, 'reps_spec') or '').strip()
    load_type = _movement_value(movement, 'load_type')
    load_value = _movement_value(movement, 'load_value')
    load_spec = (_movement_value(movement, 'load_spec') or '').strip()
    if sets:
        bits.append(f'{sets} séries')
    written_reps = reps_spec or (str(reps) if reps else '')
    if written_reps:
        # "400m" e "30s" já têm unidade; só número puro é contado em repetições.
        bits.append(written_reps if re.search(r'\d\s*(?:[^\W\d_]+|[\'’"”])$', written_reps) else f'{written_reps} reps')
    if load_spec:
        bits.append(f'@ {load_spec}')
    elif load_type == WorkoutLoadType.PERCENTAGE_OF_RM and load_value is not None:
        bits.append(f'@ {_clean_number(load_value)}% do RM')
    elif load_type == WorkoutLoadType.FIXED_KG and load_value is not None:
        bits.append(f'@ {_clean_number(load_value)} kg')
    elif load_type == WorkoutLoadType.FREE:
        # A linha do coach já diz tudo ("400 run"), ou não há carga a escolher
        # (descanso e observação chegam como 'custom' sem número).
        if (not sets and _label_already_has_reps(movement, written_reps)) or (
            not bits and _movement_value(movement, 'movement_slug') == 'custom'
        ):
            return ''
        bits.append('carga livre')
    return ' · '.join(bits) or 'Sem detalhe de prescrição'
