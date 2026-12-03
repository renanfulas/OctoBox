"""Fila operacional Curva: trabalho, SLO, ownership e transicoes."""

from __future__ import annotations

import logging
from datetime import datetime, time, timedelta

from django.db import transaction
from django.utils import timezone

from .models import (
    PublicWorkoutLoadLog,
    PublicWorkoutMealPlan,
    PublicWorkoutProfessional,
    PublicWorkoutProfessionalRole,
    PublicWorkoutProgram,
    PublicWorkoutSubscription,
    PublicWorkoutSubscriptionStatus,
    PublicWorkoutTier,
    PublicWorkoutWorkItem,
    PublicWorkoutWorkItemStatus,
    PublicWorkoutWorkItemType,
)
from .service_policy import get_tier_service_policy, operations_enabled

logger = logging.getLogger(__name__)

_ACTIVE_ITEM_STATUSES = (
    PublicWorkoutWorkItemStatus.OPEN,
    PublicWorkoutWorkItemStatus.IN_PROGRESS,
    PublicWorkoutWorkItemStatus.BLOCKED,
)


def _professional_for(role: str):
    return PublicWorkoutProfessional.objects.filter(role=role, is_active=True).order_by('id').first()


def _create_item(*, subscription, item_type, due_hours, effort_minutes, role):
    policy = get_tier_service_policy(subscription.tier)
    return PublicWorkoutWorkItem.objects.get_or_create(
        subscription=subscription,
        item_type=item_type,
        cycle_key='onboarding',
        defaults={
            'account': subscription.account,
            'status': PublicWorkoutWorkItemStatus.OPEN,
            'priority': policy.priority,
            'estimated_effort_minutes': effort_minutes,
            'assigned_to': _professional_for(role),
            'due_at': timezone.now() + timedelta(hours=due_hours),
        },
    )


def ensure_required_work_items(subscription_id: int) -> list[PublicWorkoutWorkItem]:
    """Abre somente trabalho cujas pre-condicoes ja foram cumpridas."""
    if not operations_enabled():
        return []
    created_items = []
    with transaction.atomic():
        subscription = (
            PublicWorkoutSubscription.objects.select_for_update().select_related('account').get(pk=subscription_id)
        )
        if subscription.status != PublicWorkoutSubscriptionStatus.ACTIVE:
            return []
        policy = get_tier_service_policy(subscription.tier)
        account = subscription.account

        has_training_profile = hasattr(account, 'training_profile')
        has_active_program = bool(
            subscription.plan_slug
            and PublicWorkoutProgram.objects.filter(slug=subscription.plan_slug, is_active=True).exists()
        )
        if has_training_profile and not has_active_program:
            item, created = _create_item(
                subscription=subscription,
                item_type=PublicWorkoutWorkItemType.TRAINING_PROGRAM,
                due_hours=policy.training_initial_slo_hours,
                effort_minutes=policy.training_initial_effort_minutes,
                role=PublicWorkoutProfessionalRole.TREINO,
            )
            if created:
                created_items.append(item)
                logger.info(
                    'curva_work_item_created item_id=%s subscription_id=%s item_type=%s due_at=%s',
                    item.pk, subscription.pk, item.item_type, item.due_at.isoformat(),
                )

        needs_nutrition = subscription.tier in (PublicWorkoutTier.COMPLETO, PublicWorkoutTier.PREMIUM)
        has_nutrition_profile = hasattr(account, 'nutrition_profile')
        has_meal_plan = PublicWorkoutMealPlan.objects.filter(account=account, is_active=True).exists()
        if (
            needs_nutrition and has_nutrition_profile and not has_meal_plan
            and policy.nutrition_initial_slo_hours is not None
            and policy.nutrition_initial_effort_minutes is not None
        ):
            item, created = _create_item(
                subscription=subscription,
                item_type=PublicWorkoutWorkItemType.NUTRITION_PLAN,
                due_hours=policy.nutrition_initial_slo_hours,
                effort_minutes=policy.nutrition_initial_effort_minutes,
                role=PublicWorkoutProfessionalRole.NUTRICAO,
            )
            if created:
                created_items.append(item)
                logger.info(
                    'curva_work_item_created item_id=%s subscription_id=%s item_type=%s due_at=%s',
                    item.pk, subscription.pk, item.item_type, item.due_at.isoformat(),
                )
    return created_items


def transition_work_item(item_id: int, *, to_status: str, actual_effort_minutes=None, blocked_reason=''):
    allowed = {
        PublicWorkoutWorkItemStatus.OPEN: {
            PublicWorkoutWorkItemStatus.IN_PROGRESS, PublicWorkoutWorkItemStatus.BLOCKED,
            PublicWorkoutWorkItemStatus.DONE, PublicWorkoutWorkItemStatus.CANCELED,
        },
        PublicWorkoutWorkItemStatus.IN_PROGRESS: {
            PublicWorkoutWorkItemStatus.BLOCKED, PublicWorkoutWorkItemStatus.DONE,
            PublicWorkoutWorkItemStatus.CANCELED,
        },
        PublicWorkoutWorkItemStatus.BLOCKED: {
            PublicWorkoutWorkItemStatus.IN_PROGRESS, PublicWorkoutWorkItemStatus.DONE,
            PublicWorkoutWorkItemStatus.CANCELED,
        },
        PublicWorkoutWorkItemStatus.DONE: set(),
        PublicWorkoutWorkItemStatus.CANCELED: set(),
    }
    with transaction.atomic():
        item = PublicWorkoutWorkItem.objects.select_for_update().get(pk=item_id)
        if to_status == item.status:
            return item
        if to_status not in allowed[item.status]:
            raise ValueError(f'transicao de work item invalida: {item.status} -> {to_status}')
        from_status = item.status
        now = timezone.now()
        if to_status == PublicWorkoutWorkItemStatus.IN_PROGRESS and item.started_at is None:
            item.started_at = now
        if to_status == PublicWorkoutWorkItemStatus.DONE:
            item.completed_at = now
            if actual_effort_minutes is not None:
                item.actual_effort_minutes = actual_effort_minutes
        item.blocked_reason = blocked_reason if to_status == PublicWorkoutWorkItemStatus.BLOCKED else ''
        item.status = to_status
        item.save(update_fields=[
            'status', 'started_at', 'completed_at', 'actual_effort_minutes',
            'blocked_reason', 'updated_at',
        ])
        logger.info(
            'curva_work_item_transition item_id=%s from_status=%s to_status=%s overdue=%s',
            item.pk, from_status, to_status, item.due_at < now,
        )
        return item


def complete_onboarding_work_item(*, subscription, item_type: str) -> PublicWorkoutWorkItem | None:
    item = PublicWorkoutWorkItem.objects.filter(
        subscription=subscription, item_type=item_type, cycle_key='onboarding',
        status__in=_ACTIVE_ITEM_STATUSES,
    ).order_by('created_at').first()
    if item is None:
        return None
    return transition_work_item(item.pk, to_status=PublicWorkoutWorkItemStatus.DONE)


def cancel_open_work_items(subscription_id: int) -> int:
    count = 0
    for item_id in PublicWorkoutWorkItem.objects.filter(
        subscription_id=subscription_id, status__in=_ACTIVE_ITEM_STATUSES,
    ).values_list('id', flat=True):
        transition_work_item(item_id, to_status=PublicWorkoutWorkItemStatus.CANCELED)
        count += 1
    return count


def ensure_recurring_review_work_items(*, now=None) -> list[PublicWorkoutWorkItem]:
    """Abre revisoes Premium da semana uma unica vez.

    Sem registro de treino recente, abre contato leve em vez de uma revisao
    tecnica vazia. Nutricao ainda nao possui check-in estruturado; havendo
    plano ativo, a revisao semanal contratada e aberta normalmente.
    """
    if not operations_enabled():
        return []
    now = now or timezone.now()
    cycle_key = f'{now.isocalendar().year}-W{now.isocalendar().week:02d}'
    created_items = []
    subscriptions = PublicWorkoutSubscription.objects.filter(
        status=PublicWorkoutSubscriptionStatus.ACTIVE,
        tier=PublicWorkoutTier.PREMIUM,
    ).select_related('account')
    for subscription in subscriptions:
        policy = get_tier_service_policy(subscription.tier)
        recent_since = now.date() - timedelta(days=policy.training_review_cadence_days or 7)
        has_recent_training = PublicWorkoutLoadLog.objects.filter(
            account=subscription.account, performed_on__gte=recent_since,
        ).exists()
        training_type = (
            PublicWorkoutWorkItemType.TRAINING_REVIEW
            if has_recent_training else PublicWorkoutWorkItemType.CUSTOMER_SUCCESS_CONTACT
        )
        training_role = PublicWorkoutProfessionalRole.TREINO
        item, created = PublicWorkoutWorkItem.objects.get_or_create(
            subscription=subscription, item_type=training_type, cycle_key=cycle_key,
            defaults={
                'account': subscription.account,
                'priority': policy.priority,
                'estimated_effort_minutes': (
                    policy.training_review_effort_minutes if has_recent_training else 10
                ),
                'assigned_to': _professional_for(training_role),
                'due_at': now + timedelta(hours=48),
            },
        )
        if created:
            created_items.append(item)

        if PublicWorkoutMealPlan.objects.filter(account=subscription.account, is_active=True).exists():
            item, created = PublicWorkoutWorkItem.objects.get_or_create(
                subscription=subscription,
                item_type=PublicWorkoutWorkItemType.NUTRITION_REVIEW,
                cycle_key=cycle_key,
                defaults={
                    'account': subscription.account,
                    'priority': policy.priority,
                    'estimated_effort_minutes': policy.nutrition_review_effort_minutes or 30,
                    'assigned_to': _professional_for(PublicWorkoutProfessionalRole.NUTRICAO),
                    'due_at': now + timedelta(hours=48),
                },
            )
            if created:
                created_items.append(item)
    return created_items


BLOCK_RENEWAL_CYCLE_PREFIX = 'block-'


def block_renewal_cycle_key(program) -> str:
    """Um item de renovação por VERSÃO publicada: publicar v2 abre o próximo."""
    return f'{BLOCK_RENEWAL_CYCLE_PREFIX}{program.pk}'


def ensure_block_renewal_work_items(*, now=None) -> list[PublicWorkoutWorkItem]:
    """Abre "montar o próximo bloco" quando o bloco ativo entra na última
    semana — ou já está se repetindo — para TODOS os tiers.

    O programa nunca expira: `periodization.block_position` cicla até sair
    versão nova. Sem esta fila o aluno repete o mesmo bloco em silêncio.
    Reusa TRAINING_REVIEW (já conta na capacidade do treinador) e se
    distingue da revisão semanal Premium pelo `cycle_key` `block-<program>`.
    Nada aqui aparece para o aluno.
    """
    if not operations_enabled():
        return []
    from .periodization import block_position
    from .risk_signals import BLOCK_ENDING_SOON_DAYS

    now = now or timezone.now()
    today = timezone.localdate(now)
    subscriptions = list(
        PublicWorkoutSubscription.objects.filter(
            status=PublicWorkoutSubscriptionStatus.ACTIVE, plan_slug__isnull=False,
        ).exclude(plan_slug='').select_related('account')
    )
    programs_by_slug = {
        program.slug: program
        for program in PublicWorkoutProgram.objects.filter(
            is_active=True, slug__in={subscription.plan_slug for subscription in subscriptions},
        )
    }
    created_items = []
    for subscription in subscriptions:
        program = programs_by_slug.get(subscription.plan_slug)
        if program is None:
            continue
        position = block_position(program.payload, today=today)
        if position is None or position.days_until_end > BLOCK_ENDING_SOON_DAYS:
            continue
        policy = get_tier_service_policy(subscription.tier)
        due_at = timezone.make_aware(datetime.combine(position.ends_on, time.min))
        item, created = PublicWorkoutWorkItem.objects.get_or_create(
            subscription=subscription,
            item_type=PublicWorkoutWorkItemType.TRAINING_REVIEW,
            cycle_key=block_renewal_cycle_key(program),
            defaults={
                'account': subscription.account,
                'priority': policy.priority,
                # Montar o próximo bloco custa parecido com montar o primeiro.
                'estimated_effort_minutes': policy.training_initial_effort_minutes,
                'assigned_to': _professional_for(PublicWorkoutProfessionalRole.TREINO),
                'due_at': due_at,
            },
        )
        if created:
            created_items.append(item)
            logger.info(
                'curva_block_renewal_item_created item_id=%s subscription_id=%s program_id=%s due_at=%s',
                item.pk, subscription.pk, program.pk, item.due_at.isoformat(),
            )
    return created_items


def complete_block_renewal_work_items(*, subscription, published_program) -> int:
    """Publicou versão nova: o trabalho de renovação das versões anteriores
    está feito. Roda mesmo com a flag desligada — só fecha o que existe."""
    count = 0
    for item_id in PublicWorkoutWorkItem.objects.filter(
        subscription=subscription,
        item_type=PublicWorkoutWorkItemType.TRAINING_REVIEW,
        cycle_key__startswith=BLOCK_RENEWAL_CYCLE_PREFIX,
        status__in=_ACTIVE_ITEM_STATUSES,
    ).exclude(cycle_key=block_renewal_cycle_key(published_program)).values_list('id', flat=True):
        transition_work_item(item_id, to_status=PublicWorkoutWorkItemStatus.DONE)
        count += 1
    return count


__all__ = [
    'block_renewal_cycle_key', 'cancel_open_work_items', 'complete_block_renewal_work_items',
    'complete_onboarding_work_item', 'ensure_block_renewal_work_items',
    'ensure_recurring_review_work_items', 'ensure_required_work_items', 'transition_work_item',
]
