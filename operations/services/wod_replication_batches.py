"""
ARQUIVO: regras de desfazer replicacao por lote do Smart Paste.
"""

from __future__ import annotations

from datetime import timedelta

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from auditing import log_audit_event
from operations.services.wod_weekly_revision import save_weekly_plan_revision
from student_app.models import ReplicationBatch, SessionWorkoutStatus, WeeklyWodPlan, WeeklyWodPlanStatus


UNDO_WINDOW = timedelta(hours=24)

# O aluno só vê PUBLISHED. Enquanto o envio espera aprovação, apagar é seguro.
_UNDOABLE_STATUSES = {SessionWorkoutStatus.DRAFT, SessionWorkoutStatus.PENDING_APPROVAL}


def workout_was_edited_in_class(workout) -> bool:
    """O editor da aula sobe a versão; o envio semanal registra a que entregou."""
    delivered_version = (workout.structured_payload or {}).get('delivered_version', 1)
    return workout.version != delivered_version


def _undo_blocker(batch, workouts) -> str:
    if batch is None:
        return 'Nenhum envio disponível.'
    if batch.undone_at is not None:
        return 'Este envio já foi desfeito.'
    if timezone.now() - batch.created_at > UNDO_WINDOW:
        return 'O prazo de 24 horas para desfazer já passou. Use “Corrigir este dia”.'
    if any(workout.status not in _UNDOABLE_STATUSES for workout in workouts):
        return 'Este envio já tem treino aprovado ou devolvido. Use “Corrigir este dia”.'
    if any(workout_was_edited_in_class(workout) for workout in workouts):
        return 'Um destes treinos foi editado direto na aula. Desfazer apagaria essa edição.'
    return ''


def batch_can_be_undone(batch) -> tuple[bool, str]:
    reason = _undo_blocker(batch, list(batch.session_workouts.all()) if batch is not None else [])
    return not reason, reason


@transaction.atomic
def undo_replication_batch(*, batch, actor=None):
    """Remove os WODs do envio e devolve a semana para conferência, sem perder os ajustes."""
    plan = WeeklyWodPlan.objects.select_for_update().get(pk=batch.weekly_plan_id)
    batch = ReplicationBatch.objects.select_for_update().get(pk=batch.pk)
    # A aprovação trava as mesmas linhas: quem chegar depois relê o status real.
    workouts = list(batch.session_workouts.select_for_update().order_by('session_id'))
    reason = _undo_blocker(batch, workouts)
    if reason:
        raise ValidationError(reason)
    session_ids = [workout.session_id for workout in workouts]
    batch.session_workouts.all().delete()
    batch.undone_at = timezone.now()
    batch.save(update_fields=['undone_at', 'updated_at'])
    if plan.status != WeeklyWodPlanStatus.DRAFT:
        plan.status = WeeklyWodPlanStatus.DRAFT
        save_weekly_plan_revision(plan, fields=('status',))
    log_audit_event(
        actor=actor,
        action='weekly_wod_delivery_undone',
        target=batch,
        description='Envio semanal de WODs desfeito antes da aprovação.',
        metadata={'weekly_plan_id': plan.pk, 'session_ids': session_ids},
    )
    return len(session_ids)


__all__ = ['UNDO_WINDOW', 'batch_can_be_undone', 'undo_replication_batch', 'workout_was_edited_in_class']
