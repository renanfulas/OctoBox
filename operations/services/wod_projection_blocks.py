"""
ARQUIVO: leitura de um dia do plano semanal para virar WOD da aula.

POR QUE ELE EXISTE:
- a projeção cuida de aulas, lotes e transação; aqui ficam as regras puras de
  bloco, exercício e carga, que valem para plano em JSON ou em tabelas.
"""

from __future__ import annotations

from decimal import Decimal
import re

from operations.models import ClassType
from student_app.models import PlanBlockKind, WorkoutLoadType


CLASS_TYPE_COMPATIBILITY = {
    ClassType.CROSS: {
        PlanBlockKind.WARMUP,
        PlanBlockKind.STRENGTH,
        PlanBlockKind.SKILL,
        PlanBlockKind.METCON,
        PlanBlockKind.COOLDOWN,
        PlanBlockKind.MOBILITY,
        PlanBlockKind.CUSTOM,
    },
    ClassType.MOBILITY: {
        PlanBlockKind.WARMUP,
        PlanBlockKind.COOLDOWN,
        PlanBlockKind.MOBILITY,
    },
    ClassType.OLY: {
        PlanBlockKind.WARMUP,
        PlanBlockKind.SKILL,
        PlanBlockKind.COOLDOWN,
    },
    ClassType.STRENGTH: {
        PlanBlockKind.WARMUP,
        PlanBlockKind.STRENGTH,
        PlanBlockKind.SKILL,
        PlanBlockKind.COOLDOWN,
    },
    ClassType.OPEN_GYM: {
        PlanBlockKind.WARMUP,
        PlanBlockKind.STRENGTH,
        PlanBlockKind.SKILL,
        PlanBlockKind.METCON,
        PlanBlockKind.COOLDOWN,
        PlanBlockKind.MOBILITY,
        PlanBlockKind.CUSTOM,
    },
    ClassType.OTHER: {
        PlanBlockKind.WARMUP,
        PlanBlockKind.STRENGTH,
        PlanBlockKind.SKILL,
        PlanBlockKind.METCON,
        PlanBlockKind.COOLDOWN,
        PlanBlockKind.MOBILITY,
        PlanBlockKind.CUSTOM,
    },
}


def _compatible_kinds_for(class_type):
    return CLASS_TYPE_COMPATIBILITY.get(class_type or ClassType.OTHER, CLASS_TYPE_COMPATIBILITY[ClassType.OTHER])


def _compatible_kinds_for_session(session):
    program = getattr(session, 'workout_program', None)
    if program and program.allowed_block_kinds:
        return set(program.allowed_block_kinds)
    return _compatible_kinds_for(session.class_type)


def _normalize_plan_blocks(day_plan):
    if isinstance(day_plan, dict):
        return day_plan.get('blocks', [])
    return list(day_plan.blocks.prefetch_related('movements').all())


def _block_kind(block):
    return block['kind'] if isinstance(block, dict) else block.kind


def _block_title(block):
    return block.get('title') if isinstance(block, dict) else block.title


def _block_notes(block):
    return block.get('notes') if isinstance(block, dict) else block.notes


def _block_value(block, name, default=None):
    return block.get(name, default) if isinstance(block, dict) else getattr(block, name, default)


def _block_movements(block):
    return block.get('movements', []) if isinstance(block, dict) else list(block.movements.all())


def _movement_payload(movement):
    if isinstance(movement, dict):
        return movement
    return {
        'movement_slug': movement.movement_slug,
        'movement_label_raw': movement.movement_label_raw,
        'sets': movement.sets,
        'reps_spec': movement.reps_spec,
        'load_spec': movement.load_spec,
        'load_percentage_rm': getattr(movement, 'load_percentage_rm', None),
        'notes': movement.notes,
        'is_scaled_alternative': getattr(movement, 'is_scaled_alternative', False),
        'emom_label': getattr(movement, 'emom_label', ''),
    }


def _summarize_load_projection(movement_payload):
    load_spec = (movement_payload.get('load_spec') or '').strip()
    if not load_spec:
        # "7 rounds 65%" vale para as linhas do bloco: sem isto o aluno lia
        # "carga livre" num treino com percentual definido.
        inherited = movement_payload.get('load_percentage_rm')
        if inherited and movement_payload.get('movement_slug') not in ('', None, 'custom'):
            return WorkoutLoadType.PERCENTAGE_OF_RM, Decimal(str(inherited)), ''
        return WorkoutLoadType.FREE, None, ''
    percentage_match = re.fullmatch(r'(\d+(?:[.,]\d+)?)\s*%\s*(?:do\s*)?(?:RM)?', load_spec, flags=re.IGNORECASE)
    if percentage_match:
        return WorkoutLoadType.PERCENTAGE_OF_RM, Decimal(percentage_match.group(1).replace(',', '.')), ''
    fixed_match = re.fullmatch(r'(\d+(?:[.,]\d+)?)\s*(?:kg)?', load_spec, flags=re.IGNORECASE)
    if fixed_match:
        return WorkoutLoadType.FIXED_KG, Decimal(fixed_match.group(1).replace(',', '.')), ''
    try:
        return WorkoutLoadType.FIXED_KG, Decimal(load_spec.replace(',', '.')), ''
    except Exception:
        return WorkoutLoadType.FREE, None, ''


def _student_movement_label(payload):
    """Texto que o aluno lê; a letra da estação do EMOM faz parte da prescrição."""
    label = payload.get('movement_label_raw') or ''
    station = (payload.get('emom_label') or '').strip()
    labeled = f'{station}: {label}' if station and label else label
    return labeled if len(labeled) <= 120 else label


def _parse_reps(reps_spec):
    if not reps_spec:
        return None
    if re_match := re.match(r'^\d+$', reps_spec.strip()):
        return int(re_match.group(0))
    return None
