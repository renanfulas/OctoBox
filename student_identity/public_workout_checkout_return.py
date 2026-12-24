"""Volta do checkout da Curva: confere o pagamento na Stripe antes de criar a conta."""

from __future__ import annotations

import logging

from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import View

from public_workouts import billing, christmas_gift_checkout
from public_workouts.models import PublicWorkoutCheckoutLead, PublicWorkoutSubscription
from public_workouts.stripe_checkout import SETTLED_PAYMENT_STATUSES, as_dict

from .public_workout_session import get_public_workout_account_id_from_request

logger = logging.getLogger(__name__)


class PublicWorkoutCheckoutReturnView(View):
    """Verify Stripe's return server-side before creating/logging in a student."""

    def get(self, request, *args, **kwargs):
        session_id = (request.GET.get('session_id') or '').strip()
        secret_key = (getattr(settings, 'STRIPE_SECRET_KEY', '') or '').strip()
        if not session_id or not secret_key:
            return redirect(f"{reverse('public-workout-landing')}#curva-precos")
        import stripe
        stripe.api_key = secret_key
        try:
            session = as_dict(stripe.checkout.Session.retrieve(session_id))
        except Exception:
            logger.exception('curva_checkout_return_session_retrieve_failed')
            return redirect(f"{reverse('public-workout-landing')}#curva-precos")
        metadata = session.get('metadata', {}) or {}
        if (metadata.get('product') != 'coaching' or session.get('status') != 'complete'
                or session.get('payment_status') not in SETTLED_PAYMENT_STATUSES):
            return redirect(f"{reverse('public-workout-landing')}#curva-precos")
        lead_id = metadata.get('public_workout_checkout_lead_id')
        if metadata.get(christmas_gift_checkout.DIRECT_FLAG) == '1':
            try:
                gift_lead = christmas_gift_checkout.lead_for_gift_session(session)
            except Exception:
                # O webhook tenta de novo; aqui a pessoa so' segue para o login.
                logger.exception('curva_gift_return_failed')
                return redirect(f"{reverse('public-workout-login')}?checkout=retorno")
            if gift_lead is None:
                return redirect(f"{reverse('public-workout-landing')}?presente=ja-aluno#curva-precos")
            lead_id = gift_lead.pk
        if lead_id:
            lead = PublicWorkoutCheckoutLead.objects.filter(
                pk=lead_id, stripe_checkout_session_id=session_id,
                tier=metadata.get('tier'),
            ).first()
            if lead is None:
                return redirect(f"{reverse('public-workout-landing')}#curva-precos")
            subscription = billing.provision_paid_checkout_lead(
                lead.pk, customer_id=session.get('customer') or '',
                stripe_subscription_id=session.get('subscription') or '',
            )
            account = subscription.account
        else:
            local_id = metadata.get('public_workout_subscription_id')
            subscription = PublicWorkoutSubscription.objects.filter(pk=local_id).first()
            if subscription is None:
                return redirect(f"{reverse('public-workout-landing')}#curva-precos")
            account = subscription.account
        # Checkout proves payment, but the address typed into checkout is not
        # proof of mailbox ownership. Require the normal email magic link
        # before issuing an authenticated session.
        account_id = get_public_workout_account_id_from_request(request)
        if account_id == account.pk:
            return redirect(f"{reverse('public-workout-account')}?checkout=retorno")
        return redirect(f"{reverse('public-workout-login')}?checkout=retorno")
