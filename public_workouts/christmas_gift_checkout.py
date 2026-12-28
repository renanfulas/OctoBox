"""Checkout direto do presente de Natal: o link abre a Stripe sem pedir e-mail antes.

O e-mail so' chega depois, digitado na Stripe. Por isso a conta nasce a partir
da sessao concluida, e quem ja' e' aluno tem a assinatura nova cancelada na
hora: sem isso, o mes seguinte seria cobrado em dobro.
"""

from __future__ import annotations

import logging
import uuid

from django.conf import settings
from django.db import transaction

from . import account_email_lookup, christmas_gift, email_lookup
from .contracts import current_contract_versions
from .models import (
    PublicWorkoutAcquisitionSession,
    PublicWorkoutCheckoutLead,
    PublicWorkoutGuaranteeModel,
    PublicWorkoutSubscriptionStatus,
    PublicWorkoutTier,
)
from .stripe_checkout import PublicWorkoutStripeNotConfiguredError, _resolve_price_id

logger = logging.getLogger(__name__)

DIRECT_FLAG = 'gift_direct'


def is_current_student(email: str, *, stripe_subscription_id: str = '') -> bool:
    """Ja' tem assinatura que nao nasceu deste checkout.

    A comparacao pelo id da Stripe deixa o retorno e o webhook chamarem isto
    ao mesmo tempo sem um cancelar a assinatura que o outro acabou de criar.
    """
    for account in account_email_lookup.public_workout_accounts_for_email(email):
        subscription = getattr(account, 'subscription', None)
        if subscription is None or subscription.status == PublicWorkoutSubscriptionStatus.PENDING_PAYMENT:
            continue
        if stripe_subscription_id and subscription.stripe_subscription_id == stripe_subscription_id:
            continue
        return True
    return False


def start_direct_gift_checkout(
    *, code: str, success_url: str, cancel_url: str, terms_url: str, privacy_url: str,
    acquisition_session_id=None,
) -> str:
    """URL da Stripe no Essencial, com o presente ja' aplicado."""
    import stripe

    secret_key = (getattr(settings, 'STRIPE_SECRET_KEY', '') or '').strip()
    if not secret_key:
        raise PublicWorkoutStripeNotConfiguredError('STRIPE_SECRET_KEY nao definida.')
    stripe.api_key = secret_key
    price_id = _resolve_price_id(PublicWorkoutTier.ESSENCIAL)
    promotion_id = christmas_gift.find_promotion_code_id(code)
    if not promotion_id:
        raise christmas_gift.ChristmasGiftUnavailable('presente usado ou vencido')
    metadata = {
        'product': 'coaching',
        'tier': PublicWorkoutTier.ESSENCIAL.value,
        DIRECT_FLAG: '1',
        'gift_code': code,
        **current_contract_versions(),
        'guarantee_model': PublicWorkoutGuaranteeModel.REFUND_GUARANTEE.value,
        'acquisition_session_id': str(acquisition_session_id or ''),
    }
    session = stripe.checkout.Session.create(
        mode='subscription', payment_method_types=['card'],
        line_items=[{'price': price_id, 'quantity': 1}],
        discounts=[{'promotion_code': promotion_id}],
        custom_text={'submit': {'message': (
            f'Ao assinar, você aceita os [Termos]({terms_url}) e a '
            f'[Política de Privacidade]({privacy_url}) da Curva.'
        )}},
        success_url=success_url, cancel_url=cancel_url,
        metadata=metadata, subscription_data={'metadata': metadata},
    )
    return session.url


def lead_for_gift_session(session: dict) -> PublicWorkoutCheckoutLead | None:
    """Lead de uma sessao direta concluida; None se quem assinou ja' e' aluno."""
    session_id = session.get('id') or ''
    existing = PublicWorkoutCheckoutLead.objects.filter(stripe_checkout_session_id=session_id).first()
    if existing is not None:
        return existing
    details = session.get('customer_details') or {}
    email = (details.get('email') or session.get('customer_email') or '').strip().lower()
    if not session_id or not email:
        raise ValueError(f'sessao de presente sem e-mail: {session_id!r}')
    stripe_subscription_id = session.get('subscription') or ''
    if is_current_student(email, stripe_subscription_id=stripe_subscription_id):
        _cancel_duplicate_subscription(stripe_subscription_id)
        return None
    metadata = session.get('metadata') or {}
    versions = {
        name: metadata.get(name) or value for name, value in current_contract_versions().items()
    }
    with transaction.atomic():
        lead, _ = email_lookup.get_or_create_checkout_lead(
            email=email,
            defaults={'tier': PublicWorkoutTier.ESSENCIAL, **versions},
        )
        lead.tier = PublicWorkoutTier.ESSENCIAL
        lead.guarantee_model = PublicWorkoutGuaranteeModel.REFUND_GUARANTEE
        lead.stripe_checkout_session_id = session_id
        acquisition_id = _as_uuid(metadata.get('acquisition_session_id'))
        if acquisition_id and not lead.acquisition_session_id:
            lead.acquisition_session = PublicWorkoutAcquisitionSession.objects.filter(pk=acquisition_id).first()
        for name, value in versions.items():
            setattr(lead, name, value)
        lead.save()
    return lead


def _as_uuid(value) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def _cancel_duplicate_subscription(stripe_subscription_id: str) -> None:
    """Cancela antes da primeira cobranca (o mes do presente custa R$ 0)."""
    if not stripe_subscription_id:
        return
    import stripe

    stripe.api_key = (getattr(settings, 'STRIPE_SECRET_KEY', '') or '').strip()
    try:
        stripe.Subscription.cancel(stripe_subscription_id)
    except stripe.InvalidRequestError:
        # Ja' cancelada por uma chamada anterior (webhook reenviado, retorno).
        logger.info('curva_gift_duplicate_already_canceled subscription=%s', stripe_subscription_id)
    logger.warning('curva_gift_redeemed_by_current_student subscription=%s', stripe_subscription_id)


__all__ = ['DIRECT_FLAG', 'is_current_student', 'lead_for_gift_session', 'start_direct_gift_checkout']
