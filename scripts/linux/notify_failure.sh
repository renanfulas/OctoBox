#!/usr/bin/env bash
# Avisa por e-mail que um servico do systemd falhou. Chamado por
# octobox-alert@.service (OnFailure=). No maximo um aviso por servico a cada
# OCTOBOX_ALERT_REPEAT_HOURS: o runtime-check roda a cada 5 minutos.
set -euo pipefail

unit="${1:?informe o nome do servico}"
: "${OCTOBOX_ALERT_EMAIL:=}"
: "${OCTOBOX_ALERT_REPEAT_HOURS:=12}"
state_dir="${STATE_DIRECTORY:-/var/lib/octobox-alert}"

if [[ -z "${OCTOBOX_ALERT_EMAIL}" ]]; then
  echo "OCTOBOX_ALERT_EMAIL vazio: falha de ${unit} sem aviso." >&2
  exit 0
fi

stamp="${state_dir}/${unit}.sent"
if [[ -f "${stamp}" ]] && (( $(date +%s) - $(stat -c %Y "${stamp}") < OCTOBOX_ALERT_REPEAT_HOURS * 3600 )); then
  exit 0
fi

OCTOBOX_ALERT_UNIT="${unit}" OCTOBOX_ALERT_LOG="$(journalctl -u "${unit}" -n 15 --no-pager -o cat 2>/dev/null || true)" python3 - <<'PYTHON'
import os
import smtplib
import socket
from email.message import EmailMessage

env = os.environ
unit = env['OCTOBOX_ALERT_UNIT']
message = EmailMessage()
message['Subject'] = f'[OctoBox] falhou no servidor: {unit}'
message['From'] = env.get('STUDENT_EMAIL_FROM') or env['EMAIL_HOST_USER']
message['To'] = env['OCTOBOX_ALERT_EMAIL']
message.set_content(
    f'O servico {unit} falhou em {socket.gethostname()}.\n\n'
    f'Ultimas linhas do registro:\n{env.get("OCTOBOX_ALERT_LOG", "")}\n'
)
use_ssl = env.get('EMAIL_USE_SSL', '').strip().lower() in ('1', 'true', 'yes')
factory = smtplib.SMTP_SSL if use_ssl else smtplib.SMTP
with factory(env['EMAIL_HOST'], int(env.get('EMAIL_PORT') or (465 if use_ssl else 587)), timeout=30) as smtp:
    if not use_ssl and env.get('EMAIL_USE_TLS', '').strip().lower() in ('1', 'true', 'yes'):
        smtp.starttls()
    smtp.login(env['EMAIL_HOST_USER'], env['EMAIL_HOST_PASSWORD'])
    smtp.send_message(message)
PYTHON

# So marca depois do envio: se o SMTP falhar, a proxima execucao tenta de novo.
touch "${stamp}"
echo "Aviso de falha de ${unit} enviado."
