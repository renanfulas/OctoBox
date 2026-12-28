"""Regressões do preparo multi-tenant e da quarentena da suíte."""

from datetime import date, timedelta
from unittest import skipUnless

import pytest
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase

import conftest
from control.models import Membership
from students.models import Student


def test_required_postgres_rejects_sqlite_before_collection(monkeypatch):
    monkeypatch.setenv('OCTOBOX_REQUIRE_POSTGRES', '1')
    monkeypatch.setitem(settings.DATABASES['default'], 'ENGINE', 'django.db.backends.sqlite3')
    with pytest.raises(pytest.exit.Exception, match='OCTOBOX_REQUIRE_POSTGRES') as result:
        conftest.pytest_configure(None)
    assert result.value.returncode == 3


@pytest.mark.requires_postgres
@skipUnless(connection.vendor == 'postgresql', 'O teste de schema requer PostgreSQL')
class TenantClassSetupTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.setup_schema = connection.schema_name
        cls.student = Student.objects.create(full_name='Aluno de controle')
        cls.user = get_user_model().objects.create_user(username='tenant-setup-check')

    def test_tenant_and_membership_are_ready_before_the_first_method(self):
        self.assertEqual(self.setup_schema, 'box_test')
        self.assertTrue(Student.objects.filter(pk=self.student.pk).exists())
        self.assertTrue(Membership.objects.filter(user=self.user, box__schema_name=self.setup_schema).exists())


@pytest.fixture
def inventory(tmp_path, monkeypatch):
    path = tmp_path / 'broken-tests.txt'
    monkeypatch.setattr(conftest, '_BROKEN_TESTS_FILE', path)
    monkeypatch.setenv('CI', 'true')
    monkeypatch.setenv('OCTOBOX_RUN_BROKEN_TESTS', '1')
    return path


def test_full_suite_runs_even_valid_quarantine_entries(inventory, monkeypatch):
    node = 'tests/test_example.py::test_case'
    since = date.today() - timedelta(days=30)
    inventory.write_text(f'# histórico\n{node} ticket=#123 owner=@dev since={since} # motivo\n', encoding='utf-8')
    assert conftest._load_broken_tests() == set()
    monkeypatch.delenv('OCTOBOX_RUN_BROKEN_TESTS')
    assert conftest._load_broken_tests() == {node}


@pytest.mark.parametrize('fields', [
    'ticket=#1 since={today}',
    'owner=@dev since={today}',
    'owner=@dev ticket=#1',
    'owner=@dev ticket=#1 since=invalido',
    'owner=@dev ticket=#1 since={expired}',
    'owner=@dev ticket=#1 since={future}',
])
def test_ci_rejects_invalid_quarantine_even_when_running_all_tests(inventory, fields):
    today = date.today()
    fields = fields.format(today=today, expired=today - timedelta(days=31), future=today + timedelta(days=1))
    inventory.write_text(f'tests/test_example.py::test_case {fields}\n', encoding='utf-8')
    with pytest.raises(pytest.UsageError, match='broken-tests.txt:1'):
        conftest._load_broken_tests()
