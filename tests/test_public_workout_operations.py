from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from public_workouts.billing import get_or_create_subscription, mark_subscription_canceled
from public_workouts.models import (
    PublicWorkoutAccount,
    PublicWorkoutNutritionProfile,
    PublicWorkoutProfessional,
    PublicWorkoutProfessionalRole,
    PublicWorkoutSubscription,
    PublicWorkoutSubscriptionStatus,
    PublicWorkoutTier,
    PublicWorkoutTrainingExperience,
    PublicWorkoutTrainingGoal,
    PublicWorkoutTrainingLocation,
    PublicWorkoutTrainingProfile,
    PublicWorkoutWorkItem,
    PublicWorkoutWorkItemStatus,
    PublicWorkoutWorkItemType,
)
from public_workouts.operations import (
    ensure_block_renewal_work_items,
    ensure_required_work_items,
    transition_work_item,
)
from public_workouts.schema import build_example_payload
from public_workouts.services import publish_program


@override_settings(PUBLIC_WORKOUT_OPERATIONS_ENABLED=True)
class PublicWorkoutOperationsTests(TestCase):
    def setUp(self):
        # Com --migrations existem os profissionais reais da migration 0010;
        # este caso testa ownership deterministico com fixtures proprias.
        PublicWorkoutProfessional.objects.update(is_active=False)
        self.trainer = PublicWorkoutProfessional.objects.create(
            name='Treinador', role=PublicWorkoutProfessionalRole.TREINO,
            registration_council='CREF', registration_number='1',
        )
        self.nutritionist = PublicWorkoutProfessional.objects.create(
            name='Nutricionista', role=PublicWorkoutProfessionalRole.NUTRICAO,
            registration_council='CRN', registration_number='2',
        )
        self.account = PublicWorkoutAccount.objects.create(email='operacao@example.com')
        self.subscription = get_or_create_subscription(
            account=self.account, tier=PublicWorkoutTier.PREMIUM, plan_slug='operacao',
        )
        self.subscription.status = PublicWorkoutSubscriptionStatus.ACTIVE
        self.subscription.save(update_fields=['status'])

    def _training_profile(self):
        return PublicWorkoutTrainingProfile.objects.create(
            account=self.account, goal=PublicWorkoutTrainingGoal.HYPERTROPHY,
            training_experience=PublicWorkoutTrainingExperience.MORE_THAN_2_YEARS,
            days_per_week=4, training_location=PublicWorkoutTrainingLocation.FULL_GYM,
            consent_ai_processing_at=timezone.now(),
        )

    def _nutrition_profile(self):
        return PublicWorkoutNutritionProfile.objects.create(
            account=self.account, objetivo='Saude', rotina_alimentar='Regular',
            consent_health_processing_at=timezone.now(), consent_version='nutrition-v1',
        )

    def test_creates_training_and_nutrition_work_only_after_each_intake(self):
        self.assertEqual(ensure_required_work_items(self.subscription.pk), [])

        self._training_profile()
        ensure_required_work_items(self.subscription.pk)
        self.assertTrue(PublicWorkoutWorkItem.objects.filter(
            item_type=PublicWorkoutWorkItemType.TRAINING_PROGRAM,
            assigned_to=self.trainer,
        ).exists())
        self.assertFalse(PublicWorkoutWorkItem.objects.filter(
            item_type=PublicWorkoutWorkItemType.NUTRITION_PLAN,
        ).exists())

        self._nutrition_profile()
        ensure_required_work_items(self.subscription.pk)
        nutrition = PublicWorkoutWorkItem.objects.get(item_type=PublicWorkoutWorkItemType.NUTRITION_PLAN)
        self.assertEqual(nutrition.assigned_to, self.nutritionist)
        self.assertEqual(nutrition.priority, 30)

    def test_reconciliation_is_idempotent(self):
        self._training_profile()
        ensure_required_work_items(self.subscription.pk)
        ensure_required_work_items(self.subscription.pk)

        self.assertEqual(PublicWorkoutWorkItem.objects.count(), 1)

    def test_transition_records_start_completion_and_actual_effort(self):
        self._training_profile()
        ensure_required_work_items(self.subscription.pk)
        item = PublicWorkoutWorkItem.objects.get()

        transition_work_item(item.pk, to_status=PublicWorkoutWorkItemStatus.IN_PROGRESS)
        transition_work_item(
            item.pk, to_status=PublicWorkoutWorkItemStatus.DONE, actual_effort_minutes=52,
        )

        item.refresh_from_db()
        self.assertIsNotNone(item.started_at)
        self.assertIsNotNone(item.completed_at)
        self.assertEqual(item.actual_effort_minutes, 52)

    def test_invalid_transition_is_rejected(self):
        self._training_profile()
        ensure_required_work_items(self.subscription.pk)
        item = PublicWorkoutWorkItem.objects.get()
        transition_work_item(item.pk, to_status=PublicWorkoutWorkItemStatus.DONE)

        with self.assertRaises(ValueError):
            transition_work_item(item.pk, to_status=PublicWorkoutWorkItemStatus.IN_PROGRESS)

    def test_canceling_subscription_cancels_open_work(self):
        self._training_profile()
        ensure_required_work_items(self.subscription.pk)

        mark_subscription_canceled(self.subscription, reason='cliente cancelou')

        self.assertEqual(
            PublicWorkoutWorkItem.objects.get().status,
            PublicWorkoutWorkItemStatus.CANCELED,
        )

    def test_premium_slo_is_shorter_than_default_three_days(self):
        self._training_profile()
        before = timezone.now()
        ensure_required_work_items(self.subscription.pk)
        item = PublicWorkoutWorkItem.objects.get()

        self.assertLessEqual(item.due_at, before + timedelta(hours=49))

    def test_flag_off_keeps_runtime_unchanged(self):
        self._training_profile()
        with self.settings(PUBLIC_WORKOUT_OPERATIONS_ENABLED=False):
            ensure_required_work_items(self.subscription.pk)

        self.assertFalse(PublicWorkoutWorkItem.objects.exists())


def _payload_ending_in(days: int, *, weeks: int = 4) -> dict:
    """Payload cuja 1a volta do bloco acaba (comeca a repetir) em `days` dias."""
    payload = build_example_payload()
    payload['weeks'] = weeks
    payload['started_on'] = (timezone.localdate() + timedelta(days=days - 7 * weeks)).isoformat()
    return payload


@override_settings(PUBLIC_WORKOUT_OPERATIONS_ENABLED=True)
class PublicWorkoutBlockRenewalTests(TestCase):
    """Fim de bloco abre "montar o próximo bloco" para TODOS os tiers."""

    def setUp(self):
        PublicWorkoutProfessional.objects.update(is_active=False)
        self.trainer = PublicWorkoutProfessional.objects.create(
            name='Treinador', role=PublicWorkoutProfessionalRole.TREINO,
            registration_council='CREF', registration_number='1',
        )

    def _student(self, slug, *, tier=PublicWorkoutTier.ESSENCIAL, ends_in=3,
                 status=PublicWorkoutSubscriptionStatus.ACTIVE):
        account = PublicWorkoutAccount.objects.create(email=f'{slug}@example.com')
        subscription = PublicWorkoutSubscription.objects.create(
            account=account, plan_slug=slug, tier=tier, status=status,
        )
        program = publish_program(slug=slug, payload=_payload_ending_in(ends_in))
        return subscription, program

    def _block_items(self):
        return PublicWorkoutWorkItem.objects.filter(cycle_key__startswith='block-')

    def test_opens_one_item_per_tier_in_the_last_week(self):
        students = [
            self._student(f'aluno-{tier}', tier=tier)
            for tier in (PublicWorkoutTier.ESSENCIAL, PublicWorkoutTier.COMPLETO, PublicWorkoutTier.PREMIUM)
        ]

        created = ensure_block_renewal_work_items()

        self.assertEqual(len(created), 3)
        for subscription, program in students:
            item = self._block_items().get(subscription=subscription)
            self.assertEqual(item.item_type, PublicWorkoutWorkItemType.TRAINING_REVIEW)
            self.assertEqual(item.cycle_key, f'block-{program.pk}')
            self.assertEqual(item.assigned_to, self.trainer)
            self.assertEqual(timezone.localtime(item.due_at).date(), timezone.localdate() + timedelta(days=3))

    def test_repeating_block_also_opens_item(self):
        self._student('repetindo', ends_in=-20)

        self.assertEqual(len(ensure_block_renewal_work_items()), 1)

    def test_block_far_from_end_opens_nothing(self):
        self._student('comecando', ends_in=20)

        self.assertEqual(ensure_block_renewal_work_items(), [])

    def test_inactive_subscription_opens_nothing(self):
        self._student('suspenso', status=PublicWorkoutSubscriptionStatus.PAST_DUE)

        self.assertEqual(ensure_block_renewal_work_items(), [])

    def test_reconciliation_is_idempotent(self):
        self._student('idempotente')

        ensure_block_renewal_work_items()
        ensure_block_renewal_work_items()

        self.assertEqual(self._block_items().count(), 1)

    def test_flag_off_opens_nothing(self):
        self._student('flag')

        with self.settings(PUBLIC_WORKOUT_OPERATIONS_ENABLED=False):
            self.assertEqual(ensure_block_renewal_work_items(), [])

    def test_publishing_new_version_closes_item_and_restarts_block(self):
        subscription, _ = self._student('renovado')
        ensure_block_renewal_work_items()

        new_payload = _payload_ending_in(28)  # bloco novo de 4 semanas comecando hoje
        publish_program(slug='renovado', payload=new_payload)

        item = self._block_items().get(subscription=subscription)
        self.assertEqual(item.status, PublicWorkoutWorkItemStatus.DONE)
        self.assertEqual(ensure_block_renewal_work_items(), [])
