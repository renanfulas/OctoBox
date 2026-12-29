"""
ARQUIVO: leitura de uma linha de exercício do treino colado.

POR QUE ELE EXISTE:
- transforma "Back squat 5x5 @75%" em exercício, séries, repetições e carga, com o
  mesmo formato para a colagem da semana e para a correção de uma linha.

O QUE ESTE ARQUIVO FAZ:
1. carrega o dicionário de movimentos e resolve o nome escrito.
2. separa séries, repetições, carga e observação da linha.

PONTOS CRITICOS:
- não corrige em silêncio: nome que não casa com segurança fica sem slug e vira
  pergunta na conferência.
- `movement_label_raw` é o texto que o aluno lê; só perde a observação, que vai para `notes`.
- a organização em dias e blocos fica em `wod_week_reader.py`.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from operations.services.wod_movement_matching import is_only_filler, match_movement, normalize_token


def _as_float(raw_value: str) -> float:
    return float(raw_value.replace(',', '.'))


def _wod_movement_dictionary_path() -> Path:
    return Path(__file__).resolve().parents[2] / 'docs' / 'reference' / 'wod-movement-dictionary.md'


@lru_cache(maxsize=8)
def _load_wod_movement_dictionary_cached(dictionary_path_value: str, modified_at_ns: int) -> tuple[tuple[str, tuple[str, ...]], ...]:
    dictionary_path = Path(dictionary_path_value)
    entries: list[tuple[str, tuple[str, ...]]] = []
    for line in dictionary_path.read_text(encoding='utf-8').splitlines():
        if not line.startswith('| `'):
            continue
        parts = [part.strip() for part in line.strip().strip('|').split('|')]
        if len(parts) != 2:
            continue
        slug = parts[0].strip('` ')
        if slug == 'slug' or not re.fullmatch(r'[a-z][a-z0-9_]*', slug):
            continue
        aliases = [alias.strip() for alias in parts[1].split(',') if alias.strip()]
        normalized_aliases = sorted({normalize_token(slug), *(normalize_token(alias) for alias in aliases)}, key=len, reverse=True)
        entries.append((slug, tuple(normalized_aliases)))
    return tuple(entries)


def load_wod_movement_dictionary() -> list[tuple[str, tuple[str, ...]]]:
    dictionary_path = _wod_movement_dictionary_path()
    modified_at_ns = dictionary_path.stat().st_mtime_ns
    return list(_load_wod_movement_dictionary_cached(str(dictionary_path), modified_at_ns))


def _build_day(weekday: int, weekday_label: str) -> dict:
    return {
        'weekday': weekday,
        'weekday_label': weekday_label,
        'blocks': [],
    }


def _build_block(kind: str, sort_order: int) -> dict:
    return {
        'kind': kind,
        'title': None,
        'notes': None,
        'timecap_min': None,
        'rounds': None,
        'interval_seconds': None,
        'score_type': None,
        'format_spec': None,
        'movements': [],
        'sort_order': sort_order,
    }


def resolve_movement_slug(name_fragment: str, *, exact_only: bool = False) -> str | None:
    """Exercício do dicionário para o texto, com ou sem quantidade e carga em volta."""
    text = (name_fragment or '').strip()
    if not text:
        return None
    entries = load_wod_movement_dictionary()
    return match_movement(text, entries, exact_only=exact_only)


# --- Linha de exercício -----------------------------------------------------

_REST_LINE_RE = re.compile(
    r'(?:\d+\s*(?:minutos?|mins?|m|segundos?|seg|s)?\s*)?(?:de\s+)?(?:rest|descanso|descansar|descanse)'
    r'(?:\s*(?:de\s+)?\d+\s*(?:minutos?|mins?|m|segundos?|seg|s)?)?'
    r'(?:\s+(?:entre|between)\s+(?:os\s+|as\s+)?(?:rounds?|series|sets?))?'
)
_UNIT = r"(?:\s?(?:minutos|minuto|mins|min|metros|metro|milhas|milha|miles|mile|km|m|calorias|caloria|cals|cal|segundos|seg|sec)\b|s\b|['’\"”](?=\s|$))"
_REPS = r'\d+(?:[.,]\d+)?(?:\s*(?:a|-)\s*\d+)?'
_SETS_FIRST_RE = re.compile(
    rf'^(?P<sets>\d+)\s*(?:[x×]\s*|(?:s[ée]ries?|sets?)\s+(?:(?:de|of|x)\s+)?)(?P<reps>{_REPS}{_UNIT}?)'
    r'\s+(?:reps?\w*\s+)?(?P<name>\D.*)$', re.IGNORECASE,
)
_SETS_AFTER_RE = re.compile(
    rf'^(?P<name>.+?)\s*[:–—-]?\s+(?P<sets>\d+)\s*[x×]\s*(?P<reps>{_REPS}{_UNIT}?)(?P<tail>(?:\s|@).*)?$', re.IGNORECASE,
)
_LADDER_AFTER_RE = re.compile(r'^(?P<name>.+?)\s*[:–—-]?\s+(?P<ladder>\d+(?:-\d+)+)(?P<tail>(?:\s|@).*)?$')
_REPS_FIRST_RE = re.compile(
    rf'^(?P<reps>\d+(?:[.,]\d+)?(?:/\d+(?:[.,]\d+)?)?(?:\s*(?:a|-)\s*\d+)?(?:/\d+)?{_UNIT}?)'
    r'(?:\s*x)?(?:\s*reps?\b|\s*repeti[çc][õo]es)?\s+(?P<name>.+)$', re.IGNORECASE,
)
_REPS_AFTER_RE = re.compile(
    rf'^(?P<name>\D.*?)\s*[:–—-]?\s+(?P<reps>\d+(?:[.,]\d+)?{_UNIT}|\d+(?=\s*$))(?P<tail>\s.*)?$', re.IGNORECASE,
)
_LOAD = (
    r'\d+(?:[.,]\d+)?\s*/\s*\d+(?:[.,]\d+)?(?:\s*(?:kg|lbs?))?|\d+(?:[.,]\d+)?\s*(?:kg|lbs?)'
    r'|\d+(?:[.,]\d+)?(?:\s*(?:-|a)\s*\d+(?:[.,]\d+)?)?\s*%(?:\s*(?:d[oe]\s+)?(?:1?\s*rm|pr))?'
)
_LOAD_RE = re.compile(rf'(?:^|\s)(?:(?:a|com|c/)\s+)?@?\s*(?P<load>{_LOAD})(?=\s|$)', re.IGNORECASE)
_LOAD_NOTE_RE = re.compile(rf'(?:@\s*)?(?P<load>{_LOAD})', re.IGNORECASE)
_STATION_RE = re.compile(r'^(?:([A-F]\d?)\s*[).:-]\s*|([A-F])\s+)(\S.*)$', re.IGNORECASE)
_MINUTE_RE = re.compile(
    r'^(?:min(?:uto)?s?\.?\s*(?P<a>\d{1,2}|[íi]mpar(?:es)?|par(?:es)?)|(?P<b>\d{1,2})\s*[ºo°]\s*min(?:uto)?)'
    r'\s*[:)–—-]?\s+(?P<body>\S.*)$', re.IGNORECASE,
)
_INSTRUCTION_WORDS = frozenset(
    '''subir subindo aumentar aumentando chegar usar usando manter mantendo descansar trocar trocando carga carregar
    obs observacao meta alvo score pontuacao resultado ate cada todos todo se quem apos antes'''.split()
)


def _split_inline_notes(text: str):
    """Tira (observação) e *observação* do nome. Carga entre parênteses continua visível."""
    notes, loads = [], []

    def from_parentheses(match):
        content = match.group(1).strip()
        load = _LOAD_NOTE_RE.fullmatch(content)
        if load:
            loads.append(load.group('load'))
            return match.group(0)
        if content:
            notes.append(content)
        return ' '

    def from_stars(match):
        notes.append(match.group(1).strip())
        return ' '

    label = re.sub(r'\(([^()]*)\)', from_parentheses, re.sub(r'\*([^*]+)\*', from_stars, text))
    label = re.sub(r'\s+', ' ', re.sub(r'["“”](?!\s|$)|(?<=\D)["“”]', ' ', label)).strip(' -–—')
    return label, notes, (loads[0] if loads else None)


def _clean_load(load: str) -> str:
    """"75% do 1RM" e "75% PR" viram "75%"; "60% RM" e quilos ficam como escritos."""
    percentage = re.match(r'(\d+(?:[.,]\d+)?(?:\s*(?:-|a)\s*\d+(?:[.,]\d+)?)?)\s*%(.*)$', load)
    if percentage and percentage.group(2).strip().lower() not in ('', 'rm'):
        return f'{percentage.group(1)}%'
    return load.strip()


def _read_quantity(text: str):
    """Devolve (nome, séries, repetições) sem perder o que sobrou da linha."""
    match = _SETS_FIRST_RE.match(text)
    if match:
        return match.group('name'), int(match.group('sets')), match.group('reps').strip()
    match = _SETS_AFTER_RE.match(text)
    if match:
        return f"{match.group('name')} {match.group('tail') or ''}", int(match.group('sets')), match.group('reps').strip()
    match = _LADDER_AFTER_RE.match(text)
    if match and not text[0].isdigit():
        steps = match.group('ladder').split('-')
        sets, reps = (len(steps), steps[0]) if len(set(steps)) == 1 else (None, match.group('ladder'))
        return f"{match.group('name')} {match.group('tail') or ''}", sets, reps
    match = _REPS_FIRST_RE.match(text)
    if match:
        return match.group('name'), None, match.group('reps').strip()
    match = _REPS_AFTER_RE.match(text)
    if match and resolve_movement_slug(match.group('name')):
        return f"{match.group('name')} {match.group('tail') or ''}", None, match.group('reps').strip()
    return text, None, None


def _movement(label, *, sort_order, emom_label=None, is_scaled_alternative=False, **fields):
    return {
        'movement_slug': None, 'movement_label_raw': label, 'sets': None, 'reps_spec': None, 'load_spec': None,
        'load_rx_male_kg': None, 'load_rx_female_kg': None, 'load_percentage_rm': None, 'emom_label': emom_label,
        'notes': None, 'is_scaled_alternative': is_scaled_alternative, 'sort_order': sort_order, **fields,
    }


def _parse_single_movement(
    raw_text: str,
    *,
    sort_order: int,
    inherited_load_percentage_rm: float | None,
    emom_label: str | None = None,
    is_scaled_alternative: bool = False,
):
    label, notes, load_spec = _split_inline_notes(raw_text.strip())
    if not label:
        return None
    context = {'sort_order': sort_order, 'emom_label': emom_label, 'is_scaled_alternative': is_scaled_alternative}
    if _REST_LINE_RE.fullmatch(normalize_token(label)):
        # Descanso não é exercício a identificar: fica como texto do coach
        # ('custom') em vez de virar pendência de revisão.
        return _movement(label, movement_slug='custom', notes='descanso', **context)

    starts_with_number = label[0].isdigit()
    name, sets, reps_spec = _read_quantity(re.sub(r'\([^()]*\)', ' ', label).strip().rstrip('.'))
    if load_spec is None:
        load_match = _LOAD_RE.search(name)
        if load_match and name[:load_match.start()].strip():
            load_spec = load_match.group('load')
            name = f'{name[:load_match.start()]} {name[load_match.end():]}'
    name = name.strip(' :–—-,.@')
    load_spec = _clean_load(load_spec) if load_spec else None

    movement_slug = resolve_movement_slug(name)
    if movement_slug is None:
        if is_only_filler(name):
            if not re.fullmatch(r'\d+(?:[.,]\d+)?\s?km', label, flags=re.IGNORECASE):
                return None
            # "1 km" sozinho no meio do treino é corrida.
            movement_slug, reps_spec = 'run', label
        elif reps_spec is None and load_spec is None:
            return None
        elif not starts_with_number and normalize_token(name).split()[0] in _INSTRUCTION_WORDS:
            return None

    load_percentage_rm, load_pair = (None if load_spec else inherited_load_percentage_rm), None
    if load_spec and '%' in load_spec:
        percentage = re.fullmatch(r'(\d+(?:[.,]\d+)?)\s*%.*', load_spec)
        load_percentage_rm = _as_float(percentage.group(1)) if percentage else None
    elif load_spec:
        load_pair = re.match(r'\s*(\d+(?:[.,]\d+)?)\s*/\s*(\d+(?:[.,]\d+)?)', load_spec)
    return _movement(
        label,
        movement_slug=movement_slug,
        sets=sets,
        reps_spec=reps_spec,
        load_spec=load_spec,
        load_rx_male_kg=_as_float(load_pair.group(1)) if load_pair else None,
        load_rx_female_kg=_as_float(load_pair.group(2)) if load_pair else None,
        load_percentage_rm=load_percentage_rm,
        notes='; '.join(notes) or None,
        **context,
    )


def _split_station(line: str):
    """Estação do EMOM: "A 6 push jerk", "B) 12 pistol", "min 3: descanso"."""
    minute = _MINUTE_RE.match(line)
    if minute:
        return f"Min {(minute.group('a') or minute.group('b')).lower()}", minute.group('body').strip()
    station = _STATION_RE.match(line)
    # "a cada minuto" e "e depois" não são estação: sem pontuação, só letra maiúscula ou antes de número.
    if station and (station.group(1) or station.group(2).isupper() or station.group(3)[0].isdigit()):
        return (station.group(1) or station.group(2)).upper(), station.group(3).strip()
    return None, line


def _parse_movement_line(line: str, block: dict):
    """Exercícios da linha (complexo com "+", alternativa com "/" ou "ou"), ou None se não for exercício."""
    emom_label, working_line = _split_station(line.strip())
    movements = []

    def read(text, *, is_alternative=False):
        movement = _parse_single_movement(
            text,
            sort_order=len(block['movements']) + len(movements),
            inherited_load_percentage_rm=block.get('inherited_load_percentage_rm'),
            emom_label=emom_label,
            is_scaled_alternative=is_alternative,
        )
        if movement is not None:
            prefer_air_squat(movement, block)
            movements.append(movement)
        return movement is not None

    for part in re.split(r'\s+\+\s+|\s*\+\s*(?=\d)', working_line):
        options = [option.strip() for option in re.split(r'\s+/\s+|\s+ou\s+', part, flags=re.IGNORECASE) if option.strip()]
        is_choice = len(options) > 1 and (
            all(option[0].isdigit() for option in options) or all(resolve_movement_slug(option) for option in options)
        )
        for index, option in enumerate(options if is_choice else [part]):
            if option.strip() and not read(option, is_alternative=index > 0):
                return None
    return movements or None


def prefer_air_squat(movement: dict, block: dict) -> None:
    """"10 agachamentos" no aquecimento é sem barra; com carga, séries ou em Força é back squat."""
    if movement.get('movement_slug') != 'back_squat' or block.get('kind') in ('strength', 'skill'):
        return
    if any(movement.get(key) for key in ('sets', 'load_spec', 'load_percentage_rm')):
        return
    words = set(normalize_token(re.sub(r'\(.*?\)|\d+', ' ', movement.get('movement_label_raw') or '')).split())
    if len(words - {'livre', 'livres', 'de', 'reps', 'x'}) == 1 and 'bs' not in words:
        movement['movement_slug'] = 'air_squat'


__all__ = ['load_wod_movement_dictionary', 'prefer_air_squat', 'resolve_movement_slug']
