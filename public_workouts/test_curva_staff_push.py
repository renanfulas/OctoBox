"""Push do lado staff (Renan/Giovanna): inscrição e entrega via a mesma
outbox transacional do aluno, quando uma sessão de treino termina."""

from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.hashers import make_password
from django.test import TestCase, override_settings
from django.urls import reverse

from public_workouts.models import (
    PublicWorkoutAccount, PublicWorkoutOutboxMessage, PublicWorkoutStaffCredential,
    PublicWorkoutStaffPushSubscription, PublicWorkoutSubscription,
)
from public_workouts.outbox import TOPIC_STAFF_TRAINING_COMPLETED, _dispatch
from public_workouts.push import configured, notify_staff, send as send_push, subscribe_staff
from public_workouts.schema import build_example_payload
from public_workouts.services import publish_program
from public_workouts.training_sessions import finish_session, record_set, start_session


def _staff_credential(username, password):
    # A migration ja semeia as contas da equipe: criar de novo violaria o unique.
    credential, _ = PublicWorkoutStaffCredential.objects.update_or_create(
        username=username, defaults={'password_hash': make_password(password), 'is_active': True},
    )
    return credential


@override_settings(
    STUDENT_WEB_PUSH_VAPID_PUBLIC_KEY='test-public',
    STUDENT_WEB_PUSH_VAPID_PRIVATE_KEY='test-private',
    STUDENT_WEB_PUSH_VAPID_CLAIMS_SUBJECT='mailto:test@example.com',
    PUBLIC_WORKOUT_PUSH_ALLOWED_HOSTS='fcm.googleapis.com',
    PUBLIC_WORKOUT_PUBLIC_BASE_URL='https://curva.example.test',
)
class CurvaStaffPushIntegrationTest(TestCase):
    def setUp(self):
        from shared_support.platform_cache import platform_cache

        platform_cache.clear()
        self.account = PublicWorkoutAccount.objects.create(email='staff-push-aluno@example.test')
        PublicWorkoutSubscription.objects.create(account=self.account, plan_slug='bruno')
        self.credential = _staff_credential('renan', 'senha-de-teste-1')
        self.subscription = {
            'endpoint': 'https://fcm.googleapis.com/fcm/send/staff-device-1',
            'keys': {'p256dh': 'public-device-key', 'auth': 'auth-device-key'},
        }

    def _publish_and_finish(self, *, partial):
        payload = build_example_payload()
        payload['days'][0]['blocks'][0]['movements'][0]['guided_prescription'] = {
            'version': 1, 'stages': [
                {'stage_id': 'top', 'role': 'top_set', 'min_sets': 1, 'max_sets': 1,
                 'reps_min': 6, 'reps_max': 8, 'rest_seconds': 90,
                 'load_rule': {'kind': 'suggested_top'}},
            ],
        }
        publish_program(slug='bruno', payload=payload)
        session = start_session(account_id=self.account.pk, plan_slug='bruno', day_id='seg')
        record_set(
            account_id=self.account.pk, plan_slug='bruno', session_id=session.pk,
            movement_index=0, set_number=1, movement_slug='agachamento-livre',
            role='top_set', weight=Decimal('50.00'), reps=7, rir=None,
        )
        finish_session(account_id=self.account.pk, plan_slug='bruno', session_id=session.pk, partial=partial)
        return session

    def _staff_messages(self, session):
        return PublicWorkoutOutboxMessage.objects.filter(
            topic=TOPIC_STAFF_TRAINING_COMPLETED, aggregate_id=str(session.pk),
        )

    def test_subscribe_staff_validates_and_is_reusable(self):
        self.assertTrue(configured())
        first = subscribe_staff(credential_id=self.credential.pk, data=self.subscription)
        again = subscribe_staff(credential_id=self.credential.pk, data=self.subscription)
        self.assertEqual(first.pk, again.pk)
        self.assertEqual(
            PublicWorkoutStaffPushSubscription.objects.filter(credential=self.credential).count(), 1,
        )

    def test_other_credential_cannot_claim_live_device(self):
        subscribe_staff(credential_id=self.credential.pk, data=self.subscription)
        other = _staff_credential('giovanna', 'senha-de-teste-2')
        with self.assertRaises(ValueError):
            subscribe_staff(credential_id=other.pk, data=self.subscription)

    @patch('public_workouts.push.notify_staff', return_value=True)
    def test_completed_session_queues_and_dispatches_staff_notification(self, notify):
        subscribe_staff(credential_id=self.credential.pk, data=self.subscription)
        session = self._publish_and_finish(partial=False)

        messages = self._staff_messages(session)
        self.assertEqual(messages.count(), 1)
        self.assertTrue(_dispatch(messages.get()))
        self.assertEqual(
            notify.call_args.kwargs['url'],
            f'https://curva.example.test/public-workouts/alunos/{self.account.pk}/',
        )
        self.assertEqual(notify.call_args.kwargs['title'], 'Treino concluído')
        self.assertIn('Bruno', notify.call_args.kwargs['body'])

    @patch('public_workouts.push.notify_staff', return_value=True)
    def test_partial_session_also_queues_and_dispatches_staff_notification(self, notify):
        # Diferença chave em relação ao tópico do aluno (TOPIC_TRAINING_COMPLETED,
        # que só dispara em `completed`): o staff precisa saber mesmo quando o
        # aluno encerra o treino como parcial.
        subscribe_staff(credential_id=self.credential.pk, data=self.subscription)
        session = self._publish_and_finish(partial=True)

        messages = self._staff_messages(session)
        self.assertEqual(messages.count(), 1)
        self.assertTrue(_dispatch(messages.get()))
        self.assertEqual(notify.call_args.kwargs['title'], 'Treino parcial')
        self.assertIn('Bruno', notify.call_args.kwargs['body'])

    def test_without_active_staff_subscription_nothing_is_queued(self):
        # Guard em finish_session: sem PublicWorkoutStaffPushSubscription ativa,
        # nem enfileira — evita mensagem fadada a morrer apos MAX_ATTEMPTS, por
        # nada (ambiente dev/CI sem push de staff configurado).
        session = self._publish_and_finish(partial=False)
        self.assertFalse(self._staff_messages(session).exists())

    @patch('student_identity.push_notifications._build_vapid_private_key', return_value='test-pem')
    @patch('pywebpush.webpush')
    def test_gateway_gone_response_marks_staff_subscription_revoked(self, gateway, _private_key):
        from pywebpush import WebPushException

        class _FakeResponse:
            status_code = 410

        gateway.side_effect = WebPushException('gone', response=_FakeResponse())
        device = subscribe_staff(credential_id=self.credential.pk, data=self.subscription)

        self.assertFalse(send_push(
            subscription=device, title='Treino concluído',
            body='staff-push-aluno@example.test terminou o treino',
            url='https://curva.example.test/public-workouts/alunos/1/', tag='staff-workout-test',
        ))
        device.refresh_from_db()
        self.assertIsNotNone(device.revoked_at)
        self.assertEqual(device.last_error, 'webpush-failed:410')

    def _login(self):
        self.client.post(
            reverse('public-workout-staff-login'), {'username': 'renan', 'password': 'senha-de-teste-1'},
        )

    def test_revoked_credential_device_gets_nothing(self):
        subscribe_staff(credential_id=self.credential.pk, data=self.subscription)
        self.credential.is_active = False
        self.credential.save(update_fields=['is_active'])

        session = self._publish_and_finish(partial=False)

        self.assertFalse(self._staff_messages(session).exists())
        with patch('public_workouts.push.send') as send:
            self.assertTrue(notify_staff(title='t', body='b', url='', tag='x'))
        send.assert_not_called()

    def test_push_endpoint_requires_staff_login(self):
        url = reverse('public-workout-coach-push')
        for response in (self.client.get(url), self.client.post(url), self.client.delete(url)):
            self.assertEqual(response.status_code, 401)

    def test_push_endpoint_subscribes_and_revokes_this_device(self):
        self._login()
        url = reverse('public-workout-coach-push')
        self.assertEqual(self.client.get(url).json(), {'configured': True, 'public_key': 'test-public'})

        response = self.client.post(url, {'subscription': self.subscription}, content_type='application/json')
        self.assertEqual(response.status_code, 200)
        device = PublicWorkoutStaffPushSubscription.objects.get(credential=self.credential)
        self.assertIsNone(device.revoked_at)

        self.client.delete(url, {'endpoint': device.endpoint}, content_type='application/json')
        device.refresh_from_db()
        self.assertIsNotNone(device.revoked_at)

    def test_push_endpoint_rejects_foreign_gateway(self):
        self._login()
        data = {**self.subscription, 'endpoint': 'https://evil.example.com/x'}
        response = self.client.post(
            reverse('public-workout-coach-push'), {'subscription': data}, content_type='application/json',
        )
        self.assertEqual(response.status_code, 400)

    def test_coach_screens_are_installable(self):
        manifest = self.client.get(reverse('public-workout-coach-manifest')).json()
        self.assertEqual(manifest['display'], 'standalone')
        worker = self.client.get(reverse('public-workout-coach-sw'))
        self.assertEqual(worker['Service-Worker-Allowed'], '/')

        self._login()
        for url in (
            reverse('public-workout-coach-roster'),
            reverse('public-workout-coach-analytics'),
            reverse('public-workout-coach-student-detail', kwargs={'account_id': self.account.pk}),
        ):
            self.assertContains(self.client.get(url), reverse('public-workout-coach-manifest'))
        self.assertContains(self.client.get(reverse('public-workout-coach-roster')), 'data-coach-push')

