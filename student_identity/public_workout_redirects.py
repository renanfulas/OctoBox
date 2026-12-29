"""Destinos permitidos e seleção da página após login nos treinos públicos."""

from __future__ import annotations

import re

from django.urls import reverse

from public_workouts.models import (
    PublicWorkoutProgram,
    PublicWorkoutSubscription,
    PublicWorkoutSubscriptionStatus,
)

_PUBLIC_WORKOUT_NEXT_RE = re.compile(r'^/renan/[-a-z0-9]+/?$')
# Literal exato (nao regex — sem parametro nenhum aqui), somado ao padrao de
# /renan/<slug> acima: permite que o login redirecione pra anamnese depois
# do primeiro checkout, sem abrir mao da disciplina de whitelist exata que
# o resto do arquivo ja documenta (nunca url_has_allowed_host_and_scheme,
# que aceitaria qualquer path do mesmo host).
_PUBLIC_WORKOUT_NEXT_LITERALS = ('/treinos/anamnese', '/treinos/anamnese-nutricional', '/treinos/minha-conta')


def _safe_public_workout_next(raw: str | None) -> str:
    """Aceita somente o caminho exato de um treino ou uma das páginas permitidas."""
    candidate = (raw or '').strip()
    if candidate in _PUBLIC_WORKOUT_NEXT_LITERALS:
        return candidate
    return candidate if _PUBLIC_WORKOUT_NEXT_RE.match(candidate) else ''


def _resolve_default_next_for_account(account_id: int) -> str:
    """Usa o treino da assinatura autenticada ou a página da conta se ele estiver indisponível."""
    subscription = PublicWorkoutSubscription.objects.filter(account_id=account_id).first()
    if (
        subscription is not None
        and subscription.status == PublicWorkoutSubscriptionStatus.ACTIVE
        and subscription.plan_slug
        and (
            not subscription.requires_login
            or PublicWorkoutProgram.objects.filter(slug=subscription.plan_slug, is_active=True).exists()
        )
    ):
        return f'/renan/{subscription.plan_slug}'
    return reverse('public-workout-account')
