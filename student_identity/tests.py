import base64
import hashlib
import hmac
import json
from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.cache import cache
from django.core import mail
from django.test import override_settings
from django.test import Client, TestCase
from django.urls import reverse
from django.utils.http import urlencode
from django.utils import timezone

from auditing.models import AuditEvent
from operations.models import Attendance, AttendanceStatus, ClassSession
from shared_support.box_runtime import get_box_runtime_slug
from student_identity.application.commands import CreateStudentInvitationCommand, TransferStudentToBoxCommand
from student_identity.application.results import IdentitySaveConflictError
from student_identity.application.use_cases import CreateStudentInvitation, TransferStudentToBox
from student_identity.infrastructure.repositories import DjangoStudentIdentityRepository
from student_identity.infrastructure.session import read_student_session_value
from student_identity.models import (
    StudentAppInvitation,
    StudentBoxInviteLink,
    StudentBoxMembership,
    StudentBoxMembershipStatus,
    StudentIdentity,
    StudentIdentityProvider,
    StudentIdentityStatus,
    StudentInvitationDelivery,
    StudentInvitationDeliveryEvent,
    StudentInvitationDeliveryStatus,
    StudentInvitationType,
    StudentOnboardingJourney,
)
from students.models import Student


def build_resend_svix_signature(*, secret: str, webhook_id: str, timestamp: str, payload: bytes) -> str:
    expected_signature = base64.b64encode(
        hmac.new(secret[len('whsec_'):].encode('utf-8'), b'.'.join([
            webhook_id.encode('utf-8'),
            timestamp.encode('utf-8'),
            payload,
        ]), hashlib.sha256).digest()
    ).decode('utf-8')
    return f'v1,{expected_signature}'


class StudentIdentityFlowTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client = Client()
        self.student = Student.objects.create(
            full_name='Aluno Box',
            phone='5511999999999',
            email='aluno@example.com',
        )

    def _create_role_user(self, *, username: str, email: str, role_name: str):
        user = get_user_model().objects.create_user(
            username=username,
            email=email,
            password='Senha@123456',
        )
        group, _ = Group.objects.get_or_create(name=role_name)
        user.groups.add(group)
        return user

    def _build_google_provider_mock(self, *, email: str, provider_subject: str):
        provider = Mock()
        provider.exchange_code.return_value = Mock(
            provider='google',
            email=email,
            provider_subject=provider_subject,
            photo_url='https://example.com/google-photo.jpg',
        )
        return provider

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_student_can_authenticate_with_google_callback_in_same_box(self, build_provider_mock):
        build_provider_mock.return_value = self._build_google_provider_mock(
            email='aluno@example.com',
            provider_subject='google-subject-1',
        )

        from student_identity.oauth_state import build_oauth_state

        response = self.client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-code',
                'state': build_oauth_state(provider='google'),
            },
        )

        self.assertRedirects(response, reverse('student-app-home'))
        identity = StudentIdentity.objects.get(student_id=self.student.id)
        self.assertEqual(identity.box_root_slug, get_box_runtime_slug())
        self.assertEqual(identity.primary_box_root_slug, get_box_runtime_slug())
        self.assertEqual(identity.status, StudentIdentityStatus.ACTIVE)
        self.assertEqual(identity.provider_subject, 'google-subject-1')
        self.assertEqual(identity.photo_url, 'https://example.com/google-photo.jpg')
        membership = StudentBoxMembership.objects.get(identity=identity, box_root_slug=get_box_runtime_slug())
        self.assertEqual(membership.status, StudentBoxMembershipStatus.ACTIVE)
        self.assertIn('octobox_student_session', response.cookies)
        session_payload = read_student_session_value(response.cookies['octobox_student_session'].value)
        self.assertTrue(session_payload['device_fingerprint'])

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_existing_google_identity_updates_photo_url_on_new_login(self, build_provider_mock):
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-existing-subject',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
            photo_url='',
        )
        StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        build_provider_mock.return_value = self._build_google_provider_mock(
            email='aluno@example.com',
            provider_subject='google-existing-subject',
        )

        from student_identity.oauth_state import build_oauth_state

        response = self.client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-code-existing-photo',
                'state': build_oauth_state(provider='google'),
            },
        )

        self.assertRedirects(response, reverse('student-app-home'))
        identity.refresh_from_db()
        self.assertEqual(identity.photo_url, 'https://example.com/google-photo.jpg')

    @override_settings(
        STUDENT_APPLE_OAUTH_CLIENT_ID='com.octobox.student',
        STUDENT_APPLE_OAUTH_TEAM_ID='TEAM123',
        STUDENT_APPLE_OAUTH_KEY_ID='KEY123',
        STUDENT_APPLE_OAUTH_PRIVATE_KEY='apple-private-key-placeholder',
    )
    @patch('student_identity.views.build_provider')
    def test_student_can_authenticate_with_apple_invitation_when_student_email_is_blank(self, build_provider_mock):
        student = Student.objects.create(
            full_name='Convite Box',
            phone='5511888888888',
            email='',
        )
        invitation = StudentAppInvitation.objects.create(
            student_id=student.id, student_name=student.full_name,
            invited_email='convite@example.com',
            expires_at=timezone.now() + timedelta(days=3),
        )
        provider = Mock()
        provider.exchange_code.return_value = Mock(
            provider='apple',
            email='convite@example.com',
            provider_subject='apple-subject-1',
        )
        build_provider_mock.return_value = provider

        from student_identity.oauth_state import build_oauth_state

        response = self.client.post(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'apple'}),
            {
                'code': 'apple-code',
                'state': build_oauth_state(provider='apple', invite_token=str(invitation.token)),
            },
        )

        self.assertRedirects(response, reverse('student-app-home'))
        identity = StudentIdentity.objects.get(student_id=student.id)
        self.assertEqual(identity.email, 'convite@example.com')
        self.assertEqual(identity.primary_box_root_slug, get_box_runtime_slug())
        student.refresh_from_db()
        self.assertEqual(student.email, 'convite@example.com')
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        membership = StudentBoxMembership.objects.get(identity=identity, box_root_slug=get_box_runtime_slug())
        self.assertEqual(membership.created_from_invite_id, invitation.id)
        self.assertEqual(membership.status, StudentBoxMembershipStatus.ACTIVE)

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_open_box_invite_redirects_student_to_membership_pending(self, build_provider_mock):
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            invite_type=StudentInvitationType.OPEN_BOX,
            expires_at=timezone.now() + timedelta(days=3),
        )
        provider = Mock()
        provider.exchange_code.return_value = Mock(
            provider='google',
            email='aluno@example.com',
            provider_subject='google-open-box-subject',
        )
        build_provider_mock.return_value = provider

        from student_identity.oauth_state import build_oauth_state

        response = self.client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-code',
                'state': build_oauth_state(provider='google', invite_token=str(invitation.token)),
            },
        )

        self.assertRedirects(response, reverse('student-app-membership-pending'))
        identity = StudentIdentity.objects.get(student_id=self.student.id)
        membership = StudentBoxMembership.objects.get(identity=identity, box_root_slug=get_box_runtime_slug())
        self.assertEqual(membership.status, StudentBoxMembershipStatus.PENDING_APPROVAL)
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_mass_box_invite_redirects_to_onboarding_wizard(self, build_provider_mock):
        link = StudentBoxInviteLink.objects.create(
            box_root_slug=get_box_runtime_slug(),
            expires_at=timezone.now() + timedelta(days=3),
            max_uses=200,
        )
        provider = Mock()
        provider.exchange_code.return_value = Mock(
            provider='google',
            email='novo.aluno@example.com',
            provider_subject='google-mass-box-subject',
            photo_url='',
        )
        build_provider_mock.return_value = provider

        from student_identity.oauth_state import build_oauth_state

        response = self.client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-code',
                'state': build_oauth_state(provider='google', invite_token=str(link.token)),
            },
        )

        self.assertRedirects(response, reverse('student-app-onboarding'))
        self.assertEqual(StudentIdentity.objects.count(), 0)
        pending = self.client.session.get('student_pending_onboarding', {})
        self.assertEqual(pending.get('journey'), StudentOnboardingJourney.MASS_BOX_INVITE)
        link.refresh_from_db()
        # Vaga so e consumida ao concluir o wizard; abandonar apos o OAuth nao gasta vaga.
        self.assertEqual(link.use_count, 0)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_onboarding.mass_box_invite.oauth_completed',
                metadata__box_invite_link_id=link.id,
            ).exists()
        )

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_imported_lead_invite_redirects_to_reduced_onboarding(self, build_provider_mock):
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='',
            onboarding_journey=StudentOnboardingJourney.IMPORTED_LEAD_INVITE,
            expires_at=timezone.now() + timedelta(days=3),
        )
        provider = Mock()
        provider.exchange_code.return_value = Mock(
            provider='google',
            email='aluno@example.com',
            provider_subject='google-imported-lead-subject',
            photo_url='',
        )
        build_provider_mock.return_value = provider

        from student_identity.oauth_state import build_oauth_state

        response = self.client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-code',
                'state': build_oauth_state(provider='google', invite_token=str(invitation.token)),
            },
        )

        self.assertRedirects(response, reverse('student-app-onboarding'))
        pending = self.client.session.get('student_pending_onboarding', {})
        self.assertEqual(pending.get('journey'), StudentOnboardingJourney.IMPORTED_LEAD_INVITE)
        identity = StudentIdentity.objects.get(student_id=self.student.id)
        self.assertEqual(identity.provider_subject, 'google-imported-lead-subject')
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_onboarding.imported_lead_invite.oauth_completed',
                metadata__invitation_id=invitation.id,
            ).exists()
        )

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_registered_student_invite_redirects_directly_to_app_with_funnel_events(self, build_provider_mock):
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            onboarding_journey=StudentOnboardingJourney.REGISTERED_STUDENT_INVITE,
            expires_at=timezone.now() + timedelta(days=3),
        )
        provider = Mock()
        provider.exchange_code.return_value = Mock(
            provider='google',
            email='aluno@example.com',
            provider_subject='google-registered-student-subject',
        )
        build_provider_mock.return_value = provider

        from student_identity.oauth_state import build_oauth_state

        response = self.client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-code',
                'state': build_oauth_state(provider='google', invite_token=str(invitation.token)),
            },
        )

        self.assertRedirects(response, reverse('student-app-home'))
        identity = StudentIdentity.objects.get(student_id=self.student.id)
        self.assertEqual(identity.provider_subject, 'google-registered-student-subject')
        invitation.refresh_from_db()
        self.assertIsNotNone(invitation.accepted_at)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_onboarding.registered_student_invite.oauth_completed',
                metadata__identity_id=identity.id,
                metadata__student_id=self.student.id,
            ).exists()
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_onboarding.registered_student_invite.app_entry_completed',
                metadata__identity_id=identity.id,
                metadata__student_id=self.student.id,
            ).exists()
        )

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_oauth_callback_with_invalid_invite_redirects_to_login_with_clear_message(self, build_provider_mock):
        provider = Mock()
        provider.exchange_code.return_value = Mock(
            provider='google',
            email='aluno@example.com',
            provider_subject='google-invalid-invite-subject',
        )
        build_provider_mock.return_value = provider

        from student_identity.oauth_state import build_oauth_state

        invalid_token = '33333333-3333-3333-3333-333333333333'
        response = self.client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-code',
                'state': build_oauth_state(provider='google', invite_token=invalid_token),
            },
            follow=True,
        )

        self.assertRedirects(response, reverse('student-identity-login'))
        self.assertNotContains(response, f"?invite={invalid_token}")
        self.assertNotIn('student_invite_pending', self.client.cookies)
        messages = list(response.context['messages'])
        self.assertTrue(
            any('O convite informado não foi encontrado ou expirou. Tente entrar sem convite.' in str(message) for message in messages)
        )

    def test_transfer_student_moves_box_root_without_creating_second_house(self):
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug='box-raiz-a',
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='provider-subject-a',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        actor = get_user_model().objects.create_user(
            username='owner.transfer',
            email='owner.transfer@example.com',
            password='Senha@123456',
        )

        result = TransferStudentToBox(DjangoStudentIdentityRepository()).execute(
            TransferStudentToBoxCommand(
                identity_id=identity.id,
                to_box_root_slug='box-raiz-b',
                actor_id=actor.id,
                reason='Mudanca operacional de unidade.',
            )
        )

        self.assertTrue(result.success)
        identity.refresh_from_db()
        self.assertEqual(identity.box_root_slug, 'box-raiz-b')
        self.assertEqual(identity.primary_box_root_slug, 'box-raiz-b')
        self.assertEqual(StudentIdentity.objects.filter(student_id=self.student.id).count(), 1)
        old_membership = StudentBoxMembership.objects.get(identity=identity, box_root_slug='box-raiz-a')
        new_membership = StudentBoxMembership.objects.get(identity=identity, box_root_slug='box-raiz-b')
        self.assertEqual(old_membership.status, StudentBoxMembershipStatus.INACTIVE)
        self.assertEqual(new_membership.status, StudentBoxMembershipStatus.ACTIVE)

    @override_settings(STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id')
    def test_oauth_start_redirects_to_provider(self):
        response = self.client.get(reverse('student-identity-oauth-start', kwargs={'provider': 'google'}))
        self.assertEqual(response.status_code, 302)
        self.assertIn('accounts.google.com', response['Location'])

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_OAUTH_PUBLIC_BASE_URL='https://student-oauth.example.com',
    )
    def test_oauth_start_uses_public_base_url_when_configured(self):
        response = self.client.get(reverse('student-identity-oauth-start', kwargs={'provider': 'google'}))

        self.assertEqual(response.status_code, 302)
        self.assertIn(
            'redirect_uri=https%3A%2F%2Fstudent-oauth.example.com%2Faluno%2Fauth%2Foauth%2Fgoogle%2Fcallback%2F',
            response['Location'],
        )

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='',
        STUDENT_APPLE_OAUTH_CLIENT_ID='',
    )
    def test_login_page_hides_social_buttons_when_provider_is_not_configured(self):
        response = self.client.get(reverse('student-identity-login'))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Continuar com Google')
        self.assertNotContains(response, 'Continuar com Apple')
        self.assertContains(response, 'O login social está em manutenção.')
        self.assertNotContains(response, 'Entrar com usuário')
        self.assertNotContains(response, reverse('login-staff'))

    def test_public_login_hub_preserves_invite_token_in_student_oauth_buttons(self):
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=3),
        )

        response = self.client.get(reverse('login'), {'invite': str(invitation.token)})

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f"{reverse('student-identity-oauth-start', kwargs={'provider': 'google'})}?{urlencode({'invite': str(invitation.token)})}",
        )
        self.assertNotContains(response, 'Continuar com Apple')
        self.assertNotContains(
            response,
            f"{reverse('student-identity-oauth-start', kwargs={'provider': 'apple'})}?{urlencode({'invite': str(invitation.token)})}",
        )
        self.assertContains(response, 'Convite reconhecido.')
        self.assertContains(response, reverse('login-staff'))

    def test_oauth_start_with_valid_invite_writes_audit_event_without_500(self):
        """Bug real em producao (2026-08-28): StudentOAuthStartView escrevia
        o AuditEvent de oauth_started sem resolver o tenant do convite
        primeiro. /aluno/auth/* roda em public schema (PUBLIC_SCHEMA_PATHS)
        e AuditEvent e TENANT_APP — sem resolve_tenant_for_student_invite_landing()
        antes, estourava 'relation "boxcore_auditevent" does not exist'
        (500) assim que um convite de verdade era usado. Nunca pego antes
        porque os testes existentes (ex.: test_public_login_hub_preserves_
        invite_token_in_student_oauth_buttons, acima) so verificam o link
        RENDERIZADO, nunca navegam de fato ate este endpoint."""
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=3),
        )

        response = self.client.get(
            reverse('student-identity-oauth-start', kwargs={'provider': 'google'}),
            {'invite': str(invitation.token)},
        )

        self.assertNotEqual(response.status_code, 500)
        self.assertTrue(
            AuditEvent.objects.filter(target_model='student_identity.StudentOAuthStart').exists(),
            'audit de oauth_started nao foi gravado — tenant do convite nao foi resolvido antes do write',
        )

    def test_invite_landing_points_student_to_student_login_with_invite_token(self):
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=3),
        )

        response = self.client.get(reverse('student-identity-invite', kwargs={'token': invitation.token}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('student-identity-login'))
        self.assertNotContains(response, f"?invite={invitation.token}")
        self.assertIn('student_invite_pending', response.cookies)

    def test_invite_landing_shows_expired_message(self):
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() - timedelta(minutes=5),
        )

        response = self.client.get(reverse('student-identity-invite', kwargs={'token': invitation.token}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Este convite expirou.')

    def test_invite_landing_invalid_token_creates_audit_event(self):
        token = '22222222-2222-2222-2222-222222222222'

        response = self.client.get(reverse('student-identity-invite', kwargs={'token': token}))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_invite_landing.invalid_token_accessed',
                target_label=hashlib.sha256(token.encode()).hexdigest()[:16],
            ).exists()
        )

    def test_box_invite_landing_shows_unavailable_message_when_paused(self):
        link = StudentBoxInviteLink.objects.create(
            box_root_slug=get_box_runtime_slug(),
            expires_at=timezone.now() + timedelta(days=3),
            paused_at=timezone.now(),
        )

        response = self.client.get(reverse('student-identity-box-invite', kwargs={'token': link.token}))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Este link não está mais disponível.')

    def test_student_login_shows_invite_context_label(self):
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=3),
        )

        response = self.client.get(reverse('student-identity-login'), {'invite': str(invitation.token)})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Você está entrando por convite do box')
        self.assertContains(response, get_box_runtime_slug().replace('-', ' ').title())

    @override_settings(STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id')
    def test_login_hides_google_button_when_client_id_missing(self):
        with self.settings(STUDENT_GOOGLE_OAUTH_CLIENT_ID=''):
            response = self.client.get(reverse('student-identity-login'))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'Continuar com Google')

    @override_settings(STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id')
    def test_login_shows_google_logo_marker_when_google_available(self):
        response = self.client.get(reverse('student-identity-login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'student-google-mark')
        self.assertContains(response, 'Continuar com Google')
        self.assertNotContains(response, 'Equipe do box')
        self.assertNotContains(response, 'Entrar com usuário')

    @override_settings(STUDENT_GOOGLE_OAUTH_CLIENT_ID='', STUDENT_APPLE_OAUTH_CLIENT_ID='')
    def test_login_shows_unavailable_block_when_no_provider_configured(self):
        response = self.client.get(reverse('student-identity-login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'O login social está em manutenção.')
        self.assertNotContains(response, 'Continuar com Google')
        self.assertNotContains(response, 'Continuar com Apple')

    @override_settings(STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id')
    def test_login_page_uses_accented_student_copy(self):
        response = self.client.get(reverse('student-identity-login'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Use a autenticação Google para entrar como aluno.')
        self.assertContains(response, 'O OctoBox usa sua identidade social para confirmar quem você é e liberar o box certo.')

    @override_settings(STUDENT_AUDIT_ASYNC=True)
    @patch('student_identity.funnel_events.transaction')
    def test_audit_events_enqueued_not_blocking_request(self, mock_transaction):
        from student_identity.funnel_events import record_student_onboarding_event
        callbacks = []
        mock_transaction.on_commit.side_effect = lambda fn: callbacks.append(fn)
        record_student_onboarding_event(
            journey='test_journey',
            event='test_event',
            description='teste',
        )
        self.assertEqual(len(callbacks), 1)
        self.assertEqual(AuditEvent.objects.filter(action='student_onboarding.test_journey.test_event').count(), 0)

    @override_settings(STUDENT_AUDIT_ASYNC=False)
    def test_landing_query_budget_stays_lean_with_audit(self):
        """GARANTE: a landing do convite resolve em poucas queries (orcamento <= 10),
        mesmo com auditoria sincrona — o proxy deterministico da latencia baixa.

        Por que query-count e nao wall-clock: a versao anterior media
        time.perf_counter() < 200ms e era flaky sob carga paralela (xdist -n 4)
        nos runners do CI (chegou a 573ms sem nenhuma regressao real). Contagem
        de queries e load-independent, seguindo o padrao de tests/test_performance.py
        (django_assert_num_queries(..., exact=False)).
        """
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=3),
        )
        url = reverse('student-identity-invite', kwargs={'token': invitation.token})
        # Aquece o caminho (1a request pode pagar custos de cache frio) para medir
        # o estado estavel, como em tests/test_performance.py.
        self.client.get(url)
        # Teto com margem: o caminho mede 6 queries hoje (warm). Usamos um teto <=13
        # (em vez de assertNumQueries exato) para tolerar +1/-N de drift de
        # schema/middleware sem virar flaky — equivalente ao exact=False do
        # django_assert_num_queries em tests/test_performance.py. Teto subiu de
        # 10 para 13 no bump Django 6.1/django-tenants>=3.14 (#188): 3 SET
        # search_path a mais nas trocas public<->tenant deste caminho, mesmo
        # com TENANT_LIMIT_SET_CALLS=True -- confirmado que sao as mesmas
        # queries reais de antes, nenhuma N+1 nova.
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertLessEqual(
            len(ctx.captured_queries), 13,
            f'Landing usou {len(ctx.captured_queries)} queries — acima do orcamento de 13',
        )

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_smoke_staff_creates_individual_invite_and_student_reaches_home_in_grade_mode(self, build_provider_mock):
        owner = get_user_model().objects.create_superuser(
            username='owner-smoke-grade',
            email='owner-smoke-grade@example.com',
            password='Senha@123456',
        )
        staff_client = Client()
        student_client = Client()
        staff_client.force_login(owner)
        build_provider_mock.return_value = self._build_google_provider_mock(
            email='aluno@example.com',
            provider_subject='google-smoke-grade-subject',
        )

        create_response = staff_client.post(
            reverse('student-invitation-operations'),
            {
                'student': str(self.student.id),
                'invited_email': 'aluno@example.com',
                'invite_type': StudentInvitationType.INDIVIDUAL,
                'onboarding_journey': StudentOnboardingJourney.REGISTERED_STUDENT_INVITE,
                'expires_in_days': '7',
            },
        )

        self.assertEqual(create_response.status_code, 302)
        invitation = StudentAppInvitation.objects.latest('id')

        landing_response = student_client.get(reverse('student-identity-invite', kwargs={'token': invitation.token}))
        self.assertEqual(landing_response.status_code, 200)
        self.assertContains(landing_response, reverse('student-identity-login'))
        self.assertNotContains(landing_response, f"?invite={invitation.token}")
        self.assertIn('student_invite_pending', landing_response.cookies)

        from student_identity.oauth_state import build_oauth_state

        callback_response = student_client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-smoke-grade',
                'state': build_oauth_state(provider='google', invite_token=str(invitation.token)),
            },
            follow=False,
        )

        self.assertRedirects(callback_response, reverse('student-app-home'))
        home_response = student_client.get(reverse('student-app-home'))
        self.assertEqual(home_response.status_code, 200)
        self.assertContains(home_response, 'Modo atual: Grade')
        self.assertContains(home_response, 'Grade')
        membership = StudentBoxMembership.objects.get(student_id=self.student.id, box_root_slug=get_box_runtime_slug())
        self.assertEqual(membership.status, StudentBoxMembershipStatus.ACTIVE)

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_smoke_student_oauth_reaches_home_in_wod_mode_when_attendance_window_is_active(self, build_provider_mock):
        student_client = Client()
        build_provider_mock.return_value = self._build_google_provider_mock(
            email='aluno@example.com',
            provider_subject='google-smoke-wod-subject',
        )
        session = ClassSession.objects.create(
            title='WOD Smoke',
            scheduled_at=timezone.now() + timedelta(minutes=10),
            status='open',
        )
        Attendance.objects.create(
            student=self.student,
            session=session,
            status=AttendanceStatus.BOOKED,
        )
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            invite_type=StudentInvitationType.INDIVIDUAL,
            onboarding_journey=StudentOnboardingJourney.REGISTERED_STUDENT_INVITE,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=7),
        )

        from student_identity.oauth_state import build_oauth_state

        callback_response = student_client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-smoke-wod',
                'state': build_oauth_state(provider='google', invite_token=str(invitation.token)),
            },
            follow=False,
        )

        self.assertRedirects(callback_response, reverse('student-app-home'))
        home_response = student_client.get(reverse('student-app-home'))
        self.assertEqual(home_response.status_code, 200)
        self.assertContains(home_response, 'Modo atual: WOD')
        self.assertContains(home_response, 'Treino de hoje ativo.')
        self.assertContains(home_response, 'Abrir WOD')

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
    )
    @patch('student_identity.views.build_provider')
    def test_smoke_open_box_invite_waits_for_approval_then_student_enters_home(self, build_provider_mock):
        owner = get_user_model().objects.create_superuser(
            username='owner-smoke-open-box',
            email='owner-smoke-open-box@example.com',
            password='Senha@123456',
        )
        manager = self._create_role_user(
            username='manager-smoke-approve',
            email='manager-smoke-approve@example.com',
            role_name='Manager',
        )
        staff_client = Client()
        manager_client = Client()
        student_client = Client()
        staff_client.force_login(owner)
        manager_client.force_login(manager)
        build_provider_mock.return_value = self._build_google_provider_mock(
            email='aluno@example.com',
            provider_subject='google-smoke-open-box-subject',
        )

        create_response = staff_client.post(
            reverse('student-invitation-operations'),
            {
                'student': str(self.student.id),
                'invited_email': 'aluno@example.com',
                'invite_type': StudentInvitationType.OPEN_BOX,
                'onboarding_journey': StudentOnboardingJourney.REGISTERED_STUDENT_INVITE,
                'expires_in_days': '7',
            },
        )

        self.assertEqual(create_response.status_code, 302)
        invitation = StudentAppInvitation.objects.latest('id')

        from student_identity.oauth_state import build_oauth_state

        callback_response = student_client.get(
            reverse('student-identity-oauth-callback', kwargs={'provider': 'google'}),
            {
                'code': 'oauth-smoke-open-box',
                'state': build_oauth_state(provider='google', invite_token=str(invitation.token)),
            },
            follow=False,
        )

        self.assertRedirects(callback_response, reverse('student-app-membership-pending'))
        pending_response = student_client.get(reverse('student-app-membership-pending'))
        self.assertEqual(pending_response.status_code, 200)
        self.assertContains(pending_response, 'aguardando')

        membership = StudentBoxMembership.objects.get(student_id=self.student.id, box_root_slug=get_box_runtime_slug())
        self.assertEqual(membership.status, StudentBoxMembershipStatus.PENDING_APPROVAL)

        approve_response = manager_client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'approve-membership',
                'membership_id': str(membership.id),
            },
        )

        self.assertEqual(approve_response.status_code, 302)
        membership.refresh_from_db()
        self.assertEqual(membership.status, StudentBoxMembershipStatus.ACTIVE)
        self.assertEqual(membership.approved_by_id, manager.id)

        home_response = student_client.get(reverse('student-app-home'))
        self.assertEqual(home_response.status_code, 200)
        self.assertContains(home_response, 'Modo atual: Grade')

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='',
    )
    def test_oauth_start_returns_with_message_when_google_is_not_configured(self):
        response = self.client.get(reverse('student-identity-oauth-start', kwargs={'provider': 'google'}), follow=True)

        self.assertRedirects(response, reverse('student-identity-login'))
        messages = list(response.context['messages'])
        self.assertTrue(any('Google ainda não foi configurado' in str(message) for message in messages))

    @override_settings(
        STUDENT_APPLE_OAUTH_CLIENT_ID='',
        STUDENT_APPLE_OAUTH_TEAM_ID='',
        STUDENT_APPLE_OAUTH_KEY_ID='',
        STUDENT_APPLE_OAUTH_PRIVATE_KEY='',
    )
    def test_oauth_start_returns_with_message_when_apple_is_not_configured(self):
        response = self.client.get(reverse('student-identity-oauth-start', kwargs={'provider': 'apple'}), follow=True)

        self.assertRedirects(response, reverse('student-identity-login'))
        messages = list(response.context['messages'])
        self.assertTrue(any('Apple ainda não foi configurada' in str(message) for message in messages))

    def test_create_student_invitation_revokes_previous_open_invite(self):
        actor = get_user_model().objects.create_user(
            username='owner.convite',
            email='owner.convite@example.com',
            password='Senha@123456',
        )
        previous_invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=5),
        )

        result = CreateStudentInvitation(DjangoStudentIdentityRepository()).execute(
            CreateStudentInvitationCommand(
                student_id=self.student.id,
                invited_email='aluno@example.com',
                box_root_slug=get_box_runtime_slug(),
                expires_in_days=7,
                actor_id=actor.id,
            )
        )

        self.assertTrue(result.success)
        self.assertIsNotNone(result.invitation)
        self.assertEqual(result.invitation.invited_email, self.student.email)
        previous_invitation.refresh_from_db()
        self.assertTrue(previous_invitation.is_expired)
        self.assertEqual(StudentAppInvitation.objects.filter(student_id=self.student.id).count(), 2)

    @override_settings(
        STUDENT_OPEN_BOX_INVITE_LIMIT_PER_WINDOW=1,
        STUDENT_OPEN_BOX_INVITE_WINDOW_HOURS=24,
    )
    def test_open_box_invite_rate_limit_blocks_second_open_invite_in_window(self):
        actor = get_user_model().objects.create_user(
            username='owner.open-box-limit',
            email='owner.open-box-limit@example.com',
            password='Senha@123456',
        )
        StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            invite_type=StudentInvitationType.OPEN_BOX,
            box_root_slug=get_box_runtime_slug(),
            expires_at=timezone.now() + timedelta(days=5),
            created_by=actor,
        )

        result = CreateStudentInvitation(DjangoStudentIdentityRepository()).execute(
            CreateStudentInvitationCommand(
                student_id=self.student.id,
                invited_email='aluno@example.com',
                box_root_slug=get_box_runtime_slug(),
                invite_type=StudentInvitationType.OPEN_BOX,
                expires_in_days=7,
                actor_id=actor.id,
            )
        )

        self.assertFalse(result.success)
        self.assertEqual(result.failure_reason, 'open-box-rate-limit-exceeded')

    @override_settings(
        STUDENT_INVITE_LANDING_RATE_LIMIT_MAX_REQUESTS=1,
        STUDENT_INVITE_LANDING_RATE_LIMIT_WINDOW_SECONDS=300,
    )
    def test_invite_landing_rate_limit_blocks_second_open_in_window(self):
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=3),
        )

        first_response = self.client.get(reverse('student-identity-invite', kwargs={'token': invitation.token}))
        second_response = self.client.get(reverse('student-identity-invite', kwargs={'token': invitation.token}))

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 429)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_invite_landing.rate_limited',
                target_label=hashlib.sha256(str(invitation.token).encode()).hexdigest()[:16],
            ).exists()
        )

    @override_settings(
        STUDENT_INVITE_LANDING_RATE_LIMIT_MAX_REQUESTS=1,
        STUDENT_INVITE_LANDING_RATE_LIMIT_WINDOW_SECONDS=300,
    )
    def test_box_invite_landing_rate_limit_blocks_second_open_in_window(self):
        link = StudentBoxInviteLink.objects.create(
            box_root_slug=get_box_runtime_slug(),
            expires_at=timezone.now() + timedelta(days=3),
        )

        first_response = self.client.get(reverse('student-identity-box-invite', kwargs={'token': link.token}))
        second_response = self.client.get(reverse('student-identity-box-invite', kwargs={'token': link.token}))

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 429)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_box_invite_landing.rate_limited',
                target_label=hashlib.sha256(str(link.token).encode()).hexdigest()[:16],
            ).exists()
        )

    def test_box_invite_landing_invalid_token_creates_audit_event(self):
        token = '11111111-1111-1111-1111-111111111111'

        response = self.client.get(reverse('student-identity-box-invite', kwargs={'token': token}))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_box_invite_landing.invalid_token_accessed',
                target_label=hashlib.sha256(token.encode()).hexdigest()[:16],
            ).exists()
        )

    @override_settings(
        STUDENT_GOOGLE_OAUTH_CLIENT_ID='google-client-id',
        STUDENT_GOOGLE_OAUTH_CLIENT_SECRET='google-client-secret',
        STUDENT_OAUTH_CALLBACK_RATE_LIMIT_MAX_REQUESTS=1,
        STUDENT_OAUTH_CALLBACK_RATE_LIMIT_WINDOW_SECONDS=300,
    )
    @patch('student_identity.views.build_provider')
    def test_oauth_callback_rate_limit_blocks_second_attempt_from_same_ip(self, build_provider_mock):
        provider = Mock()
        provider.exchange_code.return_value = Mock(
            provider='google',
            email='aluno@example.com',
            provider_subject='google-rate-limit-subject',
        )
        build_provider_mock.return_value = provider

        from student_identity.oauth_state import build_oauth_state

        callback_url = reverse('student-identity-oauth-callback', kwargs={'provider': 'google'})
        first_response = self.client.get(
            callback_url,
            {'code': 'oauth-code-1', 'state': build_oauth_state(provider='google')},
        )
        second_response = self.client.get(
            callback_url,
            {'code': 'oauth-code-2', 'state': build_oauth_state(provider='google')},
        )

        self.assertEqual(first_response.status_code, 302)
        self.assertEqual(second_response.status_code, 429)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_oauth_callback.rate_limited',
                target_label='google',
            ).exists()
        )

    @override_settings(
        STUDENT_INVITE_CREATION_ACTOR_ALERT_THRESHOLD=1,
        STUDENT_INVITE_CREATION_ACTOR_ALERT_WINDOW_SECONDS=900,
        STUDENT_INVITE_CREATION_BOX_ALERT_THRESHOLD=99,
        STUDENT_INVITE_CREATION_BOX_ALERT_WINDOW_SECONDS=900,
    )
    def test_invite_creation_anomaly_alert_fires_for_actor_burst(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-anomaly',
            email='owner-anomaly@example.com',
            password='Senha@123456',
        )
        self.client.force_login(owner)

        first_student = Student.objects.create(
            full_name='Primeiro Burst',
            phone='5511666666661',
            email='primeiro.burst@example.com',
        )
        second_student = Student.objects.create(
            full_name='Segundo Burst',
            phone='5511666666662',
            email='segundo.burst@example.com',
        )

        first_response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'student': str(first_student.id),
                'invited_email': 'primeiro.burst@example.com',
                'invite_type': StudentInvitationType.INDIVIDUAL,
                'expires_in_days': '7',
            },
        )
        second_response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'student': str(second_student.id),
                'invited_email': 'segundo.burst@example.com',
                'invite_type': StudentInvitationType.INDIVIDUAL,
                'expires_in_days': '7',
            },
        )

        self.assertEqual(first_response.status_code, 302)
        self.assertEqual(second_response.status_code, 302)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_security.anomaly_detected',
                target_label=str(owner.id),
            ).exists()
        )

    def test_operations_page_waits_for_mature_cohort_before_recommending_action(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-funnel',
            email='owner-funnel@example.com',
            password='Senha@123456',
        )
        self.client.force_login(owner)
        AuditEvent.objects.create(
            actor=owner,
            actor_role='Owner',
            action='student_onboarding.mass_box_invite.landing_viewed',
            target_model='student_identity.StudentBoxInviteLink',
            target_label='control',
            description='Landing em massa aberta.',
            metadata={
                'box_root_slug': get_box_runtime_slug(),
                'journey': StudentOnboardingJourney.MASS_BOX_INVITE,
                'box_invite_link_id': 999,
            },
        )
        AuditEvent.objects.create(
            actor=owner,
            actor_role='Owner',
            action='student_onboarding.mass_box_invite.landing_viewed',
            target_model='student_identity.StudentBoxInviteLink',
            target_label='control',
            description='Landing em massa aberta.',
            metadata={
                'box_root_slug': get_box_runtime_slug(),
                'journey': StudentOnboardingJourney.MASS_BOX_INVITE,
                'box_invite_link_id': 999,
            },
        )

        response = self.client.get(reverse('student-invitation-operations'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Resumo deste convite')
        self.assertContains(response, 'Aguardando coortes maduras')
        self.assertContains(response, 'sem leitura de conversão')
        self.assertNotContains(response, 'Próxima melhor ação: atacar visitas')

    def test_operations_page_prioritizes_stalled_invites_in_recommended_queue(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-queue',
            email='owner-queue@example.com',
            password='Senha@123456',
        )
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=5),
            created_by=owner,
        )
        StudentInvitationDelivery.objects.create(
            invitation=invitation,
            channel='email',
            provider='smtp',
            status=StudentInvitationDeliveryStatus.BOUNCED,
            recipient='aluno@example.com',
            requested_by=owner,
            sent_at=timezone.now() - timedelta(hours=6),
            failed_at=timezone.now() - timedelta(hours=5),
            error_message='email.bounced',
        )
        self.client.force_login(owner)

        response = self.client.get(reverse('student-invitation-operations'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Prioridade do dia')
        self.assertContains(response, 'Trabalhar a fila de mensagens do WhatsApp')
        self.assertContains(response, 'Aluno Box')
        self.assertContains(response, 'Enviar por WhatsApp')

    @override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
    def test_owner_can_send_student_invitation_email_from_operations_screen(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-mail',
            email='owner-mail@example.com',
            password='Senha@123456',
        )
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=5),
            created_by=owner,
        )
        self.client.force_login(owner)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'send-email',
                'invitation_id': str(invitation.id),
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Seu acesso ao app do aluno', mail.outbox[0].subject)
        self.assertIn(str(invitation.token), mail.outbox[0].body)
        delivery = StudentInvitationDelivery.objects.get(invitation=invitation)
        self.assertEqual(delivery.status, StudentInvitationDeliveryStatus.SENT)
        self.assertEqual(delivery.provider, 'smtp')
        self.assertTrue(
            AuditEvent.objects.filter(action='student_invitation.delivery.sent', target_id=str(invitation.id)).exists()
        )

    @override_settings(STUDENT_EMAIL_PROVIDER='resend', STUDENT_RESEND_API_KEY='resend-key', STUDENT_EMAIL_FROM='no-reply@example.com')
    @patch('student_identity.delivery_gateways.ResendStudentEmailGateway.send')
    def test_owner_can_send_student_invitation_email_with_resend_provider(self, resend_send_mock):
        owner = get_user_model().objects.create_superuser(
            username='owner-resend',
            email='owner-resend@example.com',
            password='Senha@123456',
        )
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=5),
            created_by=owner,
        )
        resend_send_mock.return_value = Mock(
            provider='resend',
            recipient='aluno@example.com',
            provider_message_id='email_123',
            metadata={'response': {'id': 'email_123'}},
        )
        self.client.force_login(owner)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'send-email',
                'invitation_id': str(invitation.id),
            },
        )

        self.assertEqual(response.status_code, 302)
        delivery = StudentInvitationDelivery.objects.get(invitation=invitation)
        self.assertEqual(delivery.provider, 'resend')
        self.assertEqual(delivery.provider_message_id, 'email_123')

    def test_owner_can_open_whatsapp_invitation_with_audit_trail(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-whatsapp',
            email='owner-whatsapp@example.com',
            password='Senha@123456',
        )
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=5),
            created_by=owner,
        )
        self.client.force_login(owner)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'open-whatsapp',
                'invitation_id': str(invitation.id),
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn('wa.me/', response['Location'])
        whatsapp_delivery = StudentInvitationDelivery.objects.filter(
            invitation=invitation,
            channel='whatsapp',
            provider='whatsapp_link',
        ).latest('created_at')
        self.assertEqual(whatsapp_delivery.status, StudentInvitationDeliveryStatus.SENT)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_invitation.whatsapp.handoff',
                target_id=str(invitation.id),
            ).exists()
        )

    def test_owner_can_approve_pending_membership_from_operations_screen(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-approve',
            email='owner-approve@example.com',
            password='Senha@123456',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-pending-approval',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            invite_type=StudentInvitationType.OPEN_BOX,
            box_root_slug=get_box_runtime_slug(),
            expires_at=timezone.now() + timedelta(days=5),
            created_by=owner,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.PENDING_APPROVAL,
            created_from_invite=invitation,
        )
        self.client.force_login(owner)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'approve-membership',
                'membership_id': str(membership.id),
            },
        )

        self.assertEqual(response.status_code, 302)
        membership.refresh_from_db()
        self.assertEqual(membership.status, StudentBoxMembershipStatus.ACTIVE)
        self.assertEqual(membership.approved_by_id, owner.id)
        self.assertIsNotNone(membership.approved_at)

    def test_coach_can_view_operations_page_in_read_only_mode(self):
        coach = self._create_role_user(
            username='coach-readonly',
            email='coach-readonly@example.com',
            role_name='Coach',
        )
        invitation = StudentAppInvitation.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            invited_email='aluno@example.com',
            expires_at=timezone.now() + timedelta(days=5),
        )
        StudentBoxMembership.objects.create(
            identity=StudentIdentity.objects.create(
                student_id=self.student.id,
                box_root_slug=get_box_runtime_slug(),
                primary_box_root_slug=get_box_runtime_slug(),
                provider=StudentIdentityProvider.GOOGLE,
                provider_subject='google-coach-readonly',
                email='aluno@example.com',
                status=StudentIdentityStatus.ACTIVE,
            ),
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.PENDING_APPROVAL,
            created_from_invite=invitation,
        )
        self.client.force_login(coach)

        response = self.client.get(reverse('student-invitation-operations'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Coach entra aqui em modo leitura')
        self.assertNotContains(response, 'Gerar convite individual')
        self.assertNotContains(response, 'Liberar acesso')
        self.assertNotContains(response, 'Link pronto para compartilhar')

    def test_coach_cannot_create_student_invitation_from_operations_screen(self):
        coach = self._create_role_user(
            username='coach-denied',
            email='coach-denied@example.com',
            role_name='Coach',
        )
        self.client.force_login(coach)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'student': str(self.student.id),
                'invited_email': 'aluno@example.com',
                'invite_type': StudentInvitationType.INDIVIDUAL,
                'onboarding_journey': StudentOnboardingJourney.REGISTERED_STUDENT_INVITE,
                'expires_in_days': '7',
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(StudentAppInvitation.objects.count(), 0)
        messages = list(response.context['messages'])
        self.assertTrue(any('modo leitura' in str(message) for message in messages))

    def test_reception_can_change_student_email_once_per_month(self):
        reception = self._create_role_user(
            username='recepcao-email-1',
            email='recepcao-email-1@example.com',
            role_name='Recepcao',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-email-first-change',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        self.client.force_login(reception)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'change-email',
                'membership_id': str(membership.id),
                'new_email': 'novo.aluno@example.com',
                'change_reason': 'Aluno atualizou o e-mail principal.',
            },
        )

        self.assertEqual(response.status_code, 302)
        identity.refresh_from_db()
        self.student.refresh_from_db()
        self.assertEqual(identity.email, 'novo.aluno@example.com')
        self.assertEqual(self.student.email, 'novo.aluno@example.com')
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_identity.email_changed',
                target_id=str(identity.id),
                actor_id=reception.id,
            ).exists()
        )

    def test_second_reception_email_change_in_month_requires_manager_or_owner(self):
        reception = self._create_role_user(
            username='recepcao-email-2',
            email='recepcao-email-2@example.com',
            role_name='Recepcao',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-email-second-change',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        AuditEvent.objects.create(
            actor=reception,
            actor_role='Recepcao',
            action='student_identity.email_changed',
            target_model='student_identity.StudentIdentity',
            target_id=str(identity.id),
            target_label=self.student.full_name,
            description='Primeira troca do mes.',
            metadata={'old_email': 'aluno@example.com', 'new_email': 'primeiro@example.com'},
        )
        self.client.force_login(reception)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'change-email',
                'membership_id': str(membership.id),
                'new_email': 'segunda.troca@example.com',
                'change_reason': 'Tentativa de segunda troca no mes.',
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        identity.refresh_from_db()
        self.assertEqual(identity.email, 'aluno@example.com')
        messages = list(response.context['messages'])
        self.assertTrue(any('segunda troca de e-mail' in str(message) for message in messages))

    def test_manager_can_override_second_email_change(self):
        manager = self._create_role_user(
            username='manager-email-1',
            email='manager-email-1@example.com',
            role_name='Manager',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-manager-email-change',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        self.client.force_login(manager)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'change-email',
                'membership_id': str(membership.id),
                'new_email': 'manager.override@example.com',
                'change_reason': 'Correcao autorizada pela gerencia.',
            },
        )

        self.assertEqual(response.status_code, 302)
        identity.refresh_from_db()
        self.assertEqual(identity.email, 'manager.override@example.com')

    def test_owner_can_suspend_membership_financially(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-suspend',
            email='owner-suspend@example.com',
            password='Senha@123456',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-suspend-financial',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        self.client.force_login(owner)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'suspend-membership',
                'membership_id': str(membership.id),
            },
        )

        self.assertEqual(response.status_code, 302)
        membership.refresh_from_db()
        self.assertEqual(membership.status, StudentBoxMembershipStatus.SUSPENDED_FINANCIAL)
        self.assertTrue(
            AuditEvent.objects.filter(
                action='student_membership.suspended_financial',
                target_id=str(membership.id),
            ).exists()
        )

    def test_reception_cannot_suspend_membership_financially(self):
        reception = self._create_role_user(
            username='recepcao-suspend',
            email='recepcao-suspend@example.com',
            role_name='Recepcao',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-reception-suspend-denied',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        self.client.force_login(reception)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'suspend-membership',
                'membership_id': str(membership.id),
            },
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        membership.refresh_from_db()
        self.assertEqual(membership.status, StudentBoxMembershipStatus.ACTIVE)
        messages = list(response.context['messages'])
        self.assertTrue(any('Suspensão financeira exige Manager, Owner ou DEV' in str(message) for message in messages))

    def test_reception_can_clear_flagged_membership(self):
        reception = self._create_role_user(
            username='recepcao-clear',
            email='recepcao-clear@example.com',
            role_name='Recepcao',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-reception-clear',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
            clearance_required=True,
        )
        self.client.force_login(reception)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'clear-membership',
                'membership_id': str(membership.id),
            },
        )

        self.assertEqual(response.status_code, 302)
        membership.refresh_from_db()
        self.assertIsNotNone(membership.cleared_at)
        self.assertEqual(membership.cleared_by_id, reception.id)
        self.assertTrue(
            AuditEvent.objects.filter(
                action=f'student_onboarding.{StudentOnboardingJourney.REGISTERED_STUDENT_INVITE}.clearance_granted',
                target_id=str(membership.id),
            ).exists()
        )

    def test_clear_membership_is_idempotent_on_second_click(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-clear-twice',
            email='owner-clear-twice@example.com',
            password='Senha@123456',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-owner-clear-twice',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
            clearance_required=True,
        )
        self.client.force_login(owner)
        post_data = {'action': 'clear-membership', 'membership_id': str(membership.id)}

        self.client.post(reverse('student-invitation-operations'), post_data)
        membership.refresh_from_db()
        first_cleared_at = membership.cleared_at
        self.assertIsNotNone(first_cleared_at)

        response = self.client.post(reverse('student-invitation-operations'), post_data, follow=True)

        membership.refresh_from_db()
        self.assertEqual(membership.cleared_at, first_cleared_at)
        messages = list(response.context['messages'])
        self.assertTrue(any('não está em espera' in str(message) for message in messages))

    def test_create_box_link_action_persists_link_via_real_repository(self):
        # Onda 0 (docs/plans/student-login-magic-link-bugs-corda.md): antes desta
        # onda, o unico teste de create-box-link mocava CreateStudentBoxInviteLink
        # inteiro (tests/test_student_identity_invite_actions.py). Este teste bate
        # de verdade no banco pra garantir que o handler continua persistindo.
        owner = get_user_model().objects.create_superuser(
            username='owner-create-box-link',
            email='owner-create-box-link@example.com',
            password='Senha@123456',
        )
        self.client.force_login(owner)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {'action': 'create-box-link'},
            follow=True,
        )

        link = StudentBoxInviteLink.objects.filter(box_root_slug=get_box_runtime_slug()).first()
        self.assertIsNotNone(link)
        self.assertIsNone(link.revoked_at)
        messages = list(response.context['messages'])
        self.assertTrue(any('link do grupo' in str(message).lower() for message in messages))

    def test_create_box_link_action_revokes_previous_active_link(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-create-box-link-twice',
            email='owner-create-box-link-twice@example.com',
            password='Senha@123456',
        )
        self.client.force_login(owner)

        self.client.post(reverse('student-invitation-operations'), {'action': 'create-box-link'})
        first_link = (
            StudentBoxInviteLink.objects
            .filter(box_root_slug=get_box_runtime_slug())
            .order_by('created_at')
            .first()
        )
        self.assertIsNotNone(first_link)

        self.client.post(reverse('student-invitation-operations'), {'action': 'create-box-link'})
        first_link.refresh_from_db()

        self.assertIsNotNone(first_link.revoked_at)
        active_links = StudentBoxInviteLink.objects.filter(
            box_root_slug=get_box_runtime_slug(), revoked_at__isnull=True,
        )
        self.assertEqual(active_links.count(), 1)

    def test_dispatcher_shows_friendly_error_instead_of_crashing(self):
        # Onda 0: qualquer excecao dentro de uma action do dispatcher deve virar
        # mensagem amigavel + redirect, nunca 500 cru.
        owner = get_user_model().objects.create_superuser(
            username='owner-dispatcher-error',
            email='owner-dispatcher-error@example.com',
            password='Senha@123456',
        )
        self.client.force_login(owner)

        with patch(
            'student_identity.staff_invite_actions.CreateStudentBoxInviteLink.execute',
            side_effect=RuntimeError('boom'),
        ):
            response = self.client.post(
                reverse('student-invitation-operations'),
                {'action': 'create-box-link'},
                follow=True,
            )

        self.assertEqual(response.status_code, 200)
        messages = list(response.context['messages'])
        self.assertTrue(any('Não conseguimos concluir essa ação' in str(message) for message in messages))

    def test_save_identity_raises_conflict_for_duplicate_email_same_box(self):
        # Onda 3 (docs/plans/student-login-magic-link-bugs-corda.md): antes desta
        # checagem, isso estourava IntegrityError cru (constraint condicional do banco,
        # invisivel pra validacao de formulario).
        box_root_slug = get_box_runtime_slug()
        existing_student = Student.objects.create(
            full_name='Aluno Original', phone='5511911111111', email='duplicado@example.com',
        )
        StudentIdentity.objects.create(
            student_id=existing_student.id,
            student_name=existing_student.full_name,
            box_root_slug=box_root_slug,
            primary_box_root_slug=box_root_slug,
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-existing-email-owner',
            email='duplicado@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        new_student = Student.objects.create(
            full_name='Aluno Novo', phone='5511922222222', email='novo@example.com',
        )
        repository = DjangoStudentIdentityRepository()

        with self.assertRaises(IdentitySaveConflictError) as ctx:
            repository.save_identity(
                student=new_student,
                box_root_slug=box_root_slug,
                provider=StudentIdentityProvider.GOOGLE,
                provider_subject='google-new-subject-duplicate-email',
                email='duplicado@example.com',
                invitation=None,
            )

        self.assertEqual(ctx.exception.reason, 'email-conflict')
        self.assertFalse(
            StudentIdentity.objects.filter(provider_subject='google-new-subject-duplicate-email').exists()
        )

    def test_change_email_action_rejects_email_already_used_in_box(self):
        box_root_slug = get_box_runtime_slug()
        owner = get_user_model().objects.create_superuser(
            username='owner-change-email-conflict',
            email='owner-change-email-conflict@example.com',
            password='Senha@123456',
        )
        other_student = Student.objects.create(
            full_name='Outro Aluno', phone='5511933333333', email='ja-usado@example.com',
        )
        StudentIdentity.objects.create(
            student_id=other_student.id,
            student_name=other_student.full_name,
            box_root_slug=box_root_slug,
            primary_box_root_slug=box_root_slug,
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-other-student',
            email='ja-usado@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id,
            student_name=self.student.full_name,
            box_root_slug=box_root_slug,
            primary_box_root_slug=box_root_slug,
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-change-email-conflict',
            email='atual@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=box_root_slug,
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        self.client.force_login(owner)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'change-email',
                'membership_id': str(membership.id),
                'new_email': 'ja-usado@example.com',
            },
            follow=True,
        )

        identity.refresh_from_db()
        self.assertEqual(identity.email, 'atual@example.com')
        messages = list(response.context['messages'])
        self.assertTrue(any('já está em uso' in str(message) for message in messages))

    def test_complete_mass_onboarding_enriches_email_conflict_with_provider(self):
        # Onda 5 (docs/plans/student-login-magic-link-bugs-corda.md): a "acao
        # inteligente" pra duplicata — mensagem diz qual provider usar, sem fundir
        # as contas automaticamente. Confirma tambem que o Student criado antes do
        # conflito e revertido (savepoint) e nao fica orfao no banco.
        from student_app.workflows.onboarding_workflows import OnboardingWorkflow

        box_root_slug = get_box_runtime_slug()
        existing_student = Student.objects.create(
            full_name='Aluno Existente', phone='5511944444444', email='conflito-mass@example.com',
        )
        StudentIdentity.objects.create(
            student_id=existing_student.id,
            student_name=existing_student.full_name,
            box_root_slug=box_root_slug,
            primary_box_root_slug=box_root_slug,
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-existing-mass-onboarding',
            email='conflito-mass@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )

        workflow = OnboardingWorkflow()
        result = workflow.complete_mass_onboarding(
            pending_onboarding={
                'box_root_slug': box_root_slug,
                'provider': StudentIdentityProvider.GOOGLE,
                'provider_subject': 'google-new-mass-onboarding',
                'email': 'conflito-mass@example.com',
            },
            cleaned_data={
                'full_name': 'Aluno Novo Mass',
                'phone': '5511955555555',
                'birth_date': None,
                'selected_plan': None,
            },
        )

        self.assertFalse(result.is_success)
        self.assertEqual(result.status, 'duplicate_email')
        self.assertIn('Google', result.error_message)
        self.assertFalse(Student.objects.filter(phone='5511955555555').exists())
        self.assertFalse(
            StudentIdentity.objects.filter(provider_subject='google-new-mass-onboarding').exists()
        )

    def test_complete_mass_onboarding_claims_existing_lead_by_phone(self):
        # Bug reportado: recepcao ja cadastra o aluno como lead (nome+telefone), mas
        # ele nunca completa o login do app. Quando usa o link em massa depois, o
        # telefone "ja existe" — mas e ele mesmo. Em vez de bloquear, reaproveita a
        # ficha existente (sem StudentIdentity ainda) e so cria o login em cima dela.
        from student_app.workflows.onboarding_workflows import OnboardingWorkflow

        box_root_slug = get_box_runtime_slug()
        lead = Student.objects.create(full_name='Lead Sem Login', phone='5511977777777')

        workflow = OnboardingWorkflow()
        result = workflow.complete_mass_onboarding(
            pending_onboarding={
                'box_root_slug': box_root_slug,
                'provider': StudentIdentityProvider.GOOGLE,
                'provider_subject': 'google-claim-lead',
                'email': 'novo-login-claim@example.com',
            },
            cleaned_data={
                'full_name': 'Lead Atualizado Nome',
                'phone': '5511977777777',
                'birth_date': None,
                'selected_plan': None,
            },
        )

        self.assertTrue(result.is_success, result.error_message)
        self.assertEqual(result.student.id, lead.id)
        self.assertEqual(Student.objects.filter(phone_lookup_index=lead.phone_lookup_index).count(), 1)
        lead.refresh_from_db()
        self.assertEqual(lead.full_name, 'Lead Atualizado Nome')
        self.assertTrue(
            StudentIdentity.objects.filter(student_id=lead.id, provider_subject='google-claim-lead').exists()
        )

    def _mass_onboarding(self, *, link, subject, phone):
        from student_app.workflows.onboarding_workflows import OnboardingWorkflow

        return OnboardingWorkflow().complete_mass_onboarding(
            pending_onboarding={
                'box_root_slug': get_box_runtime_slug(),
                'provider': StudentIdentityProvider.GOOGLE,
                'provider_subject': subject,
                'email': f'{subject}@example.com',
                'box_invite_link_id': link.id,
            },
            cleaned_data={'full_name': 'Aluno Link Grupo', 'phone': phone, 'birth_date': None, 'selected_plan': None},
        )

    def test_complete_mass_onboarding_consumes_one_slot(self):
        link = StudentBoxInviteLink.objects.create(
            box_root_slug=get_box_runtime_slug(),
            expires_at=timezone.now() + timedelta(days=3),
            max_uses=5,
        )

        result = self._mass_onboarding(link=link, subject='google-slot-ok', phone='5511933330001')

        self.assertTrue(result.is_success, result.error_message)
        link.refresh_from_db()
        self.assertEqual(link.use_count, 1)

    def test_complete_mass_onboarding_rolls_back_when_link_is_full(self):
        link = StudentBoxInviteLink.objects.create(
            box_root_slug=get_box_runtime_slug(),
            expires_at=timezone.now() + timedelta(days=3),
            max_uses=1,
            use_count=1,
        )

        result = self._mass_onboarding(link=link, subject='google-slot-full', phone='5511933330002')

        self.assertFalse(result.is_success)
        self.assertEqual(result.status, 'invite_link_unavailable')
        self.assertFalse(Student.objects.filter(phone='5511933330002').exists())
        self.assertFalse(StudentIdentity.objects.filter(provider_subject='google-slot-full').exists())

    def test_mass_invite_form_allows_claimable_lead_phone(self):
        from student_app.forms import MassInviteOnboardingForm

        box_root_slug = get_box_runtime_slug()
        Student.objects.create(full_name='Lead Sem Login Form', phone='5511966666666')

        form = MassInviteOnboardingForm(
            data={'full_name': 'Nome Completo Novo', 'phone': '5511966666666', 'birth_date': ''},
            box_root_slug=box_root_slug,
        )

        self.assertTrue(form.is_valid(), form.errors)

    def test_mass_invite_form_blocks_phone_with_existing_identity(self):
        from student_app.forms import MassInviteOnboardingForm

        box_root_slug = get_box_runtime_slug()
        existing_student = Student.objects.create(full_name='Ja Tem Login Form', phone='5511900000000')
        StudentIdentity.objects.create(
            student_id=existing_student.id,
            student_name=existing_student.full_name,
            box_root_slug=box_root_slug,
            primary_box_root_slug=box_root_slug,
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-form-block-test',
            email='form-block@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )

        form = MassInviteOnboardingForm(
            data={'full_name': 'Outra Pessoa Form', 'phone': '5511900000000', 'birth_date': ''},
            box_root_slug=box_root_slug,
        )

        self.assertFalse(form.is_valid())
        self.assertIn('cadastrado com este WhatsApp', str(form.errors))

    def test_find_claimable_lead_by_phone_returns_none_when_already_has_identity(self):
        # Contraprova: se o Student encontrado JA tem identidade de app neste box,
        # nao e mais "lead esperando login" — e duplicata real, entao nao e
        # reaproveitavel. Quem bloqueia esse caso de verdade na UI e o form
        # (clean_phone, via _student_phone_exists) — este teste garante que o
        # detector de "lead reivindicavel" nao aponta esse Student como candidato,
        # o que faria complete_mass_onboarding tentar reaproveitar indevidamente
        # um cadastro que ja pertence a outra pessoa.
        from student_app.forms import find_claimable_lead_by_phone

        box_root_slug = get_box_runtime_slug()
        existing_student = Student.objects.create(full_name='Ja Tem Login', phone='5511988888888')
        StudentIdentity.objects.create(
            student_id=existing_student.id,
            student_name=existing_student.full_name,
            box_root_slug=box_root_slug,
            primary_box_root_slug=box_root_slug,
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-already-has-login',
            email='ja-tem-login@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )

        claimable = find_claimable_lead_by_phone(normalized_phone='5511988888888', box_root_slug=box_root_slug)

        self.assertIsNone(claimable)

    def test_coach_cannot_clear_membership(self):
        coach = self._create_role_user(
            username='coach-clear-denied',
            email='coach-clear-denied@example.com',
            role_name='Coach',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-coach-clear-denied',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
            clearance_required=True,
        )
        self.client.force_login(coach)

        response = self.client.get(reverse('student-invitation-operations'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Aguardando atestado')
        self.assertNotContains(response, 'Liberar acesso')

        post_response = self.client.post(
            reverse('student-invitation-operations'),
            {'action': 'clear-membership', 'membership_id': str(membership.id)},
            follow=True,
        )
        membership.refresh_from_db()
        self.assertIsNone(membership.cleared_at)
        messages = list(post_response.context['messages'])
        self.assertTrue(any('modo leitura' in str(message) for message in messages))

    def test_owner_revoke_promotes_another_active_membership_to_primary(self):
        owner = get_user_model().objects.create_superuser(
            username='owner-revoke',
            email='owner-revoke@example.com',
            password='Senha@123456',
        )
        identity = StudentIdentity.objects.create(
            student_id=self.student.id, student_name=self.student.full_name,
            box_root_slug=get_box_runtime_slug(),
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='google-revoke-fallback',
            email='aluno@example.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        target_membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        fallback_membership = StudentBoxMembership.objects.create(
            identity=identity,
            student_id=self.student.id,
            box_root_slug='box-secundario',
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        identity.box_root_slug = target_membership.box_root_slug
        identity.primary_box_root_slug = target_membership.box_root_slug
        identity.save(update_fields=['box_root_slug', 'primary_box_root_slug'])
        self.client.force_login(owner)

        response = self.client.post(
            reverse('student-invitation-operations'),
            {
                'action': 'revoke-membership',
                'membership_id': str(target_membership.id),
                'revoke_reason': 'Encerramento operacional.',
            },
        )

        self.assertEqual(response.status_code, 302)
        target_membership.refresh_from_db()
        identity.refresh_from_db()
        fallback_membership.refresh_from_db()
        self.assertEqual(target_membership.status, StudentBoxMembershipStatus.REVOKED)
        self.assertEqual(identity.primary_box_root_slug, fallback_membership.box_root_slug)
        self.assertEqual(identity.box_root_slug, fallback_membership.box_root_slug)

    @override_settings(STUDENT_RESEND_WEBHOOK_SECRET='whsec_test_secret')
    def test_resend_webhook_marks_delivery_as_delivered(self):
        delivery = StudentInvitationDelivery.objects.create(
            invitation=StudentAppInvitation.objects.create(
                student_id=self.student.id, student_name=self.student.full_name,
                invited_email='aluno@example.com',
                expires_at=timezone.now() + timedelta(days=5),
            ),
            channel='email',
            provider='resend',
            status=StudentInvitationDeliveryStatus.SENT,
            recipient='aluno@example.com',
            provider_message_id='email_123',
            sent_at=timezone.now(),
        )
        payload = json.dumps(
            {
                'type': 'email.delivered',
                'created_at': timezone.now().isoformat(),
                'data': {
                    'email_id': 'email_123',
                    'to': ['aluno@example.com'],
                    'created_at': timezone.now().isoformat(),
                },
            }
        ).encode('utf-8')
        webhook_id = 'msg_delivery_1'
        timestamp = str(int(timezone.now().timestamp()))

        response = self.client.post(
            reverse('api-v1-resend-student-invitations-webhook'),
            data=payload,
            content_type='application/json',
            **{
                'HTTP_SVIX_ID': webhook_id,
                'HTTP_SVIX_TIMESTAMP': timestamp,
                'HTTP_SVIX_SIGNATURE': build_resend_svix_signature(
                    secret='whsec_test_secret',
                    webhook_id=webhook_id,
                    timestamp=timestamp,
                    payload=payload,
                ),
            },
        )

        self.assertEqual(response.status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, StudentInvitationDeliveryStatus.DELIVERED)
        self.assertTrue(StudentInvitationDeliveryEvent.objects.filter(provider_event_id=webhook_id).exists())

    @override_settings(STUDENT_RESEND_WEBHOOK_SECRET='whsec_test_secret')
    def test_resend_webhook_marks_delivery_as_bounced(self):
        delivery = StudentInvitationDelivery.objects.create(
            invitation=StudentAppInvitation.objects.create(
                student_id=self.student.id, student_name=self.student.full_name,
                invited_email='aluno@example.com',
                expires_at=timezone.now() + timedelta(days=5),
            ),
            channel='email',
            provider='resend',
            status=StudentInvitationDeliveryStatus.SENT,
            recipient='aluno@example.com',
            provider_message_id='email_bounce_1',
            sent_at=timezone.now(),
        )
        payload = json.dumps(
            {
                'type': 'email.bounced',
                'created_at': timezone.now().isoformat(),
                'data': {
                    'email_id': 'email_bounce_1',
                    'to': ['aluno@example.com'],
                },
            }
        ).encode('utf-8')
        webhook_id = 'msg_bounce_1'
        timestamp = str(int(timezone.now().timestamp()))

        response = self.client.post(
            reverse('api-v1-resend-student-invitations-webhook'),
            data=payload,
            content_type='application/json',
            **{
                'HTTP_SVIX_ID': webhook_id,
                'HTTP_SVIX_TIMESTAMP': timestamp,
                'HTTP_SVIX_SIGNATURE': build_resend_svix_signature(
                    secret='whsec_test_secret',
                    webhook_id=webhook_id,
                    timestamp=timestamp,
                    payload=payload,
                ),
            },
        )

        self.assertEqual(response.status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, StudentInvitationDeliveryStatus.BOUNCED)
        self.assertEqual(delivery.error_message, 'email.bounced')

    @override_settings(STUDENT_RESEND_WEBHOOK_SECRET='whsec_test_secret')
    def test_resend_webhook_rejects_invalid_signature(self):
        payload = json.dumps(
            {
                'type': 'email.delivered',
                'created_at': timezone.now().isoformat(),
                'data': {'email_id': 'email_invalid_sig'},
            }
        ).encode('utf-8')

        response = self.client.post(
            reverse('api-v1-resend-student-invitations-webhook'),
            data=payload,
            content_type='application/json',
            **{
                'HTTP_SVIX_ID': 'msg_invalid_sig',
                'HTTP_SVIX_TIMESTAMP': str(int(timezone.now().timestamp())),
                'HTTP_SVIX_SIGNATURE': 'v1,invalid-signature',
            },
        )

        self.assertEqual(response.status_code, 400)

    @override_settings(STUDENT_RESEND_WEBHOOK_SECRET='whsec_test_secret')
    def test_resend_webhook_ignores_duplicate_event_id(self):
        StudentInvitationDelivery.objects.create(
            invitation=StudentAppInvitation.objects.create(
                student_id=self.student.id, student_name=self.student.full_name,
                invited_email='aluno@example.com',
                expires_at=timezone.now() + timedelta(days=5),
            ),
            channel='email',
            provider='resend',
            status=StudentInvitationDeliveryStatus.SENT,
            recipient='aluno@example.com',
            provider_message_id='email_dup_1',
            sent_at=timezone.now(),
        )
        payload = json.dumps(
            {
                'type': 'email.delivered',
                'created_at': timezone.now().isoformat(),
                'data': {'email_id': 'email_dup_1'},
            }
        ).encode('utf-8')
        webhook_id = 'msg_dup_1'
        timestamp = str(int(timezone.now().timestamp()))
        headers = {
            'HTTP_SVIX_ID': webhook_id,
            'HTTP_SVIX_TIMESTAMP': timestamp,
            'HTTP_SVIX_SIGNATURE': build_resend_svix_signature(
                secret='whsec_test_secret',
                webhook_id=webhook_id,
                timestamp=timestamp,
                payload=payload,
            ),
        }

        first_response = self.client.post(
            reverse('api-v1-resend-student-invitations-webhook'),
            data=payload,
            content_type='application/json',
            **headers,
        )
        second_response = self.client.post(
            reverse('api-v1-resend-student-invitations-webhook'),
            data=payload,
            content_type='application/json',
            **headers,
        )

        self.assertEqual(first_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(StudentInvitationDeliveryEvent.objects.filter(provider_event_id=webhook_id).count(), 1)


class BoxInviteSlotConsumptionTests(TestCase):
    def _link(self, **kwargs):
        defaults = dict(
            box_root_slug=get_box_runtime_slug(),
            expires_at=timezone.now() + timedelta(days=3),
            max_uses=2,
        )
        defaults.update(kwargs)
        return StudentBoxInviteLink.objects.create(**defaults)

    def test_consume_slot_never_exceeds_max_uses(self):
        repo = DjangoStudentIdentityRepository()
        link = self._link(max_uses=2)

        results = [repo.consume_box_invite_slot(link.id) for _ in range(4)]

        self.assertEqual(results, [True, True, False, False])
        link.refresh_from_db()
        self.assertEqual(link.use_count, 2)

    def test_creating_a_new_link_revokes_a_paused_one_so_it_cannot_come_back(self):
        repo = DjangoStudentIdentityRepository()
        paused = self._link(paused_at=timezone.now())

        new_link = repo.create_or_replace_box_invite_link(
            box_root_slug=paused.box_root_slug, expires_in_days=30, max_uses=200, actor_id=None,
        )

        paused.refresh_from_db()
        self.assertIsNotNone(paused.revoked_at)
        self.assertNotEqual(new_link.id, paused.id)

    def test_consume_slot_refuses_paused_revoked_or_expired_links(self):
        repo = DjangoStudentIdentityRepository()
        paused = self._link(paused_at=timezone.now())
        revoked = self._link(revoked_at=timezone.now())
        expired = self._link(expires_at=timezone.now() - timedelta(hours=1))

        for link in (paused, revoked, expired):
            self.assertFalse(repo.consume_box_invite_slot(link.id))
            link.refresh_from_db()
            self.assertEqual(link.use_count, 0)


class StudentDevTokenLoginTests(TestCase):
    """Login de desenvolvimento via token (somente DEBUG)."""

    def _build_identity_and_token(self):
        from control.models import Box
        from student_identity.infrastructure.session import build_student_session_value

        student = Student.objects.create(full_name='Aluno Token', phone='+5511988887777')
        box = Box.objects.filter(schema_name=get_box_runtime_slug()).first()
        identity = StudentIdentity.objects.create(
            student_id=student.id,
            student_name=student.full_name,
            box=box,
            box_root_slug=get_box_runtime_slug(),
            primary_box=box,
            primary_box_root_slug=get_box_runtime_slug(),
            provider=StudentIdentityProvider.GOOGLE,
            provider_subject='dev-token-login-1',
            email='token@app.com',
            status=StudentIdentityStatus.ACTIVE,
        )
        StudentBoxMembership.objects.create(
            identity=identity,
            student_id=student.id,
            box=box,
            box_root_slug=get_box_runtime_slug(),
            status=StudentBoxMembershipStatus.ACTIVE,
        )
        token = build_student_session_value(
            identity_id=identity.id,
            box_root_slug=get_box_runtime_slug(),
            box_id=box.id if box else None,
        )
        return identity, token

    def test_dev_login_is_404_outside_debug(self):
        _, token = self._build_identity_and_token()

        with override_settings(DEBUG=False):
            response = self.client.get(reverse('student-identity-dev-login'), {'token': token})

        self.assertEqual(response.status_code, 404)

    @override_settings(DEBUG=True)
    def test_dev_login_sets_session_cookie_and_redirects_home(self):
        _, token = self._build_identity_and_token()

        response = self.client.get(reverse('student-identity-dev-login'), {'token': token})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('student-app-home'))
        self.assertIn('octobox_student_session', response.cookies)
        payload = read_student_session_value(response.cookies['octobox_student_session'].value)
        self.assertIsNotNone(payload)

    @override_settings(DEBUG=True)
    def test_dev_login_rejects_invalid_token(self):
        response = self.client.get(reverse('student-identity-dev-login'), {'token': 'lixo-invalido'})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Location'], reverse('student-identity-login'))
        self.assertNotIn('octobox_student_session', response.cookies)
