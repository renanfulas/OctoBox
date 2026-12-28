"""Filtros de ativação e nutrição no admin dos treinos públicos."""

from __future__ import annotations

from django.contrib import admin
from django.db import models

from .models import PublicWorkoutMealPlan, PublicWorkoutProgram, PublicWorkoutSubscriptionStatus


class AwaitingActivationFilter(admin.SimpleListFilter):
    """Fila de ativação (Entrega 5, Fase 2, D.2/RT2): quem pagou de verdade
    (status=ACTIVE) mas ainda não tem plan_slug — Renan/esposa ainda não
    criaram o PublicWorkoutProgram/atribuíram o slug. É uma query, não uma
    tabela própria — RT2 exige que isso apareça em algum lugar que se olhe
    todo dia, não que só exista no banco."""

    title = 'aguardando ativação'
    parameter_name = 'aguardando_ativacao'

    def lookups(self, request, model_admin):
        return (('sim', 'Sim — pagou, sem programa ativo'),)

    def queryset(self, request, queryset):
        if self.value() != 'sim':
            return queryset
        # Superset do filtro original (nunca estreita): antes so' pegava
        # plan_slug vazio. Com o rascunho de IA, Renan tipicamente ja'
        # preenche plan_slug ANTES de gerar o rascunho (ver
        # generate_ai_draft abaixo) — sem esta ampliacao, a assinatura
        # "sumiria" da fila no momento exato em que ainda precisa de
        # atencao (rascunho pendente de revisao, ou nenhum rascunho gerado
        # ainda), so' porque plan_slug deixou de ser nulo.
        slugs_com_programa_ativo = PublicWorkoutProgram.objects.filter(is_active=True).values('slug')
        return queryset.filter(status=PublicWorkoutSubscriptionStatus.ACTIVE).filter(
            models.Q(plan_slug__isnull=True) | ~models.Q(plan_slug__in=slugs_com_programa_ativo)
        )


class AwaitingNutritionFilter(admin.SimpleListFilter):
    title = 'aguardando plano nutricional'
    parameter_name = 'aguardando_nutricao'

    def lookups(self, request, model_admin):
        return (('sim', 'Sim — tier com nutrição, sem plano ativo'),)

    def queryset(self, request, queryset):
        if self.value() != 'sim':
            return queryset
        accounts_com_plano = PublicWorkoutMealPlan.objects.filter(is_active=True).values('account_id')
        return queryset.filter(
            status=PublicWorkoutSubscriptionStatus.ACTIVE,
            tier__in=['completo', 'premium'],
        ).exclude(account_id__in=accounts_com_plano)
