"""Campanha de Natal 2026 da Curva: presente de 1 mes gratis no Essencial.

As respostas da Stripe sao montadas como StripeObject de verdade: mockar com
dict puro esconde que stripe>=15 nao tem `.get`.
"""

from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

import stripe
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from public_workouts import christmas_gift
from public_workouts.models import (
    PublicWorkoutAccount,
    PublicWorkoutCheckoutLead,
    PublicWorkoutSubscription,
    PublicWorkoutSubscriptionStatus,
    PublicWorkoutTier,
)
from public_workouts.stripe_checkout import start_checkout_lead_session
from shared_support.platform_cache import platform_cache
from student_identity.public_workout_session import (
    PUBLIC_WORKOUT_SESSION_COOKIE_NAME,
    build_public_workout_session_value,
)

CODE = 'NATAL-ABCDEFGH'


def _future():
    return timezone.now() + timedelta(days=30)


def _past():
    return timezone.now() - timedelta(days=1)


def _promotion(*, referrer_id=0):
    return SimpleNamespace(data=[SimpleNamespace(
        id='promo_natal', metadata={'campaign': christmas_gift.CAMPAIGN, 'referrer_account_id': str(referrer_id)},
    )])


@override_settings(
    STRIPE_SECRET_KEY='sk_test_x',
    PUBLIC_WORKOUT_STRIPE_PRICE_ID_ESSENCIAL='price_essencial',
    PUBLIC_WORKOUT_PUBLIC_BASE_URL='https://curva.example',
)
class ChristmasGiftTests(TestCase):
    def setUp(self):
        platform_cache.clear()
        for name in ('POPUP_ENDS_AT', 'REDEEM_ENDS_AT'):
            patcher = patch.object(christmas_gift, name, _future())
            patcher.start()
            self.addCleanup(patcher.stop)
        started = patch.object(christmas_gift, 'POPUP_STARTS_AT', _past())
        started.start()
        self.addCleanup(started.stop)

    def _student(self, email, *, status=PublicWorkoutSubscriptionStatus.ACTIVE):
        account = PublicWorkoutAccount.objects.create(email=email)
        PublicWorkoutSubscription.objects.create(account=account, status=status)
        return account

    def _login(self, account):
        self.client.cookies[PUBLIC_WORKOUT_SESSION_COOKIE_NAME] = build_public_workout_session_value(
            account_id=account.pk, identity_verified=True,
        )

    def _lead(self, email='amiga@gmail.com', tier=PublicWorkoutTier.ESSENCIAL):
        return PublicWorkoutCheckoutLead.objects.create(email=email, tier=tier)

    def _checkout(self, lead, **kwargs):
        return start_checkout_lead_session(
            lead=lead, success_url='https://curva.example/ok', cancel_url='https://curva.example/no', **kwargs,
        )

    def test_each_student_has_a_stable_and_different_code(self):
        first = christmas_gift.gift_code_for(1)
        self.assertEqual(first, christmas_gift.gift_code_for(1))
        self.assertNotEqual(first, christmas_gift.gift_code_for(2))
        self.assertEqual(christmas_gift.normalize_code(first.lower()), first)
        self.assertEqual(christmas_gift.normalize_code('NATAL'), '')

    @patch('stripe.checkout.Session.create', return_value=SimpleNamespace(id='cs_1', url='https://pay/1'))
    @patch('stripe.PromotionCode.list', return_value=_promotion())
    def test_gift_link_applies_the_discount(self, _list, create):
        self._checkout(self._lead(), gift_code=CODE)

        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs['discounts'], [{'promotion_code': 'promo_natal'}])
        self.assertNotIn('allow_promotion_codes', kwargs)
        self.assertEqual(kwargs['metadata']['gift_code'], CODE)

    @patch('stripe.checkout.Session.create')
    @patch('stripe.PromotionCode.list', return_value=SimpleNamespace(data=[]))
    def test_used_gift_never_becomes_a_full_price_charge(self, _list, create):
        with self.assertRaises(christmas_gift.ChristmasGiftUnavailable):
            self._checkout(self._lead(), gift_code=CODE)
        create.assert_not_called()

    @patch('stripe.checkout.Session.create')
    def test_student_cannot_use_the_own_gift(self, create):
        account = self._student('eu@gmail.com')
        with patch('stripe.PromotionCode.list', return_value=_promotion(referrer_id=account.pk)):
            with self.assertRaises(christmas_gift.ChristmasGiftUnavailable):
                self._checkout(self._lead(email='eu@gmail.com'), gift_code=CODE)
        create.assert_not_called()

    @patch('stripe.checkout.Session.create', return_value=SimpleNamespace(id='cs_2', url='https://pay/2'))
    @patch('stripe.checkout.Session.expire')
    @patch('stripe.PromotionCode.list', return_value=_promotion())
    def test_open_checkout_without_the_gift_is_replaced(self, _list, expire, _create):
        lead = self._lead()
        lead.stripe_checkout_session_id = 'cs_old'
        lead.save(update_fields=['stripe_checkout_session_id'])
        old = stripe.checkout.Session.construct_from(
            {'id': 'cs_old', 'status': 'open', 'url': 'https://pay/old', 'metadata': {'tier': 'essencial'}}, 'sk_test_x',
        )
        with patch('stripe.checkout.Session.retrieve', return_value=old):
            self.assertEqual(self._checkout(lead, gift_code=CODE), 'https://pay/2')
        expire.assert_called_once_with('cs_old')

    def test_zero_total_return_creates_the_account(self):
        lead = self._lead()
        lead.stripe_checkout_session_id = 'cs_free'
        lead.save(update_fields=['stripe_checkout_session_id'])
        session = stripe.checkout.Session.construct_from({
            'id': 'cs_free', 'status': 'complete', 'payment_status': 'no_payment_required',
            'customer': 'cus_free', 'subscription': 'sub_free',
            'metadata': {'product': 'coaching', 'public_workout_checkout_lead_id': str(lead.pk), 'tier': 'essencial'},
        }, 'sk_test_x')

        with patch('stripe.checkout.Session.retrieve', return_value=session):
            response = self.client.get(reverse('public-workout-checkout-return'), {'session_id': 'cs_free'})

        self.assertRedirects(response, '/treinos/login?checkout=retorno', fetch_redirect_response=False)
        self.assertTrue(PublicWorkoutAccount.objects.filter(email=lead.email).exists())

    def _completed(self, lead, *, amount_total):
        from public_workouts.stripe_handlers import _handle_checkout_session_completed

        _handle_checkout_session_completed(SimpleNamespace(event_id='evt_1', payload={'data': {'object': {
            'id': 'cs_1', 'invoice': 'in_1', 'amount_total': amount_total,
            'payment_status': 'paid' if amount_total else 'no_payment_required',
            'customer': 'cus_1', 'subscription': 'sub_1',
            'metadata': {'product': 'coaching', 'public_workout_checkout_lead_id': str(lead.pk), 'tier': 'essencial'},
        }}}))

    def test_free_checkout_gives_access_without_any_invoice_event(self):
        lead = self._lead()
        self._completed(lead, amount_total=0)

        subscription = PublicWorkoutSubscription.objects.get(account__email=lead.email)
        self.assertEqual(subscription.status, PublicWorkoutSubscriptionStatus.ACTIVE)
        self.assertEqual(subscription.payments.get().gross_amount, 0)

    def test_charged_checkout_still_waits_for_the_invoice(self):
        lead = self._lead()
        self._completed(lead, amount_total=9700)

        self.assertFalse(PublicWorkoutSubscription.objects.filter(account__email=lead.email).exists())

    def _gift_link(self):
        return reverse('public-workout-gift-link', args=[CODE])

    def test_shared_link_opens_the_gift_page_without_creating_a_checkout(self):
        self.assertIn(f'/treinos/presente/{CODE}/?', christmas_gift.gift_url(CODE, base_url='https://curva.example'))
        with patch('stripe.PromotionCode.list', return_value=_promotion()), \
                patch('stripe.checkout.Session.create') as create:
            response = self.client.get(self._gift_link())

        self.assertContains(response, 'og:image')
        self.assertContains(response, 'data-natal-go')
        create.assert_not_called()

    @patch('stripe.checkout.Session.create', return_value=SimpleNamespace(id='cs_d', url='https://pay/direct'))
    @patch('stripe.PromotionCode.list', return_value=_promotion())
    def test_gift_link_goes_straight_to_payment_with_the_discount(self, _list, create):
        response = self.client.post(self._gift_link())

        self.assertEqual(response['Location'], 'https://pay/direct')
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs['discounts'], [{'promotion_code': 'promo_natal'}])
        self.assertNotIn('customer_email', kwargs)
        self.assertEqual(kwargs['metadata']['gift_direct'], '1')
        self.assertIn('/treinos/termos', kwargs['custom_text']['submit']['message'])

    def test_used_gift_link_shows_the_plans_instead(self):
        with patch('stripe.PromotionCode.list', return_value=SimpleNamespace(data=[])), \
                patch('stripe.checkout.Session.create') as create:
            response = self.client.get(self._gift_link())
            self.client.post(self._gift_link())

        self.assertEqual(response['Location'], f'/treinos/?presente={CODE}#curva-precos')
        create.assert_not_called()

    def _direct_completed(self, email, *, subscription_id='sub_direct'):
        from public_workouts.stripe_handlers import _handle_checkout_session_completed

        _handle_checkout_session_completed(SimpleNamespace(event_id='evt_d', payload={'data': {'object': {
            'id': 'cs_direct', 'invoice': 'in_direct', 'amount_total': 0,
            'payment_status': 'no_payment_required', 'customer': 'cus_direct', 'subscription': subscription_id,
            'customer_details': {'email': email},
            'metadata': {'product': 'coaching', 'tier': 'essencial', 'gift_direct': '1'},
        }}}))

    @patch('stripe.Subscription.cancel')
    def test_new_person_from_the_direct_link_gets_access_once(self, cancel):
        self._direct_completed('Nova@gmail.com')
        self._direct_completed('nova@gmail.com')  # webhook reenviado

        subscription = PublicWorkoutSubscription.objects.get(account__email='nova@gmail.com')
        self.assertEqual(subscription.status, PublicWorkoutSubscriptionStatus.ACTIVE)
        self.assertEqual(subscription.stripe_subscription_id, 'sub_direct')
        self.assertEqual(subscription.payments.count(), 1)
        cancel.assert_not_called()

    @patch('stripe.Subscription.cancel')
    def test_current_student_is_never_charged_twice(self, cancel):
        account = self._student('antiga@gmail.com')
        PublicWorkoutSubscription.objects.filter(account=account).update(stripe_subscription_id='sub_old')

        self._direct_completed('antiga@gmail.com')

        cancel.assert_called_once_with('sub_direct')
        subscription = PublicWorkoutSubscription.objects.get(account=account)
        self.assertEqual(subscription.stripe_subscription_id, 'sub_old')
        self.assertFalse(PublicWorkoutCheckoutLead.objects.exists())

    def test_direct_return_page_creates_the_account(self):
        session = stripe.checkout.Session.construct_from({
            'id': 'cs_direct', 'status': 'complete', 'payment_status': 'no_payment_required',
            'customer': 'cus_d', 'subscription': 'sub_d', 'customer_details': {'email': 'volta@gmail.com'},
            'metadata': {'product': 'coaching', 'tier': 'essencial', 'gift_direct': '1'},
        }, 'sk_test_x')

        with patch('stripe.checkout.Session.retrieve', return_value=session):
            response = self.client.get(reverse('public-workout-checkout-return'), {'session_id': 'cs_direct'})

        self.assertRedirects(response, '/treinos/login?checkout=retorno', fetch_redirect_response=False)
        self.assertTrue(PublicWorkoutAccount.objects.filter(email='volta@gmail.com').exists())

    def test_popup_link_needs_a_logged_student(self):
        url = reverse('public-workout-christmas-gift')
        self.assertEqual(self.client.get(url).status_code, 401)

        self._login(self._student('aluno@gmail.com'))
        with patch('stripe.PromotionCode.list', return_value=SimpleNamespace(data=[])), \
                patch('stripe.PromotionCode.create') as create:
            data = self.client.get(url).json()

        self.assertTrue(data['active'])
        self.assertTrue(data['share_url'].startswith('https://wa.me/?text='))
        self.assertEqual(create.call_args.kwargs['max_redemptions'], 1)

    def test_popup_stops_after_the_deadline(self):
        self._login(self._student('aluno@gmail.com'))
        with patch.object(christmas_gift, 'POPUP_ENDS_AT', _past()):
            self.assertEqual(self.client.get(reverse('public-workout-christmas-gift')).json(), {'active': False})

    def test_landing_shows_the_gift(self):
        with patch('stripe.PromotionCode.list', return_value=_promotion()):
            response = self.client.get(reverse('public-workout-landing'), {'presente': CODE})
        self.assertContains(response, f'name="gift_code" value="{CODE}"')
        self.assertContains(response, 'Resgatar meu presente')
        self.assertNotContains(self.client.get(reverse('public-workout-landing')), 'natal-banner')

    @override_settings(
        STUDENT_EMAIL_PROVIDER='smtp', CURVA_ANALYTICS_EXCLUDED_EMAILS=['teste@gmail.com'],
    )
    def test_email_goes_once_to_real_students_only(self):
        self._student('aluna@gmail.com')
        self._student('teste@gmail.com')
        self._student('saiu@gmail.com')
        self._student('cancelou@gmail.com', status=PublicWorkoutSubscriptionStatus.CANCELED)
        self._student('pendente@gmail.com', status=PublicWorkoutSubscriptionStatus.PENDING_PAYMENT)
        command = 'public_workouts.management.commands.send_christmas_gift_emails'

        with self.settings(), patch(f'{command}.mailbox_optouts', return_value={'saiu@gmail.com'}), \
                patch(f'{command}.time.sleep'), \
                patch('stripe.PromotionCode.list', return_value=SimpleNamespace(data=[object()])):
            import tempfile
            from pathlib import Path

            with tempfile.TemporaryDirectory() as folder:
                ledger = str(Path(folder) / 'ledger.sqlite3')
                call_command('send_christmas_gift_emails', ledger=ledger, stdout=StringIO())
                self.assertEqual(mail.outbox, [])
                call_command('send_christmas_gift_emails', ledger=ledger, send=True, stdout=StringIO())
                call_command('send_christmas_gift_emails', ledger=ledger, send=True, stdout=StringIO())

        self.assertEqual([message.to for message in mail.outbox], [['aluna@gmail.com']])
        self.assertIn('wa.me', mail.outbox[0].alternatives[0][0])
