"""Relatório semanal do dono: fatos pseudonimizados, agente com fallback, e-mail."""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from public_workouts.billing import get_or_create_subscription
from public_workouts.models import (
    PublicWorkoutAccount,
    PublicWorkoutLoadLog,
    PublicWorkoutLoadLogSetRole,
    PublicWorkoutSubscriptionStatus,
    PublicWorkoutTier,
)
from public_workouts.owner_report import build_owner_report_facts, generate_owner_report_ai, send_owner_report
from public_workouts.schema import build_example_payload
from public_workouts.services import publish_program

SENDER = 'signup.email_sender.send_html_email'


def _student(email, *, plan_slug, block_ends_in=None):
    account = PublicWorkoutAccount.objects.create(email=email, whatsapp='11999990000')
    subscription = get_or_create_subscription(account=account, tier=PublicWorkoutTier.COMPLETO, plan_slug=plan_slug)
    subscription.status = PublicWorkoutSubscriptionStatus.ACTIVE
    subscription.save(update_fields=['status'])
    if block_ends_in is not None:
        payload = build_example_payload()
        payload['weeks'] = 4
        payload['started_on'] = (timezone.localdate() + timedelta(days=block_ends_in - 28)).isoformat()
        publish_program(slug=plan_slug, payload=payload)
    return account


def _log(account, *, days_ago):
    PublicWorkoutLoadLog.objects.create(
        account=account, movement_slug='squat', weight_kg=Decimal('100'), reps=8,
        performed_on=timezone.localdate() - timedelta(days=days_ago), set_role=PublicWorkoutLoadLogSetRole.TOP_SET,
        idempotency_key=f'{account.pk}-{days_ago}',
    )


class _FakeResponse:
    def __init__(self, payload, status=200):
        self._payload, self.status_code = payload, status

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(response=self)

    def json(self):
        return self._payload


def _agent_reply(report, *, stop_reason='end_turn'):
    return _FakeResponse({
        'model': 'claude-opus-5-5', 'stop_reason': stop_reason,
        'content': [{'type': 'text', 'text': json.dumps(report, ensure_ascii=False)}],
    })


AGENT_REPORT = {
    'visao': 'Semana fraca: A01 sumiu e o bloco de A02 está acabando.',
    'decisoes': [{
        'prioridade': 'alta', 'titulo': 'Chamar A01', 'acao': 'Treinador chama hoje.',
        'porque': 'A01 está há 15 dias sem treinar.', 'alunos': ['A01'],
        'mensagem_sugerida': 'Oi! Senti sua falta no treino essa semana, tudo certo?',
    }],
    'funcionando': ['A02 treinou 3x.'],
    'observar': [],
}


class OwnerReportFactsTests(TestCase):
    def setUp(self):
        self.gone = _student('sumida@example.com', plan_slug='sumida')
        _log(self.gone, days_ago=15)
        self.ending = _student('fim@example.com', plan_slug='fim-bloco', block_ends_in=3)
        _log(self.ending, days_ago=1)

    def test_facts_never_carry_email_or_whatsapp(self):
        facts, local = build_owner_report_facts()

        dumped = json.dumps(facts, ensure_ascii=False, default=str)
        self.assertNotIn('@example.com', dumped)
        self.assertNotIn('11999990000', dumped)
        self.assertEqual({row['aluno'] for row in facts['alunos']}, set(local['people']))

    def test_block_ending_soon_reaches_the_agent(self):
        facts, local = build_owner_report_facts()

        code = local['code_by_account'][self.ending.pk]
        row = next(r for r in facts['alunos'] if r['aluno'] == code)
        self.assertEqual(row['bloco']['dias_para_fim_da_primeira_volta'], 3)
        self.assertIn(code, local['blocks'])


@override_settings(CURVA_OWNER_REPORT_EMAILS=['dono@example.com'])
class OwnerReportSendTests(TestCase):
    def setUp(self):
        self.gone = _student('sumida@example.com', plan_slug='sumida')
        _log(self.gone, days_ago=15)

    def test_without_api_key_sends_deterministic_report(self):
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': ''}), mock.patch(SENDER) as send:
            result = send_owner_report()

        self.assertEqual(result['sent'], {'dono@example.com': 'sent'})
        kwargs = send.call_args.kwargs
        self.assertIn('sem leitura do agente', kwargs['subject'])
        self.assertIn('Sumiram do treino', kwargs['text_body'])

    def test_agent_report_goes_out_with_names_and_request_has_no_pii(self):
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': 'test-key', 'ANTHROPIC_WORKSPACE_ID': 'wrkspc_test'}), \
                mock.patch('public_workouts.owner_report.requests.post', return_value=_agent_reply(AGENT_REPORT)) as post, \
                mock.patch(SENDER) as send:
            result = send_owner_report()

        self.assertTrue(result['email']['from_agent'])
        self.assertEqual(post.call_args.kwargs['headers']['anthropic-workspace-id'], 'wrkspc_test')
        body = post.call_args.kwargs['json']
        self.assertEqual(body['model'], 'claude-opus-5-5')
        self.assertEqual(body['output_config']['format']['type'], 'json_schema')
        self.assertNotIn('sumida@example.com', json.dumps(body, ensure_ascii=False))
        kwargs = send.call_args.kwargs
        self.assertNotIn('sem leitura do agente', kwargs['subject'])
        self.assertIn('Senti sua falta', kwargs['html_body'])
        self.assertNotIn('A01', kwargs['text_body'])  # código virou nome do aluno

    def test_refusal_falls_back_to_deterministic(self):
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': 'test-key'}), \
                mock.patch('public_workouts.owner_report.requests.post',
                           return_value=_agent_reply(AGENT_REPORT, stop_reason='refusal')):
            facts, _ = build_owner_report_facts()
            self.assertIsNone(generate_owner_report_ai(facts))

    def test_http_error_never_raises(self):
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': 'test-key'}), \
                mock.patch('public_workouts.owner_report.requests.post', return_value=_FakeResponse({}, status=500)), \
                mock.patch(SENDER) as send:
            send_owner_report()

        self.assertIn('sem leitura do agente', send.call_args.kwargs['subject'])

    def test_dry_run_command_sends_nothing(self):
        out = StringIO()
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': ''}), mock.patch(SENDER) as send:
            call_command('send_curva_owner_report', '--dry-run', stdout=out)

        send.assert_not_called()
        self.assertIn('DECISÕES', out.getvalue())
