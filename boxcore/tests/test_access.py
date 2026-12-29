"""
ARQUIVO: testes do modulo de acesso.

POR QUE ELE EXISTE:
- Valida o fluxo de entrada, visao de papeis e bootstrap de grupos.

O QUE ESTE ARQUIVO FAZ:
1. Testa redirecionamento inicial.
2. Testa renderizacao da tela de acessos.
3. Testa criacao dos grupos padrao.
4. Testa presenca do papel DEV e permissoes importantes do sistema.

PONTOS CRITICOS:
- Se esses testes quebrarem, normalmente houve impacto em login, roles ou permissoes.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.test import TestCase
from django.test.utils import override_settings
from django.urls import reverse

from access.roles import ROLE_COACH, ROLE_DEV, ROLE_MANAGER, ROLE_OWNER, ROLE_RECEPTION


@override_settings(
    ALLOWED_HOSTS=['testserver', 'www.octoboxfit.com.br', 'app.octoboxfit.com.br', 'octoboxfit.com.br'],
    STUDENT_OAUTH_PUBLIC_BASE_URL='https://app.octoboxfit.com.br',
)
class AccessViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username='owner',
            email='owner@example.com',
            password='senha-forte-123',
        )

    def test_home_renders_marketing_landing_for_anonymous_user(self):
        response = self.client.get(reverse('home'), HTTP_HOST='www.octoboxfit.com.br')

        self.assertEqual(response.status_code, 200)
        # Copy revisada do landing comercial (early adopters edition).
        # Antes: 'Seu box com presenca premium. Sua operacao no controle.'
        # Reformulado para o headline atual + frase resumo.
        self.assertContains(response, 'Seu box, sob controle.')
        self.assertContains(response, 'https://app.octoboxfit.com.br/login/')

    def test_login_route_renders_entry_hub(self):
        response = self.client.get(reverse('login'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Seu box, sem excesso.')
        self.assertContains(response, 'Continuar com Google')
        self.assertContains(response, 'Entrar com usuário')
        self.assertContains(response, reverse('login-staff'))

    def test_staff_login_route_renders_internal_form(self):
        response = self.client.get(reverse('login-staff'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Entrar na equipe')
        self.assertContains(response, 'Acesso interno')
        self.assertContains(response, 'name="username"', html=False)
        self.assertContains(response, 'name="password"', html=False)

    def test_access_overview_renders_role_matrix(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('access-overview'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Criar perfil sem abrir o admin')
        self.assertContains(response, 'class="table-card access-role-card"', count=4)
        for label in ('Owner', 'Manager', 'Recepção', 'Coach'):
            self.assertContains(response, f'<h2 class="operation-card-title">{label}</h2>', html=True)
        self.assertNotContains(response, '<h2 class="operation-card-title">DEV</h2>', html=True)
        self.assertNotContains(response, 'Candidato (Audit)')
        self.assertNotContains(response, 'Editar e ativar perfis sem admin')

    def test_access_overview_shows_management_panel_only_when_requested(self):
        self.client.force_login(self.user)

        response = self.client.get(f"{reverse('access-overview')}?manage_profiles=1")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Editar e ativar perfis sem admin')
        self.assertContains(response, 'Ocultar')

    def test_authenticated_shell_renders_logout_as_post_form(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('access-overview'))

        self.assertContains(response, 'method="post"')
        self.assertContains(response, 'action="{}"'.format(reverse('logout')))
        self.assertContains(response, 'csrfmiddlewaretoken')
        self.assertContains(
            response,
            '<button type="submit" class="profile-menu-item is-danger" role="menuitem">Sair</button>',
            html=True,
        )

    def test_owner_can_create_access_profile_without_admin(self):
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('access-overview'),
            {
                'full_name': 'Maria Operacao',
                'username': 'maria.operacao',
                'email': 'maria.operacao@example.com',
                'password': 'SenhaTemporaria@123',
                'role': ROLE_MANAGER,
            },
        )

        self.assertEqual(response.status_code, 302)
        created_user = get_user_model().objects.get(username='maria.operacao')
        self.assertEqual(created_user.first_name, 'Maria')
        self.assertEqual(created_user.last_name, 'Operacao')
        self.assertTrue(created_user.groups.filter(name=ROLE_MANAGER).exists())

    def test_owner_can_update_access_profile_without_admin(self):
        target_user = get_user_model().objects.create_user(
            username='joao.time',
            email='joao@old.example.com',
            password='Senha@123',
            first_name='Joao',
            last_name='Time',
        )
        reception_group, _ = Group.objects.get_or_create(name=ROLE_RECEPTION)
        target_user.groups.add(reception_group)
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('access-overview'),
            {
                'access_action': 'update',
                'target_profile_id': str(target_user.id),
                f'profile-{target_user.id}-full_name': 'Joao Gestor',
                f'profile-{target_user.id}-email': 'joao@new.example.com',
                f'profile-{target_user.id}-role': ROLE_MANAGER,
            },
        )

        self.assertEqual(response.status_code, 302)
        target_user.refresh_from_db()
        self.assertEqual(target_user.first_name, 'Joao')
        self.assertEqual(target_user.last_name, 'Gestor')
        self.assertEqual(target_user.email, 'joao@new.example.com')
        self.assertTrue(target_user.groups.filter(name=ROLE_MANAGER).exists())

    def test_owner_can_toggle_access_profile_status_without_admin(self):
        target_user = get_user_model().objects.create_user(
            username='ana.time',
            email='ana@example.com',
            password='Senha@123',
        )
        self.client.force_login(self.user)

        response = self.client.post(
            reverse('access-overview'),
            {
                'access_action': 'toggle_active',
                'target_profile_id': str(target_user.id),
            },
        )

        self.assertEqual(response.status_code, 302)
        target_user.refresh_from_db()
        self.assertFalse(target_user.is_active)


class BootstrapRolesCommandTests(TestCase):
    def test_command_creates_default_groups(self):
        call_command('bootstrap_roles')

        self.assertTrue(Group.objects.filter(name=ROLE_OWNER).exists())
        self.assertTrue(Group.objects.filter(name=ROLE_DEV).exists())
        self.assertTrue(Group.objects.filter(name=ROLE_MANAGER).exists())
        self.assertTrue(Group.objects.filter(name=ROLE_RECEPTION).exists())
        self.assertTrue(Group.objects.filter(name=ROLE_COACH).exists())

    def test_manager_group_receives_payment_visibility(self):
        call_command('bootstrap_roles')

        manager_group = Group.objects.get(name=ROLE_MANAGER)

        self.assertTrue(manager_group.permissions.filter(codename='view_payment').exists())

    def test_dev_group_receives_audit_visibility(self):
        call_command('bootstrap_roles')

        dev_group = Group.objects.get(name=ROLE_DEV)

        self.assertTrue(dev_group.permissions.filter(codename='view_auditevent').exists())

    def test_owner_group_receives_student_invitation_admin_permissions(self):
        call_command('bootstrap_roles')

        owner_group = Group.objects.get(name=ROLE_OWNER)

        self.assertTrue(owner_group.permissions.filter(codename='view_studentappinvitation').exists())
        self.assertTrue(owner_group.permissions.filter(codename='change_studentappinvitation').exists())

    def test_dev_group_receives_student_invitation_visibility(self):
        call_command('bootstrap_roles')

        dev_group = Group.objects.get(name=ROLE_DEV)

        self.assertTrue(dev_group.permissions.filter(codename='view_studentappinvitation').exists())

    def test_command_recreates_missing_default_permissions(self):
        Permission.objects.filter(codename='view_auditevent').delete()

        call_command('bootstrap_roles')

        dev_group = Group.objects.get(name=ROLE_DEV)
        self.assertTrue(dev_group.permissions.filter(codename='view_auditevent').exists())

    def test_command_uses_public_content_types_inside_tenant_context(self):
        from django.contrib.contenttypes.models import ContentType
        from django.db import connection

        if connection.vendor != 'postgresql':
            self.skipTest('Requer PostgreSQL com django-tenants')

        from django_tenants.utils import get_public_schema_name, schema_context
        from auditing.models import AuditEvent

        self.addCleanup(ContentType.objects.clear_cache)
        tenant_schema = connection.schema_name
        self.assertNotEqual(tenant_schema, get_public_schema_name())
        call_command('bootstrap_roles')
        self.assertEqual(connection.schema_name, tenant_schema)

        with schema_context(get_public_schema_name()):
            content_type = ContentType.objects.get_for_model(AuditEvent)
            permission = Permission.objects.get(codename='view_auditevent', content_type=content_type)
            self.assertTrue(
                ContentType.objects.filter(
                    pk=permission.content_type_id,
                    app_label=AuditEvent._meta.app_label,
                    model=AuditEvent._meta.model_name,
                ).exists()
            )
