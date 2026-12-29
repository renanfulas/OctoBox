from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from access.forms import AccessProfileCreateForm, AccessProfileUpdateForm
from access.roles import ROLE_COACH, ROLE_DEV, ROLE_HONEYPOT, ROLE_MANAGER, ROLE_OWNER, ROLE_RECEPTION
from control.models import Membership


class AccessOverviewViewTests(TestCase):
    def setUp(self):
        call_command('bootstrap_roles')
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(
            username='access-owner',
            password='senha-forte-123',
            email='access-owner@example.com',
        )
        self.owner.groups.add(Group.objects.get(name=ROLE_OWNER))
        self.client.force_login(self.owner)

    def test_access_overview_renders_for_owner(self):
        response = self.client.get(reverse('access-overview'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Papéis e acessos')

    def test_profile_forms_only_accept_operational_roles(self):
        for form_class in (AccessProfileCreateForm, AccessProfileUpdateForm):
            with self.subTest(form=form_class.__name__):
                role_field = form_class().fields['role']
                self.assertEqual(
                    [slug for slug, _ in role_field.choices],
                    [ROLE_OWNER, ROLE_MANAGER, ROLE_RECEPTION, ROLE_COACH],
                )
                for role in (ROLE_DEV, ROLE_HONEYPOT):
                    with self.assertRaises(ValidationError):
                        role_field.clean(role)

    def test_management_panel_omits_support_and_audit_profiles(self):
        support = get_user_model().objects.create_superuser(username='support-user')
        Membership.objects.filter(user=support).update(role=Membership.Role.DEV)
        candidate = get_user_model().objects.create_user(username='audit-user')
        candidate.groups.add(Group.objects.get(name=ROLE_HONEYPOT))

        response = self.client.get(reverse('access-overview'), {'manage_profiles': '1'})

        self.assertContains(response, '@access-owner')
        self.assertNotContains(response, '@support-user')
        self.assertNotContains(response, '@audit-user')

    def test_access_overview_can_create_profile(self):
        response = self.client.post(
            reverse('access-overview'),
            data={
                'access_action': 'create',
                'full_name': 'Perfil Novo',
                'username': 'perfil.novo',
                'email': 'perfil.novo@example.com',
                'password': 'Senha-temporaria-123',
                'role': ROLE_OWNER,
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(get_user_model().objects.filter(username='perfil.novo').exists())
