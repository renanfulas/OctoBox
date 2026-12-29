"""Plano semanal de WOD e seus dias de treino."""

from __future__ import annotations

from django.conf import settings
from django.db import models

from model_support.base import TimeStampedModel


class WeeklyWodPlanStatus(models.TextChoices):
    DRAFT = 'draft', 'Rascunho'
    CONFIRMED = 'confirmed', 'Confirmado'


class WeeklyWodPlanWeekday(models.IntegerChoices):
    MONDAY = 0, 'Segunda'
    TUESDAY = 1, 'Terca'
    WEDNESDAY = 2, 'Quarta'
    THURSDAY = 3, 'Quinta'
    FRIDAY = 4, 'Sexta'
    SATURDAY = 5, 'Sabado'
    SUNDAY = 6, 'Domingo'


class WeeklyWodPlan(TimeStampedModel):
    week_start = models.DateField()
    workout_program = models.ForeignKey(
        'boxcore.WorkoutProgram',
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='weekly_wod_plans',
    )
    label = models.CharField(max_length=140, blank=True)
    source_text = models.TextField(blank=True)
    parsed_payload = models.JSONField(default=dict, blank=True)
    revision = models.PositiveIntegerField(default=1)
    status = models.CharField(max_length=24, choices=WeeklyWodPlanStatus.choices, default=WeeklyWodPlanStatus.DRAFT)
    # on_delete=DO_NOTHING: ver control.services.delete_user_safely e o
    # comentario completo em dashboard/models.py.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.DO_NOTHING,
        null=True,
        blank=True,
        related_name='weekly_wod_plans_created',
    )

    class Meta:
        ordering = ['-week_start', '-created_at', '-id']
        indexes = [
            models.Index(fields=['status', '-week_start'], name='weekly_wod_plan_status_week'),
            models.Index(fields=['workout_program', 'week_start'], name='weekly_wod_program_week'),
        ]

    def __str__(self):
        return self.label or f'Plano semanal {self.week_start:%d/%m/%Y}'


class DayPlan(TimeStampedModel):
    weekly_plan = models.ForeignKey(WeeklyWodPlan, on_delete=models.CASCADE, related_name='days')
    weekday = models.PositiveSmallIntegerField(choices=WeeklyWodPlanWeekday.choices)
    sort_order = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ['sort_order', 'weekday', 'id']
        constraints = [
            models.UniqueConstraint(fields=['weekly_plan', 'weekday'], name='unique_weekly_wod_plan_weekday'),
            models.UniqueConstraint(fields=['weekly_plan', 'sort_order'], name='unique_weekly_wod_plan_day_order'),
        ]

    def __str__(self):
        return f'{self.weekly_plan} - {self.get_weekday_display()}'
