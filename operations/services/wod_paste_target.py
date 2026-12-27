"""
ARQUIVO: em qual plano da semana uma nova colagem entra.

POR QUE ELE EXISTE:
- o coach pode colar a semana inteira ou um dia de cada vez. Nenhum dos dois pode apagar
  em silêncio o treino que já estava na mesma semana e modalidade.

PONTOS CRITICOS:
- dias novos somam ao plano. Uma correção substitui apenas os dias repetidos.
- texto sem dia fica num rascunho à parte até o coach dizer de qual dia é.
"""

from __future__ import annotations

from collections import namedtuple

from django.core.exceptions import ValidationError

from operations.services.wod_drafts import MAX_SOURCE_LENGTH
from operations.services.wod_input_contracts import join_new_days
from operations.services.wod_smartplan_weekly_parser import detect_and_convert_smartplan_weekly
from operations.services.wod_week_delivery import active_delivery_batch
from operations.services.wod_week_reader import parse_weekly_wod_text
from student_app.models import WeeklyWodPlan, WeeklyWodPlanStatus


# `absorbed` é o rascunho sem dia cujo texto passou para `plan`; sai depois que `plan` for salvo.
PasteTarget = namedtuple('PasteTarget', 'plan source_text kept_days absorbed')


def _is_waiting_for_day(plan) -> bool:
    return not (plan.parsed_payload or {}).get('days') and active_delivery_batch(plan) is None


def _has_no_day(source_text: str) -> bool:
    return not parse_weekly_wod_text(source_text)['days'] and detect_and_convert_smartplan_weekly(source_text) is None


def choose_paste_target(*, user, plan, week_start, workout_program, source_text) -> PasteTarget:
    """Plano que recebe o texto, já somado aos dias que ele tinha quando for o caso."""
    is_other_target = plan is not None and (
        plan.workout_program_id != workout_program.pk
        or (plan.week_start != week_start and active_delivery_batch(plan) is not None)
    )
    if plan is not None and not is_other_target and not _is_waiting_for_day(plan):
        return PasteTarget(plan, source_text, [], None)

    # Outra modalidade, ou outra semana de um treino já enviado, é outro plano: nunca
    # sobrescrever a programação que está nas aulas.
    candidates = [
        candidate for candidate in WeeklyWodPlan.objects.filter(
            created_by=user, week_start=week_start, workout_program=workout_program,
        ).order_by('-updated_at', '-id')
        if candidate.status == WeeklyWodPlanStatus.DRAFT or active_delivery_batch(candidate)
    ]
    waiting = plan if plan is not None and not is_other_target else next(filter(_is_waiting_for_day, candidates), None)
    existing = next((candidate for candidate in candidates if not _is_waiting_for_day(candidate)), None)
    if existing is None or _has_no_day(source_text):
        return PasteTarget(waiting, source_text, [], None)
    joined = join_new_days(existing.source_text, source_text)
    if joined:
        if len(joined[0]) > MAX_SOURCE_LENGTH:
            raise ValidationError(
                'Juntar os dias ultrapassaria 20.000 caracteres. A semana anterior foi mantida. Encurte o texto e tente de novo.'
            )
        return PasteTarget(existing, *joined, waiting)
    return PasteTarget(existing, source_text, [], waiting)


__all__ = ['choose_paste_target']
