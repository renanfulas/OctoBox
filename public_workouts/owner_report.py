"""
ARQUIVO: relatório semanal do dono do Curva -- um e-mail curto que diz quem
treinou, quem precisa de um chamado e qual treino está vencido.

POR QUE ELE EXISTE:
- A tela de analytics já centraliza adesão e fim de bloco, mas só ajuda quem
  abre a tela. Este módulo leva a leitura até o e-mail do dono, uma vez por
  semana.

O QUE ESTE ARQUIVO FAZ:
1. monta as linhas (um aluno por linha, cada um em UM grupo só) a partir de
   build_coach_analytics + posição do bloco (periodization.block_position).
2. pede ao Claude só a frase da semana e três mensagens curtas, mandando
   apenas contagens -- nenhum dado de aluno sai do servidor.
3. sem chave, erro ou resposta inválida: usa a frase e as mensagens padrão.
   O e-mail sempre sai.

PONTOS CRÍTICOS:
- O relatório vai SÓ para a equipe (CURVA_OWNER_REPORT_EMAILS). O aluno nunca
  pode saber que existe IA: o prompt proíbe isso nas mensagens sugeridas.
- Cada aluno aparece uma vez. Não repetir nome em outro grupo.
- HTTP cru via `requests` (mesma convenção de weekly_review_ai.py).
- Nunca levanta exceção por causa da IA.
"""

from __future__ import annotations

import json
import logging
import os
import re
from urllib.parse import quote

import requests
from django.conf import settings
from django.urls import reverse
from shared_support.anthropic_headers import anthropic_workspace_headers

logger = logging.getLogger(__name__)

REPORT_WINDOW_DAYS = 7
BLOCK_DUE_DAYS = 7  # bloco que acaba em até 7 dias (ou já repetindo) vira aviso

_ANTHROPIC_MESSAGES_URL = 'https://api.anthropic.com/v1/messages'
_ANTHROPIC_API_VERSION = '2026-10-21'
_DEFAULT_MODEL = 'claude-haiku-5-5'
_TIMEOUT_SECONDS = (10, 120)

_SYSTEM_PROMPT = """\
Você escreve para o dono do Curva, uma consultoria online de treino com \
treinador humano. Você recebe os números da semana.

- frase: o que mais importa fazer agora, em até 12 palavras. Fale simples, \
como numa conversa. Não repita quantos treinaram: isso já aparece na tela. \
Não cite prazos nem quantidade de dias.
- mensagens: uma mensagem de WhatsApp para cada grupo, com até 18 palavras, o \
treinador falando em primeira pessoa, sem nome e sem gênero.
  - abre: olhou o treino esta semana e não fez nenhum.
  - nunca: tem o plano e nunca fez um treino.
  - parou: treinava e faz um bom tempo que não treina.
- O aluno nunca pode saber que existe IA, relatório ou acompanhamento. Nas \
mensagens não fale de app, não diga "vi que", "notei" ou "percebi".
- Use só os números recebidos. Português do Brasil.\
"""

_DEFAULT_PHRASE = 'Comece por quem não treinou.'
_DEFAULT_MESSAGES = {
    'abre': 'Oi! Ficou alguma dúvida no treino? Me chama que eu ajudo.',
    'nunca': 'Oi! Bora fazer o primeiro treino esta semana?',
    'parou': 'Oi! Senti sua falta. Tudo bem por aí?',
}

# frase com prazo em dias costuma sair errada: vale a padrão
_DAY_COUNT_RE = re.compile(r'\d+\s*dias?\b', re.IGNORECASE)

# mensagem que denuncia acompanhamento é trocada pela padrão
_GIVEAWAY_RE = re.compile(r'\b(apps?|aplicativo|sistema|relat[oó]rio|vi que|notei|percebi)\b', re.IGNORECASE)

_AI_SCHEMA = {
    'type': 'object',
    'properties': {
        'frase': {'type': 'string'},
        'mensagens': {
            'type': 'object',
            'properties': {key: {'type': 'string'} for key in _DEFAULT_MESSAGES},
            'required': list(_DEFAULT_MESSAGES),
            'additionalProperties': False,
        },
    },
    'required': ['frase', 'mensagens'],
    'additionalProperties': False,
}

# (chave, título, cor) na ordem em que aparecem no e-mail
_GROUPS = (
    ('treinaram', 'Treinaram', '#3ddc97'),
    ('abre', 'Abrem e não treinam', '#ffb020'),
    ('nunca', 'Nunca treinaram', '#ff6b6b'),
    ('parou', 'Pararam', '#ff6b6b'),
    ('quietos', 'Sem treino na semana', '#a4afc2'),
)


# ---------------------------------------------------------------- linhas

# slug com uma destas palavras descreve um treino, não uma pessoa
_NOT_A_NAME = frozenset(
    'treino programa plano hipertrofia forca iniciante intermediario avancado casa box curva'.split()
)


def _words(text: str) -> list[str]:
    return [w for w in re.split(r'[\W\d_]+', text) if w]


def _friendly_name(label: str, slug: str = '') -> str:
    """Nome legível. Não há campo de nome na conta: usa o nome do catálogo,
    depois o slug do plano individual (`maria-souza`) e só então o e-mail."""
    if '@' not in label:
        return label
    words = _words(slug)
    if not words or any(c.isdigit() for c in slug) or _NOT_A_NAME & set(words):
        words = _words(label.split('@', 1)[0])
    return ' '.join(w.capitalize() for w in words[:2]) or label.split('@', 1)[0]


def _count(n: int, singular: str, plural: str) -> str:
    return f'{n} {singular if n == 1 else plural}'


def _slug_by_account(account_ids) -> dict[int, str]:
    from .models import PublicWorkoutSubscription, PublicWorkoutSubscriptionStatus

    slug_by_account = {}
    for account_id, slug in (
        PublicWorkoutSubscription.objects.filter(account_id__in=account_ids)
        .exclude(status=PublicWorkoutSubscriptionStatus.CANCELED).exclude(plan_slug='')
        .values_list('account_id', 'plan_slug')
    ):
        slug_by_account.setdefault(account_id, slug or '')
    return slug_by_account


def _block_by_account(slug_by_account, *, today) -> dict[int, int]:
    """Dias até o fim do bloco, só de quem precisa de treino novo."""
    from .models import PublicWorkoutProgram
    from .periodization import block_position

    payloads = dict(
        PublicWorkoutProgram.objects.filter(is_active=True, slug__in=set(slug_by_account.values()))
        .values_list('slug', 'payload')
    )
    blocks = {}
    for account_id, slug in slug_by_account.items():
        position = block_position(payloads.get(slug), today=today)
        if position is not None and position.days_until_end <= BLOCK_DUE_DAYS:
            blocks[account_id] = position.days_until_end
    return blocks


def _row(student: dict, *, slug: str, days_to_block_end) -> dict:
    keys = {action['key'] for action in student['actions']}
    since = student['days_since_last_workout']
    tags = []

    if student['days_trained']:
        group, detail = 'treinaram', _count(student['days_trained'], 'dia', 'dias')
        if student['records']:
            detail += f" · {_count(student['records'], 'recorde', 'recordes')}"
        if 'too_easy' in keys:
            tags.append('subir carga')
        if keys & {'too_hard', 'volume_drop', 'abandons'}:
            tags.append('rever treino')
    elif 'opens_no_train' in keys:
        group, detail = 'abre', f"abriu {student['opens_without_training']}x"
    elif since is None:
        group, detail = 'nunca', ''
    else:
        group, detail = ('parou' if 'reengage' in keys else 'quietos'), f"há {_count(since, 'dia', 'dias')}"

    return {
        'name': _friendly_name(student['label'], slug), 'group': group, 'detail': detail, 'tags': tags,
        'needs_block': days_to_block_end is not None,
        'whatsapp_url': student['whatsapp_url'],
        'order': (-student['days_trained'], -student['records'], -(since or 0)),
    }


def build_owner_report_facts(*, window_days: int = REPORT_WINDOW_DAYS, today=None) -> tuple[dict, dict]:
    """Retorna (contagens que vão ao agente, linhas por aluno que ficam aqui)."""
    from .coach_analytics import build_coach_analytics

    analytics = build_coach_analytics(window_days=window_days, today=today)
    today = analytics['today']
    slugs = _slug_by_account([s['account_id'] for s in analytics['students']])
    blocks = _block_by_account(slugs, today=today)
    rows = sorted(
        (
            _row(s, slug=slugs.get(s['account_id'], ''), days_to_block_end=blocks.get(s['account_id']))
            for s in analytics['students']
        ),
        key=lambda r: (r['order'], r['name']),
    )
    kpis = {k['key']: k['value'] for k in analytics['kpis']}
    facts = {
        'total': len(rows),
        'grupos': {key: sum(r['group'] == key for r in rows) for key, _, _ in _GROUPS},
        'na_meta': kpis.get('on_target', '0%'),
        'treinos_vencidos_ou_vencendo': len(blocks),
        'alunos_treinando_por_semana': [w['students'] for w in analytics['weekly_trend']],
    }
    return facts, {'rows': rows, 'today': today, 'window_days': analytics['window_days']}


# ---------------------------------------------------------------- agente

def _model() -> str:
    return (getattr(settings, 'CURVA_OWNER_REPORT_MODEL', '') or _DEFAULT_MODEL).strip()


def generate_owner_report_ai(facts: dict) -> dict | None:
    """Frase da semana + mensagens, ou None (nunca levanta exceção)."""
    api_key = os.getenv('ANTHROPIC_API_KEY', '').strip()
    if not api_key or not facts.get('total'):
        logger.info('curva_owner_report_ai_skipped has_key=%s', bool(api_key))
        return None
    try:
        response = requests.post(
            _ANTHROPIC_MESSAGES_URL,
            headers={
                'x-api-key': api_key,
                'anthropic-version': _ANTHROPIC_API_VERSION,
                'content-type': 'application/json',
                **anthropic_workspace_headers(),
            },
            json={
                'model': _model(),
                'max_tokens': 4000,
                'system': _SYSTEM_PROMPT,
                'messages': [{'role': 'user', 'content': json.dumps(facts, ensure_ascii=False)}],
                'output_config': {'effort': 'low', 'format': {'type': 'json_schema', 'schema': _AI_SCHEMA}},
            },
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
        if data.get('stop_reason') != 'end_turn':
            logger.warning('curva_owner_report_ai_failed stop_reason=%s', data.get('stop_reason'))
            return None
        report = json.loads(''.join(b.get('text', '') for b in data['content'] if b.get('type') == 'text'))
        phrase = report['frase'].strip()
        messages = {k: str(report['mensagens'].get(k) or '').strip() for k in _DEFAULT_MESSAGES}
        messages = {k: '' if _GIVEAWAY_RE.search(v) else v for k, v in messages.items()}
    except Exception as exc:
        status = getattr(getattr(exc, 'response', None), 'status_code', '')
        logger.warning('curva_owner_report_ai_failed error_type=%s status=%s', type(exc).__name__, status)
        return None
    if not phrase:
        return None
    if _DAY_COUNT_RE.search(phrase):
        phrase = _DEFAULT_PHRASE
    return {'frase': phrase, 'mensagens': messages, '_model': data.get('model') or _model()}


# ---------------------------------------------------------------- e-mail

def _esc(value) -> str:
    from .notifications import _html_escape

    return _html_escape('' if value is None else value)


def _analytics_url() -> str:
    base = (getattr(settings, 'PUBLIC_WORKOUT_PUBLIC_BASE_URL', '') or '').rstrip('/')
    return f'{base}{reverse("public-workout-coach-analytics")}' if base else ''


def _chat_url(url: str | None, message: str) -> str:
    """O mesmo link wa.me da tela, já com a mensagem do grupo."""
    if not url:
        return ''
    base = url.split('?', 1)[0]
    return f'{base}?text={quote(message)}' if message else base


def _row_html(row: dict, message: str) -> str:
    url = _chat_url(row['whatsapp_url'], message)
    name = _esc(row['name'])
    if url:
        name = f'<a href="{_esc(url)}" style="color:#f3f6fb;text-decoration:underline;text-decoration-color:#00e5ff;">{name}</a>'
    if row['needs_block']:
        name += '<span style="color:#ffb020;">&nbsp;●</span>'
    tags = ''.join(
        f'<div style="font-size:12px;line-height:1.4;color:#ffb020;">{_esc(tag)}</div>' for tag in row['tags']
    )
    return (
        '<tr><td style="padding:9px 0;border-top:1px solid #273044;vertical-align:top;font-size:16px;font-weight:600;color:#f3f6fb;">'
        f'{name}{tags}</td>'
        '<td align="right" style="padding:9px 0 9px 12px;border-top:1px solid #273044;vertical-align:top;font-size:14px;color:#a4afc2;white-space:nowrap;">'
        f'{_esc(row["detail"])}</td></tr>'
    )


def build_owner_report_email(*, facts: dict, local: dict, ai_report: dict | None) -> dict:
    from .notifications import _curva_email_shell

    from_agent = ai_report is not None
    total, trained = facts['total'], facts['grupos']['treinaram']
    due = facts['treinos_vencidos_ou_vencendo']
    date_label = local['today'].strftime('%d/%m')
    phrase = ai_report['frase'] if from_agent else (_DEFAULT_PHRASE if total else 'Nenhum aluno ativo.')
    messages = {
        key: (ai_report or {}).get('mensagens', {}).get(key) or default
        for key, default in _DEFAULT_MESSAGES.items()
    }
    subject = f'Curva · {trained} de {total} treinaram ({date_label})'
    if not from_agent:
        subject += ' · sem agente'
    numbers = (('Treinaram', f'{trained}/{total}'), ('Na meta', facts['na_meta']), ('Treinos a montar', str(due)))

    text = [subject, '', phrase, '', ' · '.join(f'{label} {value}' for label, value in numbers)]
    if due:
        text.append('● = precisa de treino novo')
    sections = []
    for key, title, color in _GROUPS:
        rows = [r for r in local['rows'] if r['group'] == key]
        if not rows:
            continue
        message = messages.get(key, '')
        text += ['', f'{title.upper()} ({len(rows)})']
        if message:
            text.append(f'"{message}"')
        text += [
            ' — '.join(p for p in (r['name'] + (' ●' if r['needs_block'] else ''), r['detail'], ', '.join(r['tags'])) if p)
            for r in rows
        ]
        quote_html = (
            f'<p style="margin:0 0 8px;font-size:13px;line-height:1.5;color:#a4afc2;font-style:italic;">“{_esc(message)}”</p>'
            if message else ''
        )
        sections.append(
            f'<p style="margin:28px 0 8px;font-size:12px;letter-spacing:0.14em;text-transform:uppercase;font-weight:700;color:{color};">'
            f'{_esc(title)} · {len(rows)}</p>{quote_html}'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">'
            f"{''.join(_row_html(r, message) for r in rows)}</table>"
        )

    url = _analytics_url()
    if url:
        text += ['', f'Ver tudo: {url}']
    numbers_html = ''.join(
        '<td width="33%" style="vertical-align:top;">'
        f'<strong style="display:block;font-size:24px;line-height:1.2;color:#f3f6fb;">{_esc(value)}</strong>'
        f'<span style="display:block;font-size:12px;color:#a4afc2;">{_esc(label)}</span></td>'
        for label, value in numbers
    )
    card_html = (
        f'<p style="margin:0 0 8px;font-size:12px;letter-spacing:0.18em;text-transform:uppercase;color:#00e5ff;">Semana de {date_label}</p>'
        f'<h1 class="h1" style="margin:0 0 22px;font-size:24px;line-height:1.3;color:#f3f6fb;">{_esc(phrase)}</h1>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0"><tr>{numbers_html}</tr></table>'
        + ('<p style="margin:14px 0 0;font-size:12px;color:#a4afc2;"><span style="color:#ffb020;">●</span> precisa de treino novo</p>' if due else '')
        + f"{''.join(sections)}"
        + (f'<p style="margin:28px 0 0;"><a href="{_esc(url)}" style="color:#00e5ff;font-weight:700;text-decoration:none;">Ver tudo →</a></p>' if url else '')
    )
    html = _curva_email_shell(
        title=subject,
        preheader=phrase[:140],
        card_html=card_html,
        footer_text=(
            'Toque no nome para chamar no WhatsApp. Só a equipe recebe este e-mail.'
            if any(r['whatsapp_url'] for r in local['rows'])
            else 'Nenhum aluno tem WhatsApp cadastrado. Só a equipe recebe este e-mail.'
        ),
    )
    return {'subject': subject, 'text': '\n'.join(text), 'html': html, 'from_agent': from_agent}


def owner_report_recipients() -> list[str]:
    return [e.strip() for e in getattr(settings, 'CURVA_OWNER_REPORT_EMAILS', []) if e and e.strip()]


def send_owner_report(*, window_days: int = REPORT_WINDOW_DAYS, recipients=None, use_ai: bool = True,
                      dry_run: bool = False) -> dict:
    """Monta e envia o relatório. Falha de um destinatário não derruba os outros."""
    from signup.email_sender import send_html_email

    facts, local = build_owner_report_facts(window_days=window_days)
    ai_report = generate_owner_report_ai(facts) if use_ai else None
    email = build_owner_report_email(facts=facts, local=local, ai_report=ai_report)
    recipients = list(recipients) if recipients else owner_report_recipients()
    result = {'email': email, 'sent': {}, 'students': facts['total']}
    if dry_run:
        return result
    for to_email in recipients:
        try:
            send_html_email(subject=email['subject'], text_body=email['text'], html_body=email['html'], to_email=to_email)
            result['sent'][to_email] = 'sent'
        except Exception as exc:
            logger.error('curva_owner_report_send_failed error_type=%s', type(exc).__name__)
            result['sent'][to_email] = 'error'
    logger.info(
        'curva_owner_report_sent from_agent=%s students=%s ok=%s',
        email['from_agent'], facts['total'], sum(v == 'sent' for v in result['sent'].values()),
    )
    return result


__all__ = [
    'build_owner_report_email', 'build_owner_report_facts', 'generate_owner_report_ai',
    'owner_report_recipients', 'send_owner_report',
]
