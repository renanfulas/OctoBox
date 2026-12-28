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
from public_workouts.owner_report import (
    _friendly_name,
    build_owner_report_facts,
    generate_owner_report_ai,
    send_owner_report,
)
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
        'model': 'claude-haiku-5-5', 'stop_reason': stop_reason,
        'content': [{'type': 'text', 'text': json.dumps(report, ensure_ascii=False)}],
    })


AGENT_REPORT = {
    'frase': 'Chame quem parou ainda hoje.',
    'mensagens': {
        'abre': 'Ficou alguma dúvida no treino?',
        'nunca': 'Bora começar esta semana?',
        'parou': 'Senti sua falta no treino, tudo certo?',
    },
}


class OwnerReportFactsTests(TestCase):
    def setUp(self):
        self.gone = _student('sumida@example.com', plan_slug='sumida')
        _log(self.gone, days_ago=15)
        self.ending = _student('fim@example.com', plan_slug='fim-bloco', block_ends_in=3)
        _log(self.ending, days_ago=1)

    def test_agent_facts_are_counts_only(self):
        facts, _ = build_owner_report_facts()

        dumped = json.dumps(facts, ensure_ascii=False).lower()
        for secret in ('@example.com', 'sumida', 'fim', '11999990000'):
            self.assertNotIn(secret, dumped)
        self.assertEqual((facts['total'], facts['treinos_vencidos_ou_vencendo']), (2, 1))

    def test_each_student_shows_once_with_a_readable_name(self):
        _, local = build_owner_report_facts()

        rows = {r['name']: (r['group'], r['detail'], r['needs_block']) for r in local['rows']}
        self.assertEqual(len(local['rows']), 2)
        self.assertEqual(rows['Sumida'], ('parou', 'há 15 dias', False))
        self.assertEqual(rows['Fim Bloco'], ('treinaram', '1 dia', True))

    def test_name_prefers_the_plan_slug_over_the_email(self):
        self.assertEqual(_friendly_name('mariasilva4188@example.com', 'maria-souza'), 'Maria Souza')
        self.assertEqual(_friendly_name('joana@example.com', 'hipertrofia-3x'), 'Joana')
        self.assertEqual(_friendly_name('ana_exemplo@example.com'), 'Ana Exemplo')
        self.assertEqual(_friendly_name('fulano97@example.com'), 'Fulano')
        self.assertEqual(_friendly_name('1234@example.com'), '1234')
        self.assertEqual(_friendly_name('Beltrano'), 'Beltrano')


@override_settings(CURVA_OWNER_REPORT_EMAILS=['dono@example.com'])
class OwnerReportSendTests(TestCase):
    def setUp(self):
        self.gone = _student('sumida@example.com', plan_slug='sumida')
        _log(self.gone, days_ago=15)

    def test_without_api_key_sends_the_default_report(self):
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': ''}), mock.patch(SENDER) as send:
            result = send_owner_report()

        self.assertEqual(result['sent'], {'dono@example.com': 'sent'})
        kwargs = send.call_args.kwargs
        self.assertIn('0 de 1 treinaram', kwargs['subject'])
        self.assertIn('sem agente', kwargs['subject'])
        self.assertIn('PARARAM (1)', kwargs['text_body'])
        self.assertIn('Sumida — há 15 dias', kwargs['text_body'])
        self.assertIn('https://wa.me/11999990000?text=Oi%21%20Senti', kwargs['html_body'])
        self.assertNotIn('sumida@example.com', kwargs['text_body'] + kwargs['html_body'])

    def test_agent_writes_the_phrase_from_counts_only(self):
        env = {'ANTHROPIC_API_KEY': 'test-key', 'ANTHROPIC_WORKSPACE_ID': 'wrkspc_test'}
        with mock.patch.dict('os.environ', env), \
                mock.patch('public_workouts.owner_report.requests.post', return_value=_agent_reply(AGENT_REPORT)) as post, \
                mock.patch(SENDER) as send:
            result = send_owner_report()

        self.assertTrue(result['email']['from_agent'])
        self.assertEqual(post.call_args.kwargs['headers']['anthropic-workspace-id'], 'wrkspc_test')
        body = post.call_args.kwargs['json']
        self.assertEqual(body['model'], 'claude-haiku-5-5')
        self.assertEqual(body['output_config']['effort'], 'low')
        self.assertNotIn('fallbacks', body)
        self.assertNotIn('sumida', json.dumps(body, ensure_ascii=False).lower())
        kwargs = send.call_args.kwargs
        self.assertNotIn('sem agente', kwargs['subject'])
        self.assertIn('Chame quem parou ainda hoje.', kwargs['html_body'])
        self.assertIn('Senti sua falta no treino', kwargs['text_body'])

    def test_phrase_with_a_day_count_and_message_that_reveals_tracking_are_replaced(self):
        report = {
            'frase': 'Os 9 que pararam há 10 dias pedem contato.',
            'mensagens': {**AGENT_REPORT['mensagens'], 'parou': 'Vi que você sumiu do app.'},
        }
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': 'test-key'}), \
                mock.patch('public_workouts.owner_report.requests.post', return_value=_agent_reply(report)), \
                mock.patch(SENDER) as send:
            send_owner_report()

        self.assertNotIn('Vi que', send.call_args.kwargs['text_body'])
        self.assertNotIn('10 dias', send.call_args.kwargs['text_body'])
        self.assertIn('Comece por quem não treinou.', send.call_args.kwargs['text_body'])
        self.assertIn('Senti sua falta. Tudo bem por aí?', send.call_args.kwargs['text_body'])

    def test_refusal_falls_back_to_default(self):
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

        self.assertIn('sem agente', send.call_args.kwargs['subject'])

    def test_dry_run_command_sends_nothing(self):
        out = StringIO()
        with mock.patch.dict('os.environ', {'ANTHROPIC_API_KEY': ''}), mock.patch(SENDER) as send:
            call_command('send_curva_owner_report', '--dry-run', stdout=out)

        send.assert_not_called()
        self.assertIn('PARARAM (1)', out.getvalue())
