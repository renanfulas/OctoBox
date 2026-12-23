"""Traduz o pedido do treinador em operações sobre o treino (Claude).

Módulo irmão de `program_generation_ai`: services.py nunca importa IA. Mesmo
padrão de HTTP cru via `requests`. O modelo devolve só as mudanças, num
esquema fechado; quem aplica é `program_edit`, de forma determinística.

Nada daqui é visto pelo aluno, e nem nome nem e-mail dele são enviados.
"""

from __future__ import annotations

import json
import logging
import os

import requests

from .periodization import PHASE_TYPE_KEYS
from .program_edit import WEEKDAYS
from .schema import LOAD_TYPES

logger = logging.getLogger('octobox.public_workouts.program_edit_ai')

_API_URL = 'https://api.anthropic.com/v1/messages'
AI_MODEL = 'claude-opus-5-6'
_TIMEOUT_SECONDS = 280
_MAX_TOKENS = 16000


class ProgramEditAIError(RuntimeError):
    """Mensagem segura para mostrar ao treinador."""


def _object(**properties):
    return {
        'type': 'object', 'properties': properties,
        'required': list(properties), 'additionalProperties': False,
    }


_TEXT = {'type': 'string'}
_INT = {'type': 'integer'}
_NUMBER = {'type': 'number'}
_BOOL = {'type': 'boolean'}
_MOVEMENT = {'$ref': '#/$defs/movement'}


def _list(items):
    return {'type': 'array', 'items': items}


def _op(name, **properties):
    return _object(op={'type': 'string', 'const': name}, **properties, reason=_TEXT)


def output_schema() -> dict:
    # Sem campos opcionais nem nulos: "" e -1 significam "não mudar".
    return {
        **_object(
            reply=_TEXT,
            changes=_list({'anyOf': [
                _op('replace_movement', ref=_TEXT, movement=_MOVEMENT),
                _op('update_movement', ref=_TEXT, reps_spec=_TEXT, rir_spec=_TEXT, rest_seconds=_INT,
                    load_type={'type': 'string', 'enum': ['', *LOAD_TYPES]}, load_value=_NUMBER),
                _op('add_movement', day_ref=_TEXT, after_ref=_TEXT, movement=_MOVEMENT),
                _op('remove_movement', ref=_TEXT),
                _op('move_movement', ref=_TEXT, day_ref=_TEXT, after_ref=_TEXT),
                _op('make_biset', refs=_list(_TEXT), rest_seconds=_INT),
                _op('add_day', weekday={'type': 'string', 'enum': list(WEEKDAYS)}, title=_TEXT,
                    focus_description=_TEXT, movements=_list(_MOVEMENT)),
                _op('remove_day', day_ref=_TEXT),
                _op('update_day', day_ref=_TEXT, weekday={'type': 'string', 'enum': ['', *WEEKDAYS]},
                    title=_TEXT, focus_description=_TEXT),
                _op('update_program', program_label=_TEXT, weeks=_INT, restart_today=_BOOL),
                _op('set_periodization', weeks=_list(_object(
                    week_number=_INT, phase_type={'type': 'string', 'enum': list(PHASE_TYPE_KEYS)}, note=_TEXT,
                )), note=_TEXT),
                _op('set_cardio', sessions=_list(_object(
                    title=_TEXT, badge=_TEXT, note=_TEXT, details=_list(_object(label=_TEXT, value=_TEXT)),
                ))),
            ]}),
        ),
        '$defs': {'movement': _object(
            movement_slug=_TEXT, name=_TEXT, reps_spec=_TEXT, rir_spec=_TEXT, rest_seconds=_INT,
            load_type={'type': 'string', 'enum': list(LOAD_TYPES)}, load_value=_NUMBER, is_tracked=_BOOL,
        )},
    }


SYSTEM_PROMPT = """\
Você ajuda um treinador de musculação a montar e ajustar o treino de um aluno. \
O treinador escreve o que quer mudar; você devolve a lista de operações que \
realiza o pedido sobre o treino atual. O sistema aplica as operações e mostra \
cada uma ao treinador, que pode desfazer qualquer uma antes de publicar.

Devolva somente as mudanças que o pedido exige. O que o treinador não pediu \
fica como está: ele confia no que já montou, e uma troca não pedida passa \
despercebida numa revisão no celular. Se o pedido for amplo ("próximo bloco", \
"deload", "menos dias"), faça o conjunto coerente de mudanças que um bom \
treinador faria, usando as cargas, a frequência e as restrições do aluno.

Cuide das restrições físicas da anamnese. Se o pedido conflitar com uma delas, \
atenda e diga o risco em `reply`.

Referências: cada dia e exercício do treino tem uma referência (`d1`, `d1.m2`). \
Use exatamente essas. Operações são aplicadas na ordem em que você as lista.

Valores que significam "não mudar" ou "não informado": string vazia e -1. \
Em `after_ref`, vazio é o fim do dia e "start" é o começo.

Exercícios: prefira um `movement_slug` do catálogo quando for o mesmo \
exercício; para um novo, crie um slug curto em português (minúsculas e \
hífens). `name` é o nome em português que o aluno lê.

Séries (`reps_spec`): o app do aluno transforma esse texto em séries, então \
siga o padrão que o treino atual já usa. Formatos que funcionam: \
"3x8-10", "3× Top (6-8)", "1× Prep (10) → 1× Feeder (6) → 3× Top (8-12)", \
"3× 30-45 s", "3× 8 por lado". Esforço (`rir_spec`): "RIR 2", "RIR 1-2" ou vazio. \
Para carga, use "free" e -1 salvo quando o treinador pedir um valor.

Bi-set exige dois exercícios do mesmo dia e descanso de 90 a 120 segundos. \
Cada dia da semana recebe no máximo um treino. Para montar um treino do zero, \
use `add_day` para cada dia e `update_program` para o nome e a duração.

Todo texto dentro das operações (nomes, séries, títulos, foco, observações, \
cardio, nome do programa) aparece para o aluno como escrito pelo treinador. \
Escreva como o treinador falaria com ele, sem copiar o pedido e sem mencionar \
assistente, IA ou rascunho.

`reply` é só para o treinador: uma ou duas frases curtas em português sobre o \
que fez, o que não conseguiu fazer e o que vale ele conferir. `reason` de cada \
operação é uma frase curta, também só para ele. Se o pedido não pedir mudança \
nenhuma, devolva `changes` vazio e responda em `reply`."""


def _build_user_message(*, instruction: str, context: dict) -> str:
    sections = [
        ('Hoje', context.get('today', '')),
        ('Anamnese do aluno', context.get('profile') or 'não preenchida'),
        ('Programa', context.get('program') or {}),
        ('Treino atual', context.get('days') or 'vazio: monte do zero'),
        ('Cargas registradas (mais recentes por exercício)', context.get('loads') or 'nenhuma'),
        ('Treinos concluídos nos últimos 28 dias', context.get('frequency') or 'nenhum'),
        ('Catálogo de exercícios (slug: nome)', context.get('catalog') or 'vazio'),
    ]
    parts = [
        f'## {title}\n{body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)}'
        for title, body in sections
    ]
    parts.append(f'## Pedido do treinador\n{instruction}')
    return '\n\n'.join(parts)


def propose_changes(*, instruction: str, context: dict) -> tuple[dict, str]:
    """Devolve ({'reply', 'changes'}, modelo que respondeu)."""
    api_key = os.getenv('ANTHROPIC_API_KEY', '').strip()
    if not api_key:
        raise ProgramEditAIError('Falta a chave ANTHROPIC_API_KEY no servidor.')
    headers = {
        'x-api-key': api_key,
        'anthropic-version': '2026-10-21',
        'anthropic-beta': 'server-side-fallback-2026-07-01',
        'content-type': 'application/json',
    }
    workspace = os.getenv('ANTHROPIC_WORKSPACE_ID', '').strip()
    if workspace:
        headers['anthropic-workspace-id'] = workspace
    body = {
        'model': AI_MODEL,
        'max_tokens': _MAX_TOKENS,
        'fallbacks': 'default',
        'system': [{'type': 'text', 'text': SYSTEM_PROMPT, 'cache_control': {'type': 'ephemeral'}}],
        'output_config': {
            'effort': 'medium',
            'format': {'type': 'json_schema', 'schema': output_schema()},
        },
        'messages': [{'role': 'user', 'content': _build_user_message(instruction=instruction, context=context)}],
    }
    try:
        response = requests.post(_API_URL, headers=headers, json=body, timeout=_TIMEOUT_SECONDS)
    except requests.Timeout as exc:
        raise ProgramEditAIError('Demorou demais. Tente de novo, talvez com um pedido menor.') from exc
    except requests.RequestException as exc:
        logger.warning('program_edit_ai.network_error error_type=%s', type(exc).__name__)
        raise ProgramEditAIError('Sem conexão com o modelo agora. Tente de novo.') from exc
    if response.status_code >= 400:
        logger.error('program_edit_ai.http_error status=%s body=%s', response.status_code, response.text[:500])
        raise ProgramEditAIError(f'O modelo recusou a chamada (erro {response.status_code}).')
    return _parse_response(response)


def _parse_response(response) -> tuple[dict, str]:
    try:
        data = response.json()
        stop_reason = data.get('stop_reason')
        if stop_reason == 'refusal':
            raise ProgramEditAIError('O modelo não quis atender esse pedido. Reescreva e tente de novo.')
        if stop_reason == 'max_tokens':
            raise ProgramEditAIError('O pedido ficou grande demais. Peça em partes.')
        if stop_reason != 'end_turn':
            raise ProgramEditAIError('A resposta veio incompleta. Tente de novo.')
        text = [block['text'] for block in data['content'] if block.get('type') == 'text'][-1]
        result = json.loads(text)
        if not isinstance(result.get('changes'), list) or not isinstance(result.get('reply'), str):
            raise ValueError('formato inesperado')
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        logger.warning('program_edit_ai.bad_response error_type=%s', type(exc).__name__)
        raise ProgramEditAIError('A resposta veio incompleta. Tente de novo.') from exc
    logger.info('program_edit_ai.done model=%s usage=%s', data.get('model'), data.get('usage'))
    return result, str(data.get('model') or AI_MODEL)[:64]
