"""
ARQUIVO: leitura das três etapas da semana de WOD (Colar, Conferir, Pronto).

POR QUE ELE EXISTE:
- o coach confere a semana inteira numa tela só, com o texto que o aluno vai
  ler, em vez de abrir dia, bloco e item em janelas separadas.

PONTOS CRITICOS:
- não altera o payload do plano: devolve apenas estruturas de leitura.
- os números dos botões vêm da mesma regra que grava (`plan_destinations`).
"""

from __future__ import annotations

from collections import Counter
from datetime import timedelta
import re
import unicodedata

from django.urls import reverse

from operations.services.wod_paste_parser import load_wod_movement_dictionary
from operations.services.wod_replication_batches import batch_can_be_undone
from operations.services.wod_week_delivery import (
    CLOSED,
    CREATE,
    EDITED,
    NO_PLAN,
    OTHER,
    UPDATE,
    active_delivery_batch,
    plan_destinations,
)
from operations.services.wod_week_edits import count_coach_edits
from operations.workout_batch_approval import workouts_needing_individual_approval
from student_app.models import SessionWorkoutStatus, WeeklyWodPlan


STEP_PASTE = 'colar'
STEP_REVIEW = 'conferir'
STEP_DONE = 'pronto'

WEEKDAY_NAMES = ('Segunda', 'Terça', 'Quarta', 'Quinta', 'Sexta', 'Sábado', 'Domingo')
_BLOCK_NAMES = {
    'warmup': 'Aquecimento', 'strength': 'Força', 'skill': 'Skill', 'metcon': 'WOD',
    'mobility': 'Mobilidade', 'cooldown': 'Volta à calma', 'custom': 'Treino',
}


def _flat(value) -> str:
    normalized = unicodedata.normalize('NFKD', str(value or ''))
    plain = ''.join(char for char in normalized if not unicodedata.combining(char)).lower()
    return re.sub(r'[^a-z0-9]', '', plain)


def movement_name(slug) -> str:
    if not slug or slug == 'custom':
        return ''
    return slug.replace('_', ' ').capitalize()


def movement_options():
    return sorted(
        ({'slug': slug, 'name': movement_name(slug)} for slug, _aliases in load_wod_movement_dictionary()),
        key=lambda option: option['name'],
    )


def join_words(words) -> str:
    words = list(words)
    return words[0] if len(words) == 1 else f"{', '.join(words[:-1])} e {words[-1]}" if words else ''


def hour_label(moment) -> str:
    return f'{moment.hour}h{moment.minute:02d}' if moment.minute else f'{moment.hour}h'


def week_range_label(week_start) -> str:
    return f'{week_start:%d/%m} a {week_start + timedelta(days=6):%d/%m}'


def _classes(count) -> str:
    return '1 aula' if count == 1 else f'{count} aulas'


def _line_note(movement, text) -> str:
    """Observação que o aluno vai ler embaixo do exercício."""
    note = (movement.get('notes') or '').strip()
    return '' if note == 'descanso' or _flat(note) in _flat(text) else note


def _block_view(block, *, day_index, block_index, doubt_counter):
    kind_name = _BLOCK_NAMES.get(block.get('kind'), 'Treino')
    title = (block.get('title') or '').strip().strip('()').strip()
    format_spec = (block.get('format_spec') or '').strip()
    seen = _flat(f'{title} {format_spec}')
    meta = []
    if title and _flat(title) not in {_flat(kind_name), _flat(block.get('kind'))} and _flat(title) not in _flat(format_spec):
        meta.append(title)
    if block.get('timecap_min') and str(block['timecap_min']) not in seen:
        meta.append(f"{block['timecap_min']} min")
    if block.get('rounds') and str(block['rounds']) not in seen:
        meta.append(f"{block['rounds']} rounds")
    if format_spec:
        meta.append(format_spec)

    lines = []
    for movement_index, movement in enumerate(block.get('movements', []) or []):
        text = movement.get('movement_label_raw') or ''
        slug = movement.get('movement_slug') or ''
        name = movement_name(slug)
        prefix = f"{movement['emom_label']}: " if movement.get('emom_label') else ''
        if movement.get('is_scaled_alternative'):
            prefix = f'{prefix}ou '
        is_doubt = not slug
        lines.append({
            'day_index': day_index, 'block_index': block_index, 'movement_index': movement_index,
            'text': text, 'prefix': prefix, 'slug': slug, 'is_doubt': is_doubt,
            'doubt_number': next(doubt_counter) if is_doubt else None,
            # O nome só aparece quando o texto não o deixa evidente ("60 bjo").
            'name': name if name and _flat(name) not in _flat(text) else '',
            'note': _line_note(movement, text),
        })
    return {'title': kind_name, 'meta': ', '.join(meta), 'note': (block.get('notes') or '').strip(), 'lines': lines}


def _day_views(plan, *, only_weekday=None):
    def numbers():
        number = 0
        while True:
            number += 1
            yield number

    doubt_counter = numbers()
    days = []
    for day_index, day in enumerate((plan.parsed_payload or {}).get('days', []) or []):
        weekday = day.get('weekday')
        if only_weekday is not None and weekday != only_weekday:
            continue
        known_weekday = isinstance(weekday, int) and 0 <= weekday <= 6
        blocks = [
            _block_view(block, day_index=day_index, block_index=block_index, doubt_counter=doubt_counter)
            for block_index, block in enumerate(day.get('blocks', []) or [])
        ]
        days.append({
            'weekday': weekday,
            'name': WEEKDAY_NAMES[weekday] if known_weekday else day.get('weekday_label', ''),
            'date': f'{plan.week_start + timedelta(days=weekday):%d/%m}' if known_weekday else '',
            'blocks': blocks,
            'doubts': sum(line['is_doubt'] for block in blocks for line in block['lines']),
            'classes_label': '', 'notes': [],
        })
    return days


def _classes_label(times) -> str:
    return f"{'Aula' if len(times) == 1 else 'Aulas'} {', '.join(times)}"


def _describe_send_targets(days, preview):
    """Horários que recebem o treino e o motivo de cada aula que fica de fora."""
    reasons = {
        'skip_existing_workout': ('já tem treino e fica como está', 'já têm treino e ficam como estão'),
        'skip_completed': ('já aconteceu', 'já aconteceram'),
        'skip_no_compatible_blocks': ('não aceita os blocos deste dia', 'não aceitam os blocos deste dia'),
    }
    entries = {}
    for entry in (preview or {}).get('entries', []):
        entries.setdefault(entry['weekday_index'], []).append(entry)
    for day in days:
        day_entries = entries.get(day['weekday'], [])
        ready = [entry_hour(entry) for entry in day_entries if entry['status'] == 'ready']
        day['classes_label'] = _classes_label(ready) if ready else 'Nenhuma aula recebe este treino'
        for status, reason in reasons.items():
            hours = [entry_hour(entry) for entry in day_entries if entry['status'] == status]
            if hours:
                day['notes'].append(f"{join_words(hours)}: {reason[len(hours) > 1]}.")
        canceled = (preview or {}).get('canceled_by_weekday', {}).get(day['weekday'], 0)
        if canceled:
            day['notes'].append(f"{_classes(canceled)} {'cancelada' if canceled == 1 else 'canceladas'}.")
        if not day_entries and not canceled:
            day['notes'].append('Não há aula desta modalidade neste dia.')


def entry_hour(entry) -> str:
    hour, minute = entry['session_date_label'].split(' ')[1].split(':')
    return f'{int(hour)}h{minute}' if minute != '00' else f'{int(hour)}h'


def _describe_resend_targets(days, destinations):
    for day in days:
        here = [item for item in destinations if item.weekday == day['weekday']]
        hours = {
            action: [hour_label(item.local_time) for item in here if item.action == action]
            for action in (CREATE, EDITED, OTHER, CLOSED)
        }
        receiving = [hour_label(item.local_time) for item in here if item.action not in (EDITED, OTHER, CLOSED, NO_PLAN)]
        day['classes_label'] = _classes_label(receiving) if receiving else 'Nenhuma aula recebe este treino'
        if hours[CREATE]:
            day['notes'].append(f'{join_words(hours[CREATE])}: ainda sem treino, passa a receber este.')
        if hours[EDITED]:
            day['notes'].append(f"{join_words(hours[EDITED])}: treino editado direto na aula, fica como está.")
        if hours[OTHER]:
            other = 'têm outro treino e ficam como estão' if len(hours[OTHER]) > 1 else 'tem outro treino e fica como está'
            day['notes'].append(f'{join_words(hours[OTHER])}: {other}.')


def _reading_notes(payload):
    """O que a leitura supôs ou deixou de fora, para o coach conferir."""
    notes = []
    numbered = payload.get('numbered_days') or []
    if numbered:
        readings = join_words(f"“{item['written']}” como {WEEKDAY_NAMES[item['weekday']]}" for item in numbered)
        notes.append({'title': 'Dias:', 'text': f'li {readings}. Se não for isso, escreva os dias no texto.'})
    kept_days = payload.get('kept_days') or []
    if kept_days:
        names = join_words(WEEKDAY_NAMES[weekday] for weekday in kept_days)
        notes.append({
            'title': f'{names}:',
            'text': f"já {'estava' if len(kept_days) == 1 else 'estavam'} nesta semana. Juntei com o texto novo.",
        })
    left_out = payload.get('left_out') or []
    if left_out:
        shown = join_words(f'“{line[:60]}{"…" if len(line) > 60 else ""}”' for line in left_out[:3])
        extra = f' e mais {len(left_out) - 3}' if len(left_out) > 3 else ''
        notes.append({'title': 'Não vai para o aluno:', 'text': f'{shown}{extra}, porque vem antes do primeiro dia.'})
    for day in payload.get('days', []) or []:
        blocks = day.get('blocks', []) or []
        if blocks and isinstance(day.get('weekday'), int) and not any(
            block.get('movements') or block.get('notes') for block in blocks
        ):
            notes.append({'title': f"{WEEKDAY_NAMES[day['weekday']]}:", 'text': 'tem título, mas nenhum exercício.'})
    return notes


def _week_notes(plan, preview, unlinked):
    """Avisos que não impedem o envio, mas que o coach precisa saber antes."""
    notes = _reading_notes(plan.parsed_payload or {})
    entries = (preview or {}).get('entries', [])
    without_plan = {}
    for entry in entries:
        if entry['status'] == 'skip_no_day_plan':
            without_plan.setdefault(entry['weekday_index'], []).append(entry_hour(entry))
    if len(without_plan) > 1:
        count = sum(len(hours) for hours in without_plan.values())
        notes.append({
            'title': f'{join_words(WEEKDAY_NAMES[weekday] for weekday in sorted(without_plan))}:',
            'text': f'o texto não tem treino para estes dias. {_classes(count)} ficam sem WOD.',
        })
        without_plan = {}
    for weekday, hours in without_plan.items():
        notes.append({
            'title': f'{WEEKDAY_NAMES[weekday]}, {join_words(hours)}:',
            'text': 'o texto não tem treino para este dia. ' + ('A aula fica' if len(hours) == 1 else 'As aulas ficam') + ' sem WOD.',
        })
    discarded = Counter()
    for entry in entries:
        for block in entry.get('discarded_blocks', []):
            discarded[(entry['weekday_index'], _BLOCK_NAMES.get(block['kind'], block['title']))] += 1
    for (weekday, title), count in sorted(discarded.items()):
        notes.append({
            'title': f'{title} de {WEEKDAY_NAMES[weekday].lower()}:',
            'text': f"não entra em {_classes(count)}, porque a modalidade não usa esse bloco.",
        })
    names = list(dict.fromkeys(item['display_name'] for item in unlinked))
    if names:
        notes.append({
            'title': 'Sem vídeo de demonstração:',
            'text': f"{join_words(names)}. O aluno vê só o nome." if len(names) <= 4 else '',
            'summary': f'{len(names)} exercícios. O aluno vê só o nome.', 'names': names if len(names) > 4 else [],
        })
    warnings = [
        warning.get('message', '') if isinstance(warning, dict) else str(warning)
        for warning in (plan.parsed_payload or {}).get('parse_warnings') or []
    ]
    if warnings:
        notes.append({'title': 'Observações do texto:', 'text': ' '.join(warnings)})
    return notes


_STATUS_VIEW = {
    SessionWorkoutStatus.PENDING_APPROVAL: ('Falta aprovar', 'wait'),
    SessionWorkoutStatus.PUBLISHED: ('Publicado', 'ok'),
    SessionWorkoutStatus.REJECTED: ('Devolvido', 'alert'),
    SessionWorkoutStatus.DRAFT: ('Rascunho na aula', 'wait'),
}


def _delivered_days(plan, batch, destinations):
    ours = [
        item for item in destinations
        if item.workout is not None and item.workout.replication_batch
        and item.workout.replication_batch.weekly_plan_id == plan.pk
    ]
    # Envios anteriores a esta versão não guardavam `delivered_version`; comparar
    # o conteúdo deles acusaria mudança só pelo formato novo.
    comparable = all('delivered_version' in (item.workout.structured_payload or {}) for item in ours)
    week_start = batch.target_week_start or plan.week_start
    planned = {day.get('weekday') for day in (plan.parsed_payload or {}).get('days', []) or []}
    days = []
    for weekday in range(7):
        sent = [item for item in ours if item.weekday == weekday]
        if not sent:
            continue
        waiting_new = [item for item in destinations if item.weekday == weekday and item.action == CREATE]
        changed = [item for item in sent if item.action == UPDATE and item.workout.status != SessionWorkoutStatus.REJECTED]
        statuses = Counter(item.workout.status for item in sent)
        if len(statuses) == 1:
            label, tone = _STATUS_VIEW.get(next(iter(statuses)), ('Conferir', 'wait'))
        else:
            label = ', '.join(
                f'{count} {_STATUS_VIEW.get(status, ("para conferir", ""))[0].lower()}' for status, count in statuses.items()
            )
            tone = 'alert' if statuses.get(SessionWorkoutStatus.REJECTED) else 'wait'
        notes = []
        if comparable and changed:
            label, tone = 'Ajuste não reenviado', 'alert'
        if comparable and waiting_new:
            notes.append(f'{join_words(hour_label(item.local_time) for item in waiting_new)}: sem este treino.')
        for reason in dict.fromkeys(item.workout.rejection_reason for item in sent if item.workout.rejection_reason):
            notes.append(f'Motivo: {reason}')
        edited = [hour_label(item.local_time) for item in sent if item.action == EDITED]
        if edited:
            notes.append(f'{join_words(edited)}: editado direto na aula.')
        if weekday not in planned:
            notes.append('Este dia saiu do texto. As aulas continuam com o treino enviado.')
        days.append({
            'weekday': weekday, 'name': WEEKDAY_NAMES[weekday],
            'date': f'{week_start + timedelta(days=weekday):%d/%m}',
            'hours': join_words(hour_label(item.local_time) for item in sent),
            'status': label, 'tone': tone, 'notes': notes,
            'can_fix': weekday in planned and any(item.action not in (CLOSED, EDITED) for item in sent),
            'has_unsent': bool(comparable and changed),
        })
    return days, ours


def _done_view(plan, batch, destinations, *, can_approve):
    days, ours = _delivered_days(plan, batch, destinations)
    pending = [item for item in ours if item.workout.status == SessionWorkoutStatus.PENDING_APPROVAL]
    published = [item for item in ours if item.workout.status == SessionWorkoutStatus.PUBLISHED]
    total = len(ours)
    has_unsent = any(day['has_unsent'] for day in days)
    # O lote nunca aprova mudança sensível; oferecer o botão seria um clique sem efeito.
    individual = workouts_needing_individual_approval([item.workout for item in pending]) if can_approve else []
    batch_count = len(pending) - len(individual)
    if len(published) == total:
        title = 'Os alunos já veem os treinos'
        text = f'{_classes(total)} com o treino publicado.'
    else:
        title = (
            f'Treino enviado para {_classes(total)}' if len(pending) == total
            else f"{_classes(len(pending))} {'espera' if len(pending) == 1 else 'esperam'} aprovação" if pending
            else 'Há treino para ajustar'
        )
        if not pending:
            text = 'Corrija e reenvie os dias marcados.'
        elif can_approve and individual:
            text = (
                f'{_classes(len(individual))} já publicada{"s" if len(individual) > 1 else ""} '
                f'{"mudaram" if len(individual) > 1 else "mudou"} de exercício ou carga. '
                'Por segurança, essa mudança é aprovada aula por aula.'
            )
        elif can_approve:
            text = 'Falta aprovar. Só depois disso os alunos veem.'
        else:
            text = 'Falta um Manager ou Owner aprovar. Só depois disso os alunos veem.'
    can_undo, undo_reason = batch_can_be_undone(batch)
    return {
        'title': title, 'text': text, 'days': days, 'batch_id': batch.pk,
        'pending_count': len(pending), 'approve_label': f'Aprovar {_classes(batch_count)}',
        # Aprovar com um ajuste parado publicaria a versão antiga.
        'can_approve': can_approve and batch_count > 0 and not has_unsent,
        'individual_label': f'Revisar {_classes(len(individual))} em Aprovações' if individual and not has_unsent else '',
        'approvals_href': f"{reverse('workout-approval-board')}?sensitive_only=on",
        'has_unsent': has_unsent, 'can_undo': can_undo, 'undo_reason': undo_reason,
        'planner_href': f"{reverse('workout-planner')}?week={(batch.target_week_start or plan.week_start).isoformat()}",
    }


def _recent_weeks(user, *, today, exclude_id=None):
    monday = today - timedelta(days=today.weekday())
    plans = (
        WeeklyWodPlan.objects.select_related('workout_program')
        .filter(created_by=user, week_start__gte=monday).exclude(pk=exclude_id)
        .order_by('week_start', '-updated_at', '-id')[:12]
    )
    weeks = []
    seen = set()
    for plan in plans:
        key = (plan.week_start, plan.workout_program_id)
        if key in seen or not (plan.parsed_payload or {}).get('days'):
            continue
        seen.add(key)
        weeks.append({
            'href': f"{reverse('workout-smart-paste')}?plano={plan.pk}",
            'label': f"{week_range_label(plan.week_start)}{f', {plan.workout_program.name}' if plan.workout_program else ''}",
            'status': 'enviada' if active_delivery_batch(plan) else 'rascunho',
        })
    return weeks[:4]


def resolve_step(*, plan, batch, has_errors, requested_step, fix_weekday):
    if plan is None or requested_step == STEP_PASTE or has_errors or not (plan.parsed_payload or {}).get('days'):
        return STEP_PASTE
    if batch is not None and requested_step != STEP_REVIEW and fix_weekday is None:
        return STEP_DONE
    return STEP_REVIEW


def build_week_workspace(
    *, plan, user, today, can_approve, has_errors, preview, unlinked, batch, requested_step='', fix_weekday=None,
):
    step = resolve_step(
        plan=plan, batch=batch, has_errors=has_errors, requested_step=requested_step, fix_weekday=fix_weekday,
    )
    order = (STEP_PASTE, STEP_REVIEW, STEP_DONE)
    week = {
        'step': step,
        'steps': [
            {'label': label, 'is_current': key == step, 'number': number}
            for number, (key, label) in enumerate(zip(order, ('Colar', 'Conferir', 'Pronto')), start=1)
        ],
        'range_label': week_range_label(plan.week_start) if plan else '',
        'program_name': plan.workout_program.name if plan and plan.workout_program else '',
        'paste_href': f"{reverse('workout-smart-paste')}?plano={plan.pk}&etapa=colar" if plan else '',
        'done_href': f"{reverse('workout-smart-paste')}?plano={plan.pk}" if plan else '',
        'review_href': f"{reverse('workout-smart-paste')}?plano={plan.pk}&etapa=conferir" if plan else '',
        'new_href': f"{reverse('workout-smart-paste')}?novo=1",
    }
    if step == STEP_PASTE:
        week['recent'] = _recent_weeks(user, today=today, exclude_id=getattr(plan, 'pk', None))
        week['edits_count'] = count_coach_edits(plan.parsed_payload) if plan else 0
        week['is_sent'] = batch is not None
        return week

    if step == STEP_DONE:
        week['done'] = _done_view(plan, batch, plan_destinations(plan, batch), can_approve=can_approve)
        return week

    days = _day_views(plan, only_weekday=fix_weekday)
    doubts = sum(day['doubts'] for day in days)
    fixing = fix_weekday is not None and batch is not None
    review = {
        'days': days, 'doubts': doubts, 'fixing': fixing, 'fix_weekday': fix_weekday if fixing else '',
        'is_resend': batch is not None, 'notes': [], 'blocked_reason': '',
        'title': f"Corrija o treino de {days[0]['name'].lower()}" if fixing and days else 'Confira a semana',
    }
    if batch is not None:
        destinations = [
            item for item in plan_destinations(plan, batch) if fix_weekday is None or item.weekday == fix_weekday
        ]
        _describe_resend_targets(days, destinations)
        changing = [item for item in destinations if item.action in (UPDATE, CREATE)]
        published = sum(
            1 for item in changing if item.workout is not None and item.workout.status == SessionWorkoutStatus.PUBLISHED
        )
        review['target_count'] = len(changing)
        review['primary_label'] = f'Reenviar para {_classes(len(changing))}'
        review['foot_note'] = (
            f"{_classes(len(changing))} {'muda' if len(changing) == 1 else 'mudam'} e "
            f"{'volta' if len(changing) == 1 else 'voltam'} para aprovação. As outras ficam como estão."
        )
        if published:
            review['foot_note'] += (
                f" {_classes(published)} já {'publicada sai' if published == 1 else 'publicadas saem'} do app dos alunos até ser"
                f"{'' if published == 1 else 'em'} aprovada{'' if published == 1 else 's'} de novo."
            )
        if not changing:
            review['foot_note'] = 'Nada mudou em relação ao treino que já está nas aulas.'
    else:
        _describe_send_targets(days, preview)
        review['notes'] = _week_notes(plan, preview, unlinked)
        totals = (preview or {}).get('totals', {})
        review['target_count'] = totals.get('sessions_creatable', 0)
        review['primary_label'] = f"Enviar para {_classes(review['target_count'])}"
        review['foot_note'] = 'Os alunos só veem o treino depois da aprovação.'
        if not review['target_count']:
            existing = totals.get('sessions_with_existing_workout', 0)
            if existing:
                review['blocked_reason'] = 'As aulas desta semana já têm treino. Para trocar, abra a aula no Calendário.'
                review['blocked_href'] = f"{reverse('workout-planner')}?week={plan.week_start.isoformat()}"
                review['blocked_action'] = 'Abrir o Calendário'
            else:
                program = f" de {week['program_name']}" if week['program_name'] else ''
                review['blocked_reason'] = (
                    f'Não há aula{program} aberta nos dias deste treino. Cadastre as aulas e volte aqui; o treino fica salvo.'
                )
                review['blocked_href'] = reverse('class-grid')
                review['blocked_action'] = 'Abrir a Grade de aulas'
    if doubts:
        review['primary_label'] = 'Resolver 1 dúvida' if doubts == 1 else f'Resolver {doubts} dúvidas'
        review['foot_note'] = (
            'O resto foi lido. Falta só isto para enviar.' if doubts == 1 else 'O resto foi lido. Faltam só as linhas em amarelo.'
        )
    week['review'] = review
    return week


__all__ = [
    'STEP_DONE', 'STEP_PASTE', 'STEP_REVIEW', 'WEEKDAY_NAMES', 'build_week_workspace', 'movement_name',
    'movement_options', 'resolve_step', 'week_range_label',
]
