"""
ARQUIVO: relatório semanal do dono do Curva -- o agente lê as métricas da
tela de analytics (coach_analytics.py) e manda por e-mail as decisões da
semana e a visão dele sobre a operação.

POR QUE ELE EXISTE:
- A tela de analytics já centraliza adesão, uso do app, execução, carga e
  fim de bloco, mas só ajuda quem abre a tela. Este módulo leva a leitura
  até o e-mail do dono, uma vez por semana, já priorizada.

O QUE ESTE ARQUIVO FAZ:
1. monta os FATOS a partir de build_coach_analytics + posição do bloco de
   cada aluno (periodization.block_position).
2. pseudonimiza: o agente só vê códigos (A01, A02...), plano e números --
   nunca nome, e-mail ou WhatsApp. O código volta a virar nome só aqui,
   na hora de montar o e-mail.
3. chama o Claude (structured output) e recebe visão + decisões.
4. sem chave, erro, recusa ou JSON inválido: cai no relatório
   determinístico (as decisões da própria tela). O e-mail sempre sai.

PONTOS CRÍTICOS:
- O relatório vai SÓ para a equipe (CURVA_OWNER_REPORT_EMAILS). O aluno
  nunca pode saber que existe IA: o prompt proíbe qualquer menção a
  agente/automação nas mensagens sugeridas para o aluno, e nada daqui é
  exibido para o aluno.
- HTTP cru via `requests` (mesma convenção de weekly_review_ai.py:
  sem dependência nova só para isto).
- Nunca levanta exceção por causa da IA.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import date
from decimal import Decimal

import requests
from django.conf import settings
from django.urls import reverse
from shared_support.anthropic_headers import anthropic_workspace_headers

logger = logging.getLogger(__name__)

REPORT_WINDOW_DAYS = 7
BLOCK_FACT_DAYS = 14  # bloco que acaba em até 14 dias (ou já repetindo) entra nos fatos

_ANTHROPIC_MESSAGES_URL = 'https://api.anthropic.com/v1/messages'
_ANTHROPIC_API_VERSION = '2026-10-21'
_ANTHROPIC_FALLBACK_BETA = 'server-side-fallback-2026-07-01'
_DEFAULT_MODEL = 'claude-opus-5-5'
_TIMEOUT_SECONDS = (10, 300)  # roda em timer semanal, ninguém esperando na tela
_CODE_RE = re.compile(r'\bA\d{2,3}\b')

_SYSTEM_PROMPT = """\
Você é o analista de operação do Curva, uma consultoria online de treino e \
nutrição com treinador humano. Toda semana você lê as métricas dos alunos e \
escreve para o dono do negócio o que ele precisa decidir.

Regras:
- Use SÓ os números recebidos. Nunca invente dado, aluno ou tendência.
- Alunos aparecem como códigos (A01, A02...). Cite sempre pelo código.
- Priorize pelo impacto: aluno que vai cancelar ou travar vem antes de \
ajuste fino. Fim de bloco (bloco acabando ou repetindo sem versão nova) é \
trabalho do treinador: montar a próxima versão antes de o aluno perceber.
- Cada decisão é uma ação concreta que alguém da equipe faz nesta semana, \
com o porquê em números.
- O aluno NUNCA pode saber que existe IA, agente, análise automática ou \
relatório. Toda mensagem sugerida para o aluno é escrita como o treinador \
falando, em primeira pessoa, curta, natural, de WhatsApp. Sem citar \
"dados", "sistema", "relatório" ou "app detectou".
- Sem diagnóstico médico. Dor ou lesão vira "perguntar e encaminhar".
- Português do Brasil, direto, sem jargão de consultoria e sem elogio vazio.
- Se a semana tem poucos dados, diga isso na visão em vez de forçar conclusão.\
"""

_REPORT_SCHEMA = {
    'type': 'object',
    'properties': {
        'visao': {
            'type': 'string',
            'description': '3 a 5 frases: como a operação está nesta semana e o que mais importa.',
        },
        'decisoes': {
            'type': 'array',
            'description': 'Até 6 decisões, da mais importante para a menos importante.',
            'items': {
                'type': 'object',
                'properties': {
                    'prioridade': {'type': 'string', 'enum': ['alta', 'media', 'baixa']},
                    'titulo': {'type': 'string'},
                    'acao': {'type': 'string', 'description': 'O que fazer, quem faz, até quando.'},
                    'porque': {'type': 'string', 'description': 'Os números que justificam.'},
                    'alunos': {'type': 'array', 'items': {'type': 'string'}},
                    'mensagem_sugerida': {
                        'type': 'string',
                        'description': 'Mensagem do treinador para o aluno, ou vazio se não se aplica.',
                    },
                },
                'required': ['prioridade', 'titulo', 'acao', 'porque', 'alunos', 'mensagem_sugerida'],
                'additionalProperties': False,
            },
        },
        'funcionando': {'type': 'array', 'items': {'type': 'string'}},
        'observar': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['visao', 'decisoes', 'funcionando', 'observar'],
    'additionalProperties': False,
}

_PRIORITY_LABELS = {'alta': 'Alta', 'media': 'Média', 'baixa': 'Baixa'}
_PRIORITY_COLORS = {'alta': '#ff6b6b', 'media': '#ffb020', 'baixa': '#a4afc2'}


# ---------------------------------------------------------------- fatos

def _plain(value):
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


def _block_by_account(account_ids, *, today) -> dict[int, dict]:
    from .models import PublicWorkoutProgram, PublicWorkoutSubscription, PublicWorkoutSubscriptionStatus
    from .periodization import block_position

    slug_by_account = {}
    for account_id, slug in (
        PublicWorkoutSubscription.objects.filter(account_id__in=account_ids)
        .exclude(status=PublicWorkoutSubscriptionStatus.CANCELED).exclude(plan_slug='')
        .values_list('account_id', 'plan_slug')
    ):
        slug_by_account.setdefault(account_id, slug)
    payloads = dict(
        PublicWorkoutProgram.objects.filter(is_active=True, slug__in=set(slug_by_account.values()))
        .values_list('slug', 'payload')
    )
    blocks = {}
    for account_id, slug in slug_by_account.items():
        position = block_position(payloads.get(slug), today=today)
        if position is None:
            continue
        blocks[account_id] = {
            'semana': position.week, 'semanas_no_bloco': position.total,
            'dias_para_fim_da_primeira_volta': position.days_until_end,
            'repetindo_sem_versao_nova': position.days_until_end <= 0,
        }
    return blocks


def build_owner_report_facts(*, window_days: int = REPORT_WINDOW_DAYS, today=None) -> tuple[dict, dict]:
    """Retorna (fatos pseudonimizados para o agente, contexto local).

    O contexto local guarda o mapa código -> aluno (nome, WhatsApp) e as
    decisões determinísticas da tela; ele NUNCA sai do servidor."""
    from .coach_analytics import build_coach_analytics

    analytics = build_coach_analytics(window_days=window_days, today=today)
    today = analytics['today']
    code_by_account = {}
    people = {}
    for index, student in enumerate(analytics['students'], start=1):
        code = f'A{index:02d}'
        code_by_account[student['account_id']] = code
        people[code] = {'label': student['label'], 'whatsapp_url': student['whatsapp_url']}
    blocks = _block_by_account(list(code_by_account), today=today)

    students = []
    for student in analytics['students']:
        row = {
            'aluno': code_by_account[student['account_id']],
            'plano': student['tier'],
            'dias_treinados': student['days_trained'],
            'dias_treinados_periodo_anterior': student['days_trained_previous'],
            'dias_por_semana': student['days_per_week'],
            'dias_sem_treinar': student['days_since_last_workout'],
            'aberturas_do_treino': student['opens'],
            'dias_que_abriu_sem_treinar': student['opens_without_training'],
            'sessoes_iniciadas': student['sessions_started'],
            'sessoes_concluidas': student['sessions_completed'],
            'sessoes_largadas': student['sessions_abandoned'],
            'series_puladas_percent': student['skipped_percent'],
            'rir_medio': _plain(student['avg_rir']),
            'series_com_rir': student['rir_sample'],
            'volume_kg': student['volume_kg'],
            'volume_vs_periodo_anterior_percent': student['volume_delta_percent'],
            'recordes': student['records'],
            'lembrete_no_celular': student['push_enabled'],
            'sinais': [f"{action['title']}: {action['reason']}" for action in student['actions']],
        }
        block = blocks.get(student['account_id'])
        if block and block['dias_para_fim_da_primeira_volta'] <= BLOCK_FACT_DAYS:
            row['bloco'] = block
        students.append(row)

    evolution = analytics['load_evolution']
    facts = {
        'hoje': today.isoformat(),
        'janela_dias': analytics['window_days'],
        'total_alunos': len(students),
        'kpis': [
            {'nome': k['label'], 'valor': k['value'], 'explica': k['hint'], 'variacao_percent': k['delta']}
            for k in analytics['kpis']
        ],
        'tendencia_semanal': [
            {'semana': w['label'], 'alunos_treinando': w['students'], 'dias_de_treino': w['training_days'],
             'aberturas': w['opens']}
            for w in analytics['weekly_trend']
        ],
        'melhor_horario': analytics['time_heatmap']['best_slot'],
        'dispositivos': [{'tipo': d['label'], 'percent': d['percent']} for d in analytics['device_split']],
        'exercicios': [
            {'exercicio': e['label'], 'alunos': e['students'], 'subindo': e['improving'], 'plato': e['plateau'],
             'caindo': e['declining'], 'variacao_media_percent': e['avg_delta_percent'], 'travado': e['is_stalled']}
            for e in evolution['exercises']
        ],
        'maiores_ganhos': [
            {'aluno': code_by_account.get(g['account_id']), 'exercicio': g['label'],
             'de_kg': g['baseline_kg'], 'para_kg': g['current_kg'], 'variacao_percent': g['delta_percent']}
            for g in evolution['top_gains']
        ],
        'alunos': students,
    }
    local = {
        'people': people,
        'code_by_account': code_by_account,
        'decisions': analytics['decisions'],
        'blocks': {code_by_account[a]: b for a, b in blocks.items() if b['dias_para_fim_da_primeira_volta'] <= 7},
        'kpis': analytics['kpis'],
        'today': today,
        'window_days': analytics['window_days'],
    }
    return facts, local


# ---------------------------------------------------------------- agente

def _model() -> str:
    return (getattr(settings, 'CURVA_OWNER_REPORT_MODEL', '') or _DEFAULT_MODEL).strip()


def generate_owner_report_ai(facts: dict) -> dict | None:
    """Visão + decisões do agente, ou None (nunca levanta exceção)."""
    api_key = os.getenv('ANTHROPIC_API_KEY', '').strip()
    if not api_key:
        logger.info('curva_owner_report_ai_skipped reason=no_api_key')
        return None
    if not facts.get('alunos'):
        logger.info('curva_owner_report_ai_skipped reason=no_students')
        return None

    user_message = (
        'Métricas do Curva desta semana (JSON). Escreva o relatório para o dono.\n\n'
        + json.dumps(facts, ensure_ascii=False, default=_plain)
    )
    try:
        response = requests.post(
            _ANTHROPIC_MESSAGES_URL,
            headers={
                'x-api-key': api_key,
                'anthropic-version': _ANTHROPIC_API_VERSION,
                'anthropic-beta': _ANTHROPIC_FALLBACK_BETA,
                'content-type': 'application/json',
                **anthropic_workspace_headers(),
            },
            json={
                'model': _model(),
                'max_tokens': 16000,
                'system': _SYSTEM_PROMPT,
                'messages': [{'role': 'user', 'content': user_message}],
                'output_config': {
                    'effort': 'high',
                    'format': {'type': 'json_schema', 'schema': _REPORT_SCHEMA},
                },
                'fallbacks': 'default',
            },
            timeout=_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        status = getattr(getattr(exc, 'response', None), 'status_code', '')
        logger.warning('curva_owner_report_ai_failed error_type=%s status=%s', type(exc).__name__, status)
        return None

    if data.get('stop_reason') in ('refusal', 'max_tokens'):
        logger.warning('curva_owner_report_ai_failed stop_reason=%s', data.get('stop_reason'))
        return None
    text = ''.join(b.get('text', '') for b in data.get('content', []) if b.get('type') == 'text').strip()
    try:
        report = json.loads(text)
    except ValueError:
        logger.warning('curva_owner_report_ai_failed error_type=invalid_json')
        return None
    if not isinstance(report, dict) or not isinstance(report.get('decisoes'), list):
        logger.warning('curva_owner_report_ai_failed error_type=unexpected_shape')
        return None
    report['_model'] = data.get('model') or _model()
    return report


# ---------------------------------------------------------------- e-mail

def _esc(value) -> str:
    from .notifications import _html_escape

    return _html_escape('' if value is None else value)


def _names(text: str, people: dict) -> str:
    return _CODE_RE.sub(lambda m: people.get(m.group(0), {}).get('label', m.group(0)), text or '')


def _analytics_url() -> str:
    base = (getattr(settings, 'PUBLIC_WORKOUT_PUBLIC_BASE_URL', '') or '').rstrip('/')
    return f'{base}{reverse("public-workout-coach-analytics")}' if base else ''


def _deterministic_decisions(local: dict) -> list[dict]:
    """Mesmas decisões da tela de analytics, no formato do agente."""
    decisions = []
    if local['blocks']:
        decisions.append({
            'prioridade': 'alta', 'titulo': 'Bloco pede versão nova',
            'acao': 'Montar e publicar a próxima versão do treino antes do fim do bloco.',
            'porque': '; '.join(
                f"{code}: {'repetindo há ' + str(-b['dias_para_fim_da_primeira_volta']) + ' dia(s)' if b['repetindo_sem_versao_nova'] else 'acaba em ' + str(b['dias_para_fim_da_primeira_volta']) + ' dia(s)'}"
                for code, b in local['blocks'].items()
            ),
            'alunos': list(local['blocks']), 'mensagem_sugerida': '',
        })
    tone_priority = {'act': 'alta', 'adjust': 'media', 'celebrate': 'baixa', 'nudge': 'baixa'}
    for group in local['decisions']:
        codes = [local['code_by_account'][s['account_id']] for s in group['students']]
        decisions.append({
            'prioridade': tone_priority.get(group['tone'], 'baixa'), 'titulo': group['title'],
            'acao': group['cta'],
            'porque': '; '.join(f"{local['code_by_account'][s['account_id']]}: {s['reason']}" for s in group['students']),
            'alunos': codes, 'mensagem_sugerida': '',
        })
    return decisions


def build_owner_report_email(*, facts: dict, local: dict, ai_report: dict | None) -> dict:
    from .notifications import _curva_email_shell

    people = local['people']
    from_agent = ai_report is not None
    report = ai_report or {
        'visao': 'O agente não respondeu nesta rodada. Abaixo vão as decisões da tela de analytics, sem leitura extra.',
        'decisoes': _deterministic_decisions(local),
        'funcionando': [], 'observar': [],
    }
    today = local['today']
    subject = f"Curva · decisões da semana ({today.strftime('%d/%m')})"
    if not from_agent:
        subject += ' · sem leitura do agente'

    text_lines = [subject, '', 'VISÃO', _names(report['visao'], people), '', 'DECISÕES']
    cards = []
    for index, decision in enumerate(report['decisoes'], start=1):
        priority = decision.get('prioridade', 'baixa')
        students = [people.get(code, {}).get('label', code) for code in decision.get('alunos', []) if code]
        whatsapp_links = [
            (people[code]['label'], people[code]['whatsapp_url'])
            for code in decision.get('alunos', []) if people.get(code, {}).get('whatsapp_url')
        ]
        message = _names(decision.get('mensagem_sugerida', ''), people)
        text_lines += [
            f"{index}. [{_PRIORITY_LABELS.get(priority, priority)}] {_names(decision['titulo'], people)}",
            f"   Ação: {_names(decision['acao'], people)}",
            f"   Por quê: {_names(decision['porque'], people)}",
        ]
        if students:
            text_lines.append(f"   Alunos: {', '.join(students)}")
        if message:
            text_lines.append(f'   Mensagem sugerida: "{message}"')
        links_html = ' · '.join(
            f'<a href="{_esc(url)}" style="color:#00e5ff;text-decoration:none;">{_esc(label)}</a>'
            for label, url in whatsapp_links
        )
        cards.append(f"""\
              <div style="margin:0 0 18px;padding:18px 18px 16px;border:1px solid #273044;border-radius:14px;background:#0d1322;">
                <p style="margin:0 0 6px;font-size:11px;letter-spacing:0.14em;text-transform:uppercase;color:{_PRIORITY_COLORS.get(priority, '#a4afc2')};font-weight:700;">Prioridade {_esc(_PRIORITY_LABELS.get(priority, priority))}</p>
                <p style="margin:0 0 8px;font-size:17px;font-weight:700;color:#f3f6fb;">{_esc(_names(decision['titulo'], people))}</p>
                <p style="margin:0 0 6px;font-size:14px;line-height:1.5;color:#f3f6fb;">{_esc(_names(decision['acao'], people))}</p>
                <p style="margin:0 0 6px;font-size:13px;line-height:1.5;color:#a4afc2;">{_esc(_names(decision['porque'], people))}</p>
                {f'<p style="margin:0 0 6px;font-size:13px;color:#a4afc2;">Alunos: {_esc(", ".join(students))}</p>' if students else ''}
                {f'<p style="margin:8px 0 6px;padding:10px 12px;border-left:3px solid #00e5ff;font-size:13px;line-height:1.5;color:#f3f6fb;">“{_esc(message)}”</p>' if message else ''}
                {f'<p style="margin:6px 0 0;font-size:13px;">WhatsApp: {links_html}</p>' if links_html else ''}
              </div>""")

    def _list_html(title, items):
        if not items:
            return ''
        lis = ''.join(f'<li style="margin:0 0 6px;">{_esc(_names(i, people))}</li>' for i in items)
        return (f'<p style="margin:22px 0 8px;font-size:12px;letter-spacing:0.16em;text-transform:uppercase;color:#a4afc2;">{_esc(title)}</p>'
                f'<ul style="margin:0;padding-left:18px;font-size:14px;line-height:1.5;color:#f3f6fb;">{lis}</ul>')

    for title, key in (('O QUE ESTÁ FUNCIONANDO', 'funcionando'), ('O QUE OBSERVAR', 'observar')):
        if report.get(key):
            text_lines += ['', title] + [f'- {_names(i, people)}' for i in report[key]]

    kpis_html = ''.join(
        f'<td style="padding:8px 10px 8px 0;vertical-align:top;"><span style="display:block;font-size:11px;color:#a4afc2;">{_esc(k["label"])}</span>'
        f'<strong style="font-size:18px;color:#f3f6fb;">{_esc(k["value"])}</strong></td>'
        for k in local['kpis'][:4]
    )
    url = _analytics_url()
    if url:
        text_lines += ['', f'Analytics completo: {url}']
    origin = f"Leitura do agente ({_esc(report.get('_model', ''))})" if from_agent else 'Decisões da tela de analytics'
    card_html = f"""\
              <p style="margin:0 0 8px;font-size:12px;letter-spacing:0.18em;text-transform:uppercase;color:#00e5ff;">Relatório da semana · últimos {local['window_days']} dias</p>
              <h1 class="h1" style="margin:0 0 16px;font-size:28px;line-height:1.15;color:#f3f6fb;">Decisões da semana</h1>
              <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="margin:0 0 18px;"><tr>{kpis_html}</tr></table>
              <p style="margin:0 0 22px;font-size:15px;line-height:1.6;color:#f3f6fb;">{_esc(_names(report['visao'], people))}</p>
{''.join(cards) or '<p style="color:#a4afc2;">Nenhuma decisão pendente nesta semana.</p>'}
              {_list_html('O que está funcionando', report.get('funcionando'))}
              {_list_html('O que observar', report.get('observar'))}
              {f'<p style="margin:26px 0 0;"><a href="{_esc(url)}" style="color:#00e5ff;font-weight:700;text-decoration:none;">Abrir o analytics completo →</a></p>' if url else ''}"""
    html = _curva_email_shell(
        title=subject,
        preheader=_names(report['visao'], people)[:140],
        card_html=card_html,
        footer_text=f'{origin}. Só a equipe recebe este e-mail; nada dele aparece para o aluno.',
    )
    return {'subject': subject, 'text': '\n'.join(text_lines), 'html': html, 'from_agent': from_agent}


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
    result = {'email': email, 'sent': {}, 'students': facts['total_alunos']}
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
        email['from_agent'], facts['total_alunos'], sum(v == 'sent' for v in result['sent'].values()),
    )
    return result


__all__ = [
    'build_owner_report_email', 'build_owner_report_facts', 'generate_owner_report_ai',
    'owner_report_recipients', 'send_owner_report',
]
