"""
ARQUIVO: estado e reenvio de uma semana de WOD já enviada às aulas.

POR QUE ELE EXISTE:
- corrigir um dia depois do envio exigia abrir aula por aula, porque colar de
  novo pula as aulas que já têm WOD.

PONTOS CRITICOS:
- nunca sobrescrever WOD de outra origem nem edição feita direto na aula.
- todo conteúdo trocado volta para a aprovação; o aluno só vê PUBLISHED.
- aula com conteúdo idêntico não muda, para não derrubar treino já aprovado.
- a tela e a gravação usam a mesma regra (`_plan_destinations`).
"""

from __future__ import annotations

from collections import namedtuple
import json

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from operations.models import ClassSession, SessionStatus
from operations.services.wod_preview_contracts import lock_workout_policy_for_actor
from operations.services.wod_projection import (
    _extract_plan_days,
    _session_track_filter,
    _structured_projection_payload,
    _week_range,
    create_projected_workout,
    project_day_blocks,
    write_projected_blocks,
)
from operations.services.wod_replication_batches import workout_was_edited_in_class
from operations.services.wod_weekly_revision import confirm_weekly_plan
from operations.workout_support import route_workout_submission
from student_app.models import (
    ReplicationBatch,
    SessionWorkout,
    SessionWorkoutStatus,
    WeeklyWodPlan,
)


UPDATE = 'update'          # conteúdo mudou: troca e volta para aprovação
CREATE = 'create'          # aula sem WOD: recebe o treino do dia
UNCHANGED = 'unchanged'    # já está com este treino
EDITED = 'edited'          # alguém editou direto na aula: preservar
OTHER = 'other'            # WOD de outra origem: preservar
CLOSED = 'closed'          # aula concluída ou cancelada
NO_PLAN = 'no_plan'        # o texto não tem treino para este dia ou esta aula

Destination = namedtuple('Destination', 'session weekday local_time workout blocks action')

_SETTLED_STATUSES = (SessionWorkoutStatus.PENDING_APPROVAL, SessionWorkoutStatus.PUBLISHED)


def _canonical(blocks):
    return json.dumps(blocks or [], sort_keys=True, ensure_ascii=False, default=str)


def active_delivery_batch(plan):
    """Último envio que ainda tem treino nas aulas; None quando a semana está por enviar."""
    if plan is None or plan.pk is None:
        return None
    return (
        plan.replication_batches.filter(undone_at__isnull=True, session_workouts__isnull=False)
        .distinct().order_by('-created_at', '-id').first()
    )


def _destination_action(*, plan, session, workout, blocks):
    ours = workout is not None and workout.replication_batch and workout.replication_batch.weekly_plan_id == plan.pk
    if session.status in (SessionStatus.CANCELED, SessionStatus.COMPLETED):
        return CLOSED
    if workout is not None and not ours:
        return OTHER
    if workout is not None and workout_was_edited_in_class(workout):
        return EDITED
    if not blocks:
        return NO_PLAN
    if workout is None:
        return CREATE
    same_content = _canonical(blocks) == _canonical((workout.structured_payload or {}).get('blocks'))
    return UNCHANGED if same_content and workout.status in _SETTLED_STATUSES else UPDATE


def plan_destinations(plan, batch, *, lock=False):
    """O que o reenvio faria em cada aula da semana, na ordem da grade."""
    start, end = _week_range(batch.target_week_start or plan.week_start)
    sessions = _session_track_filter(
        ClassSession.objects.filter(scheduled_at__gte=start, scheduled_at__lt=end),
        plan, batch.class_type_filter,
    ).select_related('workout_program').order_by('scheduled_at', 'id')
    if lock:
        sessions = sessions.select_for_update(of=('self',))
    sessions = list(sessions)
    workouts = (
        SessionWorkout.objects.select_related('replication_batch')
        .filter(session_id__in=[session.pk for session in sessions]).order_by('session_id')
    )
    if lock:
        workouts = workouts.select_for_update(of=('self',))
    workouts = {workout.session_id: workout for workout in workouts}
    days = _extract_plan_days(plan)
    destinations = []
    for session in sessions:
        local_time = timezone.localtime(session.scheduled_at)
        day_plan = days.get(local_time.weekday())
        blocks = project_day_blocks(day_plan=day_plan, session=session)[0] if day_plan is not None else []
        workout = workouts.get(session.pk)
        destinations.append(Destination(
            session=session, weekday=local_time.weekday(), local_time=local_time, workout=workout,
            blocks=blocks, action=_destination_action(plan=plan, session=session, workout=workout, blocks=blocks),
        ))
    return destinations


def _ensure_days_are_resolved(plan, weekdays):
    for day in (plan.parsed_payload or {}).get('days', []):
        if weekdays is not None and day.get('weekday') not in weekdays:
            continue
        if any(
            not movement.get('movement_slug')
            for block in day.get('blocks', []) for movement in block.get('movements', [])
        ):
            raise ValidationError('Resolva as dúvidas marcadas antes de reenviar.')


@transaction.atomic
def resend_week(*, weekly_plan, actor, expected_revision, weekday=None):
    """Leva os ajustes às aulas já enviadas: um dia só ou todos os que mudaram."""
    lock_workout_policy_for_actor(actor)
    plan = WeeklyWodPlan.objects.select_for_update().get(pk=weekly_plan.pk)
    if plan.revision != expected_revision:
        raise ValidationError('O treino mudou em outra aba. Confira a versão atual antes de reenviar.')
    batch = active_delivery_batch(plan)
    if batch is None:
        raise ValidationError('Este envio não está mais nas aulas. Confira a semana e envie de novo.')
    batch = ReplicationBatch.objects.select_for_update().get(pk=batch.pk)
    _ensure_days_are_resolved(plan, None if weekday is None else {weekday})

    changed = 0
    created = 0
    for destination in plan_destinations(plan, batch, lock=True):
        if weekday is not None and destination.weekday != weekday:
            continue
        workout = destination.workout
        if destination.action == CREATE:
            workout = create_projected_workout(
                weekly_plan=plan, session=destination.session, batch=batch, actor=actor, blocks=destination.blocks,
            )
            created += 1
        elif destination.action == UPDATE:
            workout.blocks.all().delete()
            workout.version += 1
            workout.approved_by = None
            workout.approved_at = None
            workout.structured_payload = _structured_projection_payload(
                weekly_plan=plan, blocks=destination.blocks, version=workout.version,
            )
            workout.save(update_fields=[
                'version', 'approved_by', 'approved_at', 'structured_payload', 'updated_at',
            ])
            write_projected_blocks(workout=workout, blocks=destination.blocks)
        else:
            continue
        changed += 1
        route_workout_submission(actor=actor, workout=workout, source='smart_paste')
    if created:
        batch.sessions_created += created
        batch.save(update_fields=['sessions_created', 'updated_at'])
    confirm_weekly_plan(plan)
    return changed


__all__ = [
    'CLOSED', 'CREATE', 'EDITED', 'NO_PLAN', 'OTHER', 'UNCHANGED', 'UPDATE',
    'active_delivery_batch', 'plan_destinations', 'resend_week',
]
