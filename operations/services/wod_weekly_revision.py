"""Escritas monotônicas do plano semanal em edições concorrentes."""

from django.core.exceptions import ValidationError
from django.db.models import F
from django.utils import timezone

from student_app.models import WeeklyWodPlan, WeeklyWodPlanStatus


def save_weekly_plan_revision(plan, *, fields=None):
    if plan.pk is None:
        plan.save()
        return plan
    expected = plan.revision
    names = fields or (
        'week_start', 'workout_program_id', 'label', 'source_text',
        'parsed_payload', 'status', 'created_by_id',
    )
    values = {name: getattr(plan, name) for name in names}
    now = timezone.now()
    changed = WeeklyWodPlan.objects.filter(pk=plan.pk, revision=expected).update(
        **values, revision=F('revision') + 1, updated_at=now,
    )
    if not changed:
        raise ValidationError('O rascunho mudou em outra aba. Confira a versão atual antes de continuar.')
    plan.revision += 1
    plan.updated_at = now
    return plan


def confirm_weekly_plan(plan):
    """Registra que o coach conferiu e enviou a semana."""
    normalization = (plan.parsed_payload or {}).get('weekly_normalization') or {}
    accepting = normalization.get('status') == 'awaiting_coach_review'
    if plan.status == WeeklyWodPlanStatus.CONFIRMED and not accepting:
        return plan
    if accepting:
        normalization['status'] = 'coach_accepted'
    plan.status = WeeklyWodPlanStatus.CONFIRMED
    return save_weekly_plan_revision(plan, fields=('status', 'parsed_payload'))


__all__ = ['confirm_weekly_plan', 'save_weekly_plan_revision']
