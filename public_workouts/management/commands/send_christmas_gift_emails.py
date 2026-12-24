"""Envia o e-mail do presente de Natal, um por aluno, sem repetir.

Sem --send so' conta os destinatarios. Rode depois do deploy e do cupom.

    python manage.py send_christmas_gift_emails                  # ensaio
    python manage.py send_christmas_gift_emails --only voce@x.com --send
    python manage.py send_christmas_gift_emails --send
"""

import email
import imaplib
import sqlite3
import time
from email.utils import getaddresses
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from public_workouts import christmas_gift
from public_workouts.christmas_gift_email import SUBJECT, build_gift_email
from public_workouts.coach_analytics import student_subscriptions
from public_workouts.models import PublicWorkoutAccount

_IMAP_HOST = 'imap.titan.email'
_FAKE_DOMAINS = ('@example.com', '@example.test', '@test.com', '@localhost')


def mailbox_optouts() -> set[str]:
    """Quem respondeu "SAIR CURVA" (rodape das campanhas desde 16/10/2026)."""
    found = set()
    with imaplib.IMAP4_SSL(_IMAP_HOST, 993, timeout=20) as mailbox:
        mailbox.login(settings.EMAIL_HOST_USER, settings.EMAIL_HOST_PASSWORD)
        status, _ = mailbox.select('INBOX', readonly=True)
        if status != 'OK':
            raise RuntimeError('caixa de respostas inacessivel')
        for criterion in ('SUBJECT', 'BODY'):
            status, data = mailbox.search(None, 'SINCE', '16-Oct-2026', criterion, '"SAIR CURVA"')
            if status != 'OK':
                raise RuntimeError('busca na caixa de respostas falhou')
            for message_id in (data[0] or b'').split():
                status, fetched = mailbox.fetch(message_id, '(BODY.PEEK[HEADER.FIELDS (FROM)])')
                if status != 'OK':
                    raise RuntimeError('leitura da caixa de respostas falhou')
                header = email.message_from_bytes(fetched[0][1])
                found.update(address.lower() for _, address in getaddresses([header.get('From', '')]))
    return found


class Command(BaseCommand):
    help = 'Envia o e-mail do presente de Natal da Curva aos alunos.'

    def add_arguments(self, parser):
        parser.add_argument('--send', action='store_true', help='Envia de verdade.')
        parser.add_argument('--only', help='Envia so para este aluno (teste), sem gravar no registro.')
        parser.add_argument('--ledger', default=str(Path.home() / 'curva-natal-2026.sqlite3'))
        parser.add_argument('--skip-mailbox-check', action='store_true')

    def handle(self, *args, **options):
        base_url = settings.PUBLIC_WORKOUT_PUBLIC_BASE_URL
        if not base_url:
            raise CommandError('PUBLIC_WORKOUT_PUBLIC_BASE_URL nao definida.')
        if not christmas_gift.popup_open():
            raise CommandError('A campanha ja encerrou.')

        if options['only']:
            accounts = list(PublicWorkoutAccount.objects.filter(email__iexact=options['only'].strip()))
            if not accounts:
                raise CommandError('Nenhuma conta da Curva com esse e-mail.')
        else:
            accounts = self._students(skip_mailbox=options['skip_mailbox_check'])

        ledger = None
        if not options['only']:
            ledger = sqlite3.connect(options['ledger'])
        try:
            self._deliver(accounts, ledger=ledger, base_url=base_url, send=options['send'])
        finally:
            if ledger is not None:
                ledger.close()

    def _deliver(self, accounts, *, ledger, base_url: str, send: bool):
        if ledger is not None:
            ledger.execute('CREATE TABLE IF NOT EXISTS sent (account_id INTEGER PRIMARY KEY, state TEXT NOT NULL)')
            done = {row[0] for row in ledger.execute('SELECT account_id FROM sent')}
            accounts = [account for account in accounts if account.pk not in done]

        self.stdout.write(f'destinatarios: {len(accounts)}')
        for account in accounts:
            self.stdout.write(f'  conta {account.pk}')
        if not send:
            self.stdout.write('Ensaio: nada foi enviado. Use --send para enviar.')
            return

        from signup.email_sender import send_html_email

        sent = 0
        for account in accounts:
            code = christmas_gift.ensure_gift_code(account.pk)
            text, html = build_gift_email(
                share_url=christmas_gift.whatsapp_url(code, base_url=base_url), base_url=base_url,
            )
            # Marca antes de enviar: na duvida, nunca mandar duas vezes.
            if ledger is not None:
                with ledger:
                    ledger.execute('INSERT INTO sent VALUES (?, ?)', (account.pk, 'sending'))
            send_html_email(subject=SUBJECT, text_body=text, html_body=html, to_email=account.email)
            if ledger is not None:
                with ledger:
                    ledger.execute('UPDATE sent SET state = ? WHERE account_id = ?', ('sent', account.pk))
            sent += 1
            time.sleep(1)
        self.stdout.write(self.style.SUCCESS(f'enviados: {sent}'))

    def _students(self, *, skip_mailbox: bool):
        """Alunos da Curva: sem cancelados, sem pagamento pendente e sem conta de teste."""
        if skip_mailbox:
            optouts = set()
        else:
            try:
                optouts = mailbox_optouts()
            except Exception as exc:
                raise CommandError(
                    f'Nao consegui ler quem pediu para sair ({type(exc).__name__}). Nada foi enviado.'
                ) from exc
        accounts = []
        for subscription in student_subscriptions().select_related('account').order_by('account_id'):
            address = subscription.account.email.strip().lower()
            if '@' not in address or address.endswith(_FAKE_DOMAINS) or address in optouts:
                continue
            accounts.append(subscription.account)
        return accounts
