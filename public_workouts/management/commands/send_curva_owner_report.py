from pathlib import Path

from django.core.management.base import BaseCommand

from public_workouts.owner_report import REPORT_WINDOW_DAYS, owner_report_recipients, send_owner_report


class Command(BaseCommand):
    help = (
        'Relatório semanal do Curva para o dono: o agente lê as métricas do analytics '
        'e manda decisões + visão por e-mail. Só leitura; não altera alunos.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, choices=(7, 30, 90), default=REPORT_WINDOW_DAYS)
        parser.add_argument('--to', action='append', help='Destinatário (repetível). Padrão: CURVA_OWNER_REPORT_EMAILS.')
        parser.add_argument('--no-ai', action='store_true', help='Pula o agente e manda só as decisões da tela.')
        parser.add_argument('--dry-run', action='store_true', help='Monta e mostra o relatório sem enviar.')
        parser.add_argument('--html-out', help='Salva o HTML do e-mail neste arquivo (prévia).')

    def handle(self, *args, **options):
        recipients = options['to'] or owner_report_recipients()
        if not recipients and not options['dry_run']:
            self.stderr.write('Nenhum destinatário: configure CURVA_OWNER_REPORT_EMAILS ou use --to.')
            return
        result = send_owner_report(
            window_days=options['days'], recipients=recipients,
            use_ai=not options['no_ai'], dry_run=options['dry_run'],
        )
        email = result['email']
        if options['html_out']:
            Path(options['html_out']).write_text(email['html'], encoding='utf-8')
        if options['dry_run']:
            self.stdout.write(email['text'])
        origin = 'agente' if email['from_agent'] else 'determinístico (sem agente)'
        self.stdout.write(
            f"Relatório {origin}: {result['students']} aluno(s); envio: {result['sent'] or 'dry-run'}"
        )
