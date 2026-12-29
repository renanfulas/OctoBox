"""Transactional outbox do Curva, drenada sem broker externo."""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from .models import PublicWorkoutOutboxMessage, PublicWorkoutOutboxStatus


TOPIC_PROGRAM_READY = 'program_ready'
TOPIC_MEAL_PLAN_READY = 'meal_plan_ready'
TOPIC_WAITLIST_INVITE = 'waitlist_invite'
TOPIC_STAFF_NEW_SUBSCRIPTION = 'staff_new_subscription'
TOPIC_STAFF_WORK_ITEM_OPENED = 'staff_work_item_opened'
TOPIC_CLIENT_SUBSCRIPTION_ACTIVE = 'client_subscription_active'
TOPIC_CLIENT_SUBSCRIPTION_CANCELED = 'client_subscription_canceled'
TOPIC_TRAINING_COMPLETED = 'training_completed'
TOPIC_PUSH_WELCOME = 'push_welcome'
TOPIC_PROGRAM_PUSH_READY = 'program_push_ready'
TOPIC_STAFF_TRAINING_COMPLETED = 'staff_training_completed'
MAX_ATTEMPTS = 5
PROCESSING_LEASE_MINUTES = 10
logger = logging.getLogger(__name__)


def enqueue_outbox(*, topic: str, aggregate_type: str, aggregate_id, version: int, payload=None):
    key = f'{topic}:{aggregate_type}:{aggregate_id}:v{version}'
    message, _created = PublicWorkoutOutboxMessage.objects.get_or_create(
        idempotency_key=key,
        defaults={
            'topic': topic, 'aggregate_type': aggregate_type,
            'aggregate_id': str(aggregate_id), 'version': version,
            'payload': payload or {},
        },
    )
    return message


def _dispatch(message) -> bool:
    if message.topic in (
        TOPIC_TRAINING_COMPLETED, TOPIC_PUSH_WELCOME, TOPIC_PROGRAM_PUSH_READY, TOPIC_STAFF_TRAINING_COMPLETED,
    ):
        from .push import configured, notify_account, notify_staff, send

        if not configured():
            raise RuntimeError('push nao configurado; mensagem retida para nova tentativa')
        base_url = str(getattr(settings, 'PUBLIC_WORKOUT_PUBLIC_BASE_URL', '') or '').strip()
        # TOPIC_STAFF_TRAINING_COMPLETED e' alerta interno de staff (mesma
        # tolerancia de TOPIC_STAFF_NEW_SUBSCRIPTION mais abaixo): o link e'
        # so' um atalho pra ficha do aluno, nao o conteudo principal do push —
        # nao deve falhar so' por faltar PUBLIC_WORKOUT_PUBLIC_BASE_URL.
        if not base_url and message.topic != TOPIC_STAFF_TRAINING_COMPLETED:
            raise RuntimeError('PUBLIC_WORKOUT_PUBLIC_BASE_URL nao configurada')
        if message.topic == TOPIC_STAFF_TRAINING_COMPLETED:
            from .models import PublicWorkoutTrainingSession

            session = PublicWorkoutTrainingSession.objects.select_related('account').get(pk=message.aggregate_id)
            from student_app.views.public_workout_views import PUBLIC_WORKOUT_LIBRARY

            plan = PUBLIC_WORKOUT_LIBRARY.get(session.plan_slug)
            label = plan.short_name if plan else session.account.email
            if session.outcome == 'partial':
                title, body = 'Treino parcial', f'{label} encerrou o treino como parcial'
            else:
                title, body = 'Treino concluído', f'{label} terminou o treino'
            link = f'{base_url.rstrip("/")}/public-workouts/alunos/{session.account_id}/' if base_url else ''
            # Sem rastreio por destinatario, igual TOPIC_STAFF_NEW_SUBSCRIPTION:
            # notify_staff ja devolve True quando nao ha assinatura staff ativa
            # (nada a fazer) ou quando pelo menos um aparelho recebeu — so'
            # falha total volta pra fila.
            return notify_staff(title=title, body=body, url=link, tag=f'staff-workout-{session.pk}')
        if message.topic == TOPIC_TRAINING_COMPLETED:
            from .models import PublicWorkoutTrainingSession

            session = PublicWorkoutTrainingSession.objects.get(pk=message.aggregate_id)
            return notify_account(
                account_id=session.account_id, title='Treino concluído',
                body='Sua sessão foi registrada. Bom trabalho!',
                url=f'{base_url.rstrip("/")}/renan/{session.plan_slug}',
                tag=f'workout-{session.pk}',
            )
        if message.topic == TOPIC_PROGRAM_PUSH_READY:
            from .models import PublicWorkoutProgram, PublicWorkoutSubscription

            program = PublicWorkoutProgram.objects.get(pk=message.aggregate_id)
            account_id = PublicWorkoutSubscription.objects.filter(
                plan_slug=program.slug,
            ).values_list('account_id', flat=True).first()
            if account_id is None:
                return True
            return notify_account(
                account_id=account_id, title='Treino atualizado',
                body='Seu novo programa Curva está disponível.',
                url=f'{base_url.rstrip("/")}/renan/{program.slug}',
                tag=f'program-{program.pk}',
            )
        from .models import PublicWorkoutPushSubscription

        subscription = PublicWorkoutPushSubscription.objects.get(pk=message.aggregate_id)
        if subscription.revoked_at is not None:
            return True
        plan_slug = str(message.payload.get('plan_slug') or '')
        return send(
            subscription=subscription, title='Avisos ativados',
            body='Este dispositivo receberá atualizações importantes da Curva.',
            url=f'{base_url.rstrip("/")}/renan/{plan_slug}', tag='curva-push-enabled',
        )
    base_url = str(getattr(settings, 'PUBLIC_WORKOUT_PUBLIC_BASE_URL', '') or '').strip()

    # TOPIC_STAFF_NEW_SUBSCRIPTION nunca EXIGE base_url (so' usa, se
    # presente, pra montar o link de anamnese) — um alerta interno de
    # staff nao pode falhar por uma config que serve so' pra montar um
    # link a mais (notify_staff_new_subscription degrada sozinho sem ela).
    if message.topic == TOPIC_STAFF_NEW_SUBSCRIPTION:
        from .models import PublicWorkoutSubscriptionEvent
        from .notifications import notify_staff_new_subscription

        event = PublicWorkoutSubscriptionEvent.objects.select_related('subscription__account').get(
            pk=message.aggregate_id,
        )
        results = notify_staff_new_subscription(
            event.subscription, previous_status=event.from_status, base_url=base_url,
        )
        # Sem rastreio por destinatario (diferente de PublicWorkoutProgramDelivery):
        # um sucesso parcial conta como entregue pra nao reenviar pra quem
        # ja recebeu a cada retry — so falha total (ou lista vazia de nada
        # a enviar, que tambem nao e falha) volta pra fila.
        return (not results) or any(status == 'sent' for status in results.values())

    # Mesma regra do aviso de assinatura: base_url so' monta o link da fila.
    if message.topic == TOPIC_STAFF_WORK_ITEM_OPENED:
        from .models import PublicWorkoutWorkItem
        from .staff_alerts import notify_staff_work_item_opened

        item = PublicWorkoutWorkItem.objects.select_related('subscription', 'account', 'assigned_to').get(
            pk=message.aggregate_id,
        )
        results = notify_staff_work_item_opened(item, base_url=base_url)
        return (not results) or any(status == 'sent' for status in results.values())

    # TOPIC_CLIENT_SUBSCRIPTION_CANCELED tambem tolera base_url ausente —
    # o conteudo principal (confirmar o cancelamento) nao depende de link
    # nenhum; so o CTA de reativar fica de fora sem a config.
    if message.topic == TOPIC_CLIENT_SUBSCRIPTION_CANCELED:
        from .models import PublicWorkoutSubscription
        from .notifications import notify_client_subscription_canceled

        subscription = PublicWorkoutSubscription.objects.select_related('account').get(pk=message.aggregate_id)
        return notify_client_subscription_canceled(subscription, base_url=base_url)

    from .notifications import (
        notify_client_subscription_active,
        notify_meal_plan_ready,
        notify_program_ready,
        notify_waitlist_invitation,
    )

    if not base_url:
        raise RuntimeError('PUBLIC_WORKOUT_PUBLIC_BASE_URL nao configurada')
    # TOPIC_CLIENT_SUBSCRIPTION_ACTIVE EXIGE base_url (diferente do aviso
    # de staff): o link de anamnese e' o conteudo principal do e-mail pra
    # ALUNA, mandar sem ele deixaria o e-mail sem nenhuma acao possivel —
    # melhor reter na fila (RuntimeError acima) e dar erro visivel na
    # observabilidade do que mandar um e-mail de boas-vindas manco.
    if message.topic == TOPIC_CLIENT_SUBSCRIPTION_ACTIVE:
        from .models import PublicWorkoutSubscriptionEvent

        event = PublicWorkoutSubscriptionEvent.objects.select_related('subscription__account').get(
            pk=message.aggregate_id,
        )
        return notify_client_subscription_active(
            event.subscription, previous_status=event.from_status, base_url=base_url,
        )
    if message.topic == TOPIC_PROGRAM_READY:
        from .models import PublicWorkoutProgram
        return notify_program_ready(
            PublicWorkoutProgram.objects.get(pk=message.aggregate_id), base_url=base_url,
        )
    if message.topic == TOPIC_MEAL_PLAN_READY:
        from .models import PublicWorkoutMealPlan
        return notify_meal_plan_ready(
            PublicWorkoutMealPlan.objects.get(pk=message.aggregate_id), base_url=base_url,
        )
    if message.topic == TOPIC_WAITLIST_INVITE:
        from .models import PublicWorkoutWaitlistEntry
        return notify_waitlist_invitation(
            PublicWorkoutWaitlistEntry.objects.get(pk=message.aggregate_id), base_url=base_url,
        )
    raise RuntimeError(f'topico de outbox desconhecido: {message.topic}')


def drain_public_workout_outbox(*, limit: int = 25) -> dict[str, int]:
    counters = {'sent': 0, 'retried': 0, 'dead': 0, 'recovered': 0}
    now = timezone.now()
    stale_before = now - timedelta(minutes=PROCESSING_LEASE_MINUTES)
    recovered = PublicWorkoutOutboxMessage.objects.filter(
        status=PublicWorkoutOutboxStatus.PROCESSING,
        processing_started_at__lt=stale_before,
    ).update(
        status=PublicWorkoutOutboxStatus.PENDING,
        processing_started_at=None,
        next_attempt_at=now,
        last_error='lease de processamento expirou; mensagem recuperada',
    )
    counters['recovered'] = recovered
    if recovered:
        logger.warning('curva_outbox_lease_recovered count=%s', recovered)
    ids = list(PublicWorkoutOutboxMessage.objects.filter(
        status=PublicWorkoutOutboxStatus.PENDING,
        next_attempt_at__lte=now,
    ).order_by('next_attempt_at').values_list('id', flat=True)[:limit])
    for message_id in ids:
        with transaction.atomic():
            message = PublicWorkoutOutboxMessage.objects.select_for_update(skip_locked=True).filter(
                pk=message_id, status=PublicWorkoutOutboxStatus.PENDING,
            ).first()
            if message is None:
                continue
            message.status = PublicWorkoutOutboxStatus.PROCESSING
            message.processing_started_at = timezone.now()
            message.attempt_count += 1
            message.save(update_fields=['status', 'processing_started_at', 'attempt_count', 'updated_at'])
        try:
            delivered = _dispatch(message)
            if not delivered:
                raise RuntimeError('gateway nao confirmou a entrega')
        except Exception as exc:
            message.refresh_from_db()
            message.last_error = str(exc)[:255]
            message.processing_started_at = None
            if message.attempt_count >= MAX_ATTEMPTS:
                message.status = PublicWorkoutOutboxStatus.DEAD
                counters['dead'] += 1
            else:
                message.status = PublicWorkoutOutboxStatus.PENDING
                message.next_attempt_at = timezone.now() + timedelta(minutes=2 ** message.attempt_count)
                counters['retried'] += 1
            message.save(update_fields=[
                'status', 'processing_started_at', 'next_attempt_at', 'last_error', 'updated_at',
            ])
            logger.warning(
                'curva_outbox_delivery_failed message_id=%s topic=%s attempts=%s status=%s error_type=%s',
                message.pk, message.topic, message.attempt_count, message.status, type(exc).__name__,
            )
        else:
            message.status = PublicWorkoutOutboxStatus.SENT
            message.processing_started_at = None
            message.processed_at = timezone.now()
            message.last_error = ''
            message.save(update_fields=[
                'status', 'processing_started_at', 'processed_at', 'last_error', 'updated_at',
            ])
            counters['sent'] += 1
            logger.info(
                'curva_outbox_delivery_sent message_id=%s topic=%s attempts=%s',
                message.pk, message.topic, message.attempt_count,
            )
    if any(counters.values()):
        logger.info('curva_outbox_drain_summary counters=%s', counters)
    return counters


__all__ = ['drain_public_workout_outbox', 'enqueue_outbox']
