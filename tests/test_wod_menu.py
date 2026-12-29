"""
ARQUIVO: o item WOD do menu lateral.

POR QUE EXISTE:
- o coach chega ao WOD pelo menu, e nao so por atalhos de outras telas;
- cada papel cai numa pagina que ele pode abrir.
"""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.urls import reverse

from access.roles import ROLE_RECEPTION
from tests.workout_test_support import WorkoutFlowBaseTestCase


class WodMenuTests(WorkoutFlowBaseTestCase):
    def _menu(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.context['sidebar_navigation']

    def _wod_items(self, url):
        return [item for item in self._menu(url) if item['nav_key'] == 'wod']

    def test_coach_opens_the_week_from_the_menu(self):
        items = self._wod_items(reverse('coach-workspace'))

        self.assertEqual([(item['label'], item['href']) for item in items], [('WOD', reverse('workout-smart-paste'))])
        self.assertFalse(items[0]['is_active'])
        self.assertEqual(self.client.get(items[0]['href']).status_code, 200)

    def test_only_the_wod_item_is_lit_on_the_coach_wod_pages(self):
        pages = [
            reverse('workout-smart-paste'),
            reverse('workout-planner'),
            reverse('workout-template-management'),
            reverse('workout-publication-history'),
            reverse('coach-session-workout-editor', args=[self.session.id]),
        ]
        for url in pages:
            with self.subTest(url=url):
                lit = [item['nav_key'] for item in self._menu(url) if item['is_active']]
                self.assertEqual(lit, ['wod'])

    def test_owner_and_manager_keep_the_approval_board(self):
        board = reverse('workout-approval-board')
        for login in (self.login_as_owner, self.login_as_manager):
            with self.subTest(login=login.__name__):
                login()
                items = self._wod_items(board)
                self.assertEqual([(item['href'], item['is_active']) for item in items], [(board, True)])

    def test_reception_has_no_wod_item(self):
        reception = get_user_model().objects.create_user(
            username='recepcao-wod', email='recepcao-wod@example.com', password='senha-forte-123',
        )
        reception.groups.add(Group.objects.get(name=ROLE_RECEPTION))
        self.client.force_login(reception)

        self.assertEqual(self._wod_items(reverse('class-grid')), [])
