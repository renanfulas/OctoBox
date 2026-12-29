"""Telas do presente de Natal da Curva: link compartilhado, pop-up e faixa da pagina de planos."""

from __future__ import annotations

import logging

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.views.generic import View

from public_workouts import christmas_gift, christmas_gift_checkout
from public_workouts.acquisition import (
    attach_acquisition_cookie,
    ensure_acquisition_session,
    get_acquisition_session,
    record_funnel_event,
)
from public_workouts.capacity import get_tier_capacity
from public_workouts.models import (
    PublicWorkoutSubscription,
    PublicWorkoutSubscriptionStatus,
    PublicWorkoutTier,
)

from .public_workout_session import get_public_workout_account_id_from_request

logger = logging.getLogger(__name__)


def gift_landing_context(request) -> dict:
    """O que a pagina de planos precisa quando a pessoa chega com um presente."""
    raw = request.GET.get('presente')
    context = {'gift_current_student': raw == 'ja-aluno'}
    gift_code = christmas_gift.normalize_code(raw)
    if not gift_code:
        return context
    try:
        available = bool(christmas_gift.find_promotion_code_id(gift_code))
    except christmas_gift.ChristmasGiftUnavailable:
        available = True  # a Stripe volta a conferir no checkout
    context['gift_code'] = gift_code if available else ''
    context['gift_gone'] = not available
    context['gift_image_url'] = request.build_absolute_uri(static('images/curva/natal-presente.png'))
    return context


class PublicWorkoutGiftLinkView(View):
    """/treinos/presente/<codigo>/ — o link que o aluno manda no WhatsApp.

    O GET so' monta a pagina (a previa do WhatsApp usa as tags dela e nao abre
    checkout). O JS envia o POST na hora, que leva direto a' Stripe.
    """

    def get(self, request, code, *args, **kwargs):
        code = christmas_gift.normalize_code(code)
        fallback = self._landing(code)
        if not code or not christmas_gift.redemption_open():
            return redirect(fallback)
        account_id = get_public_workout_account_id_from_request(request)
        if account_id is not None and _is_paying_student(account_id):
            return redirect(self._landing('ja-aluno'))
        try:
            if not christmas_gift.find_promotion_code_id(code):
                return redirect(fallback)
        except christmas_gift.ChristmasGiftUnavailable:
            return redirect(fallback)
        if not get_tier_capacity(PublicWorkoutTier.ESSENCIAL)['checkout_allowed']:
            return redirect(fallback)  # agenda cheia: a pagina de planos tem a lista de prioridade.
        acquisition_session, _created = ensure_acquisition_session(request)
        response = render(request, 'public_workouts/gift_link.html', {
            'gift_code': code,
            'gift_image_url': request.build_absolute_uri(static('images/curva/natal-presente.png')),
        })
        if acquisition_session is not None:
            record_funnel_event('landing_viewed', acquisition_session=acquisition_session)
        attach_acquisition_cookie(response, acquisition_session)
        return response

    def post(self, request, code, *args, **kwargs):
        code = christmas_gift.normalize_code(code)
        if not code or not get_tier_capacity(PublicWorkoutTier.ESSENCIAL)['checkout_allowed']:
            return redirect(self._landing(code))
        acquisition_session = get_acquisition_session(request)
        return_url = request.build_absolute_uri(reverse('public-workout-checkout-return'))
        try:
            checkout_url = christmas_gift_checkout.start_direct_gift_checkout(
                code=code,
                success_url=f'{return_url}?session_id={{CHECKOUT_SESSION_ID}}',
                cancel_url=request.build_absolute_uri(self._landing(code)),
                terms_url=request.build_absolute_uri(reverse('public-workout-terms')),
                privacy_url=request.build_absolute_uri(reverse('public-workout-privacy')),
                acquisition_session_id=(acquisition_session.pk if acquisition_session else None),
            )
        except Exception:
            # A pagina de planos confere o presente e oferece o caminho com e-mail.
            logger.exception('curva_gift_direct_checkout_failed')
            record_funnel_event(
                'checkout_failed', acquisition_session=acquisition_session,
                tier=PublicWorkoutTier.ESSENCIAL,
            )
            return redirect(self._landing(code))
        return redirect(checkout_url)

    @staticmethod
    def _landing(code: str) -> str:
        query = f'?presente={code}' if code else ''
        return f"{reverse('public-workout-landing')}{query}#curva-precos"


def _is_paying_student(account_id: int) -> bool:
    subscription = PublicWorkoutSubscription.objects.filter(account_id=account_id).first()
    return subscription is not None and subscription.status != PublicWorkoutSubscriptionStatus.PENDING_PAYMENT


class PublicWorkoutChristmasGiftView(View):
    """GET /treinos/natal.json — link de presente do aluno logado (pop-up)."""

    def get(self, request, *args, **kwargs):
        account_id = get_public_workout_account_id_from_request(request)
        if account_id is None:
            return JsonResponse({'active': False}, status=401)
        payload = {'active': False}
        if christmas_gift.popup_open() and is_christmas_gift_student(account_id):
            try:
                code = christmas_gift.ensure_gift_code(account_id)
            except christmas_gift.ChristmasGiftUnavailable as exc:
                logger.warning('curva_christmas_gift_unavailable reason=%s', exc)
            else:
                base_url = settings.PUBLIC_WORKOUT_PUBLIC_BASE_URL or request.build_absolute_uri('/')
                payload = {
                    'active': True,
                    'share_url': christmas_gift.whatsapp_url(code, base_url=base_url),
                }
        response = JsonResponse(payload)
        response['Cache-Control'] = 'private, no-store'
        return response


def is_christmas_gift_student(account_id: int) -> bool:
    from public_workouts.coach_analytics import NON_STUDENT_STATUSES

    return PublicWorkoutSubscription.objects.filter(account_id=account_id).exclude(
        status__in=NON_STUDENT_STATUSES,
    ).exists()
