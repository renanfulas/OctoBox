"""Cada operação que um pedido pode fazer na árvore do treino.

Puro, como `program_edit`: recebe a árvore anotada, altera e descreve no
`record` o que mudou. Devolve False quando o alvo não existe mais.
"""

from __future__ import annotations

import re
from copy import deepcopy

from django.utils.text import slugify

from .dashboard import day_full_label, day_keyword
from .guided_prescription import propose_guided_prescription, validate_guided_prescription
from .periodization import PHASE_PROFILES
from .schema import LOAD_TYPES

WEEKDAYS = ('seg', 'ter', 'qua', 'qui', 'sex', 'sab', 'dom')


def exercise_name(movement: dict, labels: dict | None = None) -> str:
    slug = movement.get('movement_slug', '')
    return movement.get('name') or (labels or {}).get(slug) or slug.replace('-', ' ').capitalize()


# --- localização -----------------------------------------------------------

def _find_day(tree, ref):
    return next((day for day in tree.get('days') or [] if day.get('_ref') == ref), None)


def _find_movement(tree, ref):
    for day in tree.get('days') or []:
        for block in day.get('blocks') or []:
            for index, movement in enumerate(block.get('movements') or []):
                if movement.get('_ref') == ref:
                    return day, block, index
    return None


def _insert_block(day, block, after_ref):
    """after_ref: '' = fim do dia, 'start' = começo, ou referência de exercício."""
    blocks = day.setdefault('blocks', [])
    if after_ref == 'start':
        blocks.insert(0, block)
        return
    for position, existing in enumerate(blocks):
        if any(movement.get('_ref') == after_ref for movement in existing.get('movements') or []):
            blocks.insert(position + 1, block)
            return
    blocks.append(block)


def _mark(movement, record, tag, line):
    movement.setdefault('_changes', []).append({'id': record['id'], 'tag': tag, 'line': line})


def _removed(day, record, line):
    day.setdefault('_removed', []).append({'id': record['id'], 'line': line})


# --- prescrição guiada -----------------------------------------------------

def _regenerate_guided(movement: dict) -> None:
    """O app do aluno executa `guided_prescription`, não o texto: mudou o
    texto das séries, o roteiro é refeito. Descanso, carga e RIR que o
    treinador tinha por tipo de série são preservados."""
    previous = movement.pop('guided_prescription', None)
    proposal = propose_guided_prescription(movement)
    if proposal is None or validate_guided_prescription(proposal):
        return
    if previous:
        by_role = {}
        for stage in previous.get('stages') or []:
            by_role.setdefault(stage.get('role'), stage)
        for stage in proposal['stages']:
            old = by_role.get(stage.get('role'))
            if old is None:
                continue
            for key in ('rest_seconds', 'load_rule'):
                stage[key] = deepcopy(old[key])
            for key in ('rest_policy', 'rir_target'):
                if old.get(key) is None:
                    stage.pop(key, None)
                else:
                    stage[key] = old[key]
    movement['guided_prescription'] = proposal


def _stages(movement):
    return (movement.get('guided_prescription') or {}).get('stages') or []


def _set_rir_target(movement):
    match = re.search(r'RIR\s*(\d+(?:[.,]\d+)?)', str(movement.get('rir_spec') or ''), re.I)
    value = float(match.group(1).replace(',', '.')) if match else None
    for stage in _stages(movement):
        if stage.get('role') == 'warmup':
            continue
        if value is not None and value <= 10:
            stage['rir_target'] = value
        else:
            stage.pop('rir_target', None)


def _set_stage_load(movement):
    load_type, value = movement.get('load_type'), movement.get('load_value')
    if load_type == 'fixed_kg' and value is not None:
        rule = {'kind': 'fixed_kg', 'value_kg': value}
    elif load_type == 'percentage_of_rm' and value:
        rule = {'kind': 'percent_of_rm', 'percent': value}
    else:
        rule = {'kind': 'suggested_top'}
    for stage in _stages(movement):
        if stage.get('role') in ('top_set', 'max_set'):
            stage['load_rule'] = dict(rule)


def _load_fields(load_type, load_value):
    load_type = load_type if load_type in LOAD_TYPES else 'free'
    value = load_value if isinstance(load_value, (int, float)) and load_value >= 0 else None
    if load_type == 'free':
        value = None
    return load_type, value


def _rest(value):
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return min(value, 900)
    return None


def _new_movement(tree, spec: dict, ref: str) -> dict:
    slug = slugify(str(spec.get('movement_slug') or spec.get('name') or ''))[:80]
    load_type, load_value = _load_fields(spec.get('load_type'), spec.get('load_value'))
    movement = {
        'movement_slug': slug,
        'name': str(spec.get('name') or '').strip(),
        'reps_spec': str(spec.get('reps_spec') or '').strip(),
        'rir_spec': str(spec.get('rir_spec') or '').strip(),
        'is_tracked': bool(spec.get('is_tracked')),
        'load_type': load_type,
        'load_value': load_value,
        'reference_url': None,
        '_ref': ref,
    }
    # Exercício que o aluno já tinha mantém o vídeo de referência.
    for day in tree.get('days') or []:
        for block in day.get('blocks') or []:
            for existing in block.get('movements') or []:
                if existing.get('movement_slug') == slug and existing.get('reference_url'):
                    movement['reference_url'] = existing['reference_url']
    if not movement['name']:
        del movement['name']
    rest = _rest(spec.get('rest_seconds'))
    if rest is not None:
        movement['rest_seconds'] = rest
    _regenerate_guided(movement)
    if movement.get('guided_prescription'):
        if rest is not None:
            for stage in _stages(movement):
                stage['rest_seconds'] = rest
                stage.pop('rest_policy', None)
        _set_rir_target(movement)
        if load_type != 'free':
            _set_stage_load(movement)
    return movement


def _describe(movement: dict) -> str:
    parts = [movement.get('reps_spec') or 'registro livre']
    if movement.get('rir_spec'):
        parts.append(movement['rir_spec'])
    return ' · '.join(parts)


def _describe_load(movement: dict) -> str:
    value = movement.get('load_value')
    if movement.get('load_type') == 'fixed_kg' and value is not None:
        return f'{value:g} kg'
    if movement.get('load_type') == 'percentage_of_rm' and value is not None:
        return f'{value:g}% de 1RM'
    return 'carga livre'


def _describe_rest(movement: dict) -> str:
    if movement.get('rest_seconds') is not None:
        return f'descanso {movement["rest_seconds"]} s'
    return movement.get('rest_spec') or 'descanso automático'


# --- operações -------------------------------------------------------------

def _replace_movement(tree, op, record):
    found = _find_movement(tree, op.get('ref'))
    if not found:
        return False
    _, block, index = found
    old = block['movements'][index]
    new = _new_movement(tree, op.get('movement') or {}, old['_ref'])
    if 'rest_seconds' not in new and old.get('rest_seconds') is not None:
        new['rest_seconds'] = old['rest_seconds']
    new['_changes'] = list(old.get('_changes') or [])
    block['movements'][index] = new
    record['title'] = f'{exercise_name(old)} → {exercise_name(new)}'
    record['details'] = [f'{_describe(old)} → {_describe(new)}']
    _mark(new, record, 'Mudou', f'No lugar de {exercise_name(old)}')
    return True


def _update_movement(tree, op, record):
    found = _find_movement(tree, op.get('ref'))
    if not found:
        return False
    _, block, index = found
    movement = block['movements'][index]
    details, previous = [], []

    def note(label, before, after):
        details.append(f'{label}: {before} → {after}')
        previous.append(before)

    reps = str(op.get('reps_spec') or '').strip()
    if reps and reps != movement.get('reps_spec'):
        note('Séries', movement.get('reps_spec') or 'registro livre', reps)
        movement['reps_spec'] = reps
        _regenerate_guided(movement)

    rir = str(op.get('rir_spec') or '').strip()
    if rir and rir != movement.get('rir_spec'):
        note('Esforço', movement.get('rir_spec') or 'sem RIR', rir)
        movement['rir_spec'] = rir
        _set_rir_target(movement)

    rest = _rest(op.get('rest_seconds'))
    if rest is not None and rest != movement.get('rest_seconds'):
        note('Descanso', _describe_rest(movement), f'descanso {rest} s')
        movement['rest_seconds'] = rest
        movement.pop('rest_spec', None)
        movement.pop('rest_policy', None)
        for stage in _stages(movement):
            stage['rest_seconds'] = rest
            stage.pop('rest_policy', None)

    if op.get('load_type') in LOAD_TYPES:
        load_type, load_value = _load_fields(op.get('load_type'), op.get('load_value'))
        if (load_type, load_value) != (movement.get('load_type'), movement.get('load_value')):
            before = _describe_load(movement)
            movement['load_type'], movement['load_value'] = load_type, load_value
            _set_stage_load(movement)
            note('Carga', before, _describe_load(movement))

    if not details:
        return False
    record['title'] = exercise_name(movement)
    record['details'] = details
    _mark(movement, record, 'Mudou', 'Antes: ' + ' · '.join(previous))
    return True


def _add_movement(tree, op, record):
    day = _find_day(tree, op.get('day_ref'))
    if day is None:
        return False
    movement = _new_movement(tree, op.get('movement') or {}, f'n{record["id"]}')
    _insert_block(day, {'movements': [movement]}, op.get('after_ref') or '')
    record['kind'] = 'new'
    record['title'] = f'Novo: {exercise_name(movement)}'
    record['details'] = [_describe(movement)]
    _mark(movement, record, 'Novo', 'Entrou no treino')
    return True


def _remove_movement(tree, op, record):
    found = _find_movement(tree, op.get('ref'))
    if not found:
        return False
    day, block, index = found
    movement = block['movements'].pop(index)
    record['kind'] = 'removed'
    record['title'] = f'Saiu: {exercise_name(movement)}'
    record['details'] = [_describe(movement)]
    _removed(day, record, f'Saiu: {exercise_name(movement)}')
    return True


def _move_movement(tree, op, record):
    found = _find_movement(tree, op.get('ref'))
    target = _find_day(tree, op.get('day_ref'))
    if not found or target is None or op.get('after_ref') == op.get('ref'):
        return False
    origin, block, index = found
    movement = block['movements'].pop(index)
    if not block['movements']:
        origin['blocks'].remove(block)
    _insert_block(target, {'movements': [movement]}, op.get('after_ref') or '')
    record['title'] = f'{exercise_name(movement)} mudou de lugar'
    if origin is not target:
        record['details'] = [f'{origin.get("label", "")} → {target.get("label", "")}']
    _mark(movement, record, 'Mudou', 'Mudou de lugar')
    return True


def _make_biset(tree, op, record):
    refs = op.get('refs') or []
    if len(refs) != 2 or refs[0] == refs[1]:
        return False
    first, second = _find_movement(tree, refs[0]), _find_movement(tree, refs[1])
    if not first or not second or first[0] is not second[0]:
        return False
    day, target, _ = first
    _, origin, index = second
    if origin is not target:
        target['movements'].append(origin['movements'].pop(index))
        if not origin['movements']:
            day['blocks'].remove(origin)
    rest = _rest(op.get('rest_seconds'))
    target['group_type'] = 'biset'
    target['rest_seconds'] = min(max(rest if rest is not None else 90, 90), 120)
    target.pop('rest_spec', None)
    pair = [m for m in target['movements'] if m.get('_ref') in refs]
    record['title'] = 'Bi-set: ' + ' + '.join(exercise_name(m) for m in pair)
    record['details'] = [f'{target["rest_seconds"]} s depois do par']
    for movement in pair:
        _mark(movement, record, 'Mudou', 'Agora em bi-set')
    return True


def _day_label(weekday, title):
    return f'{day_full_label(weekday)} — {title}' if title else day_full_label(weekday)


def _add_day(tree, op, record):
    weekday = op.get('weekday')
    specs = op.get('movements') or []
    if weekday not in WEEKDAYS or not specs:
        return False
    title = str(op.get('title') or '').strip()[:40]
    movements = [
        _new_movement(tree, spec, f'n{record["id"]}.{position}')
        for position, spec in enumerate(specs, start=1)
    ]
    day = {
        'day_id': weekday, 'label': _day_label(weekday, title),
        'blocks': [{'movements': [movement]} for movement in movements],
        '_ref': f'n{record["id"]}',
    }
    if title:
        day['display_title'] = title
    focus = str(op.get('focus_description') or '').strip()[:120]
    if focus:
        day['focus_description'] = focus
    tree.setdefault('days', []).append(day)
    record['kind'] = 'new'
    record['title'] = f'Dia novo: {day["label"]}'
    record['details'] = [f'{exercise_name(m)} — {_describe(m)}' for m in movements]
    for movement in movements:
        _mark(movement, record, 'Novo', 'Dia novo inteiro')
    return True


def _remove_day(tree, op, record):
    day = _find_day(tree, op.get('day_ref'))
    if day is None:
        return False
    tree['days'].remove(day)
    record['kind'] = 'removed'
    record['title'] = f'Dia removido: {day.get("label", "")}'
    record['details'] = [exercise_name(m) for b in day.get('blocks') or [] for m in b.get('movements') or []]
    return True


def _update_day(tree, op, record):
    day = _find_day(tree, op.get('day_ref'))
    if day is None:
        return False
    before = day.get('label', '')
    weekday = op.get('weekday') if op.get('weekday') in WEEKDAYS else day.get('day_id')
    title = str(op.get('title') or '').strip()[:40]
    focus = str(op.get('focus_description') or '').strip()[:120]
    keyword = day_keyword(day_id=day.get('day_id', ''), label=before)
    if keyword == day_full_label(day.get('day_id', '')):
        keyword = ''
    changed = False
    if weekday != day.get('day_id') or (title and title != day.get('display_title', keyword)):
        day['day_id'] = weekday
        day['label'] = _day_label(weekday, title or keyword)
        if title:
            day['display_title'] = title
        changed = True
    if focus and focus != day.get('focus_description'):
        day['focus_description'] = focus
        changed = True
    if not changed:
        return False
    record['title'] = f'Dia: {before} → {day.get("label", "")}'
    if focus:
        record['details'] = [f'Foco: {focus}']
    day.setdefault('_changes', []).append({'id': record['id'], 'tag': 'Mudou', 'line': f'Antes: {before}'})
    return True


def _update_program(tree, op, record):
    details = []
    label = str(op.get('program_label') or '').strip()
    if label and label != tree.get('program_label'):
        details.append(f'Nome: {tree.get("program_label", "")} → {label}')
        tree['program_label'] = label
    weeks = op.get('weeks')
    if isinstance(weeks, int) and not isinstance(weeks, bool) and weeks > 0 and weeks != tree.get('weeks'):
        details.append(f'Semanas: {tree.get("weeks")} → {weeks}')
        tree['weeks'] = weeks
    started_on = op.get('started_on')
    if op.get('restart_today') and started_on and started_on != tree.get('started_on'):
        details.append('A contagem de semanas recomeça')
        tree['started_on'] = started_on
    if not details:
        return False
    record.update(kind='program', title='Programa', details=details)
    return True


def _phase_label(key):
    profile = PHASE_PROFILES.get(key)
    return profile.label if profile else str(key)


def _set_periodization(tree, op, record):
    weeks = [
        {
            'week_number': week.get('week_number'), 'phase_type': week.get('phase_type'),
            **({'note': week['note']} if week.get('note') else {}),
        }
        for week in op.get('weeks') or []
    ]
    if not weeks:
        return False
    current = tree.get('periodization') or {}
    tree['periodization'] = {
        'weeks': weeks, 'volume_table': current.get('volume_table') or [],
        'note': str(op.get('note') or current.get('note') or ''),
    }
    record.update(kind='program', title='Periodização', details=[
        f'Semana {week["week_number"]}: {_phase_label(week["phase_type"])}' for week in weeks
    ])
    return True


def _set_cardio(tree, op, record):
    sessions = op.get('sessions') or []
    record['kind'] = 'program'
    record['title'] = 'Cardio'
    if sessions:
        tree['cardio'] = {'sessions': deepcopy(sessions)}
        record['details'] = [session.get('title', '') for session in sessions]
        return True
    record['details'] = ['Cardio removido']
    return tree.pop('cardio', None) is not None


HANDLERS = {
    'replace_movement': _replace_movement,
    'update_movement': _update_movement,
    'add_movement': _add_movement,
    'remove_movement': _remove_movement,
    'move_movement': _move_movement,
    'make_biset': _make_biset,
    'add_day': _add_day,
    'remove_day': _remove_day,
    'update_day': _update_day,
    'update_program': _update_program,
    'set_periodization': _set_periodization,
    'set_cardio': _set_cardio,
}
