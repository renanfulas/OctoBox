"""
ARQUIVO: marcadores que organizam o treino colado: dia, bloco, formato e nível.

POR QUE ELE EXISTE:
- cada coach escreve do seu jeito ("SEG", "Terça-feira (29/12)", "3 rds", "AMRAP 12'",
  "cap 15"). O vocabulário inteiro fica aqui; o leitor só decide o que fazer com ele.

PONTOS CRITICOS:
- cada função responde sobre UMA linha e devolve None quando não reconhece.
- formato precisa casar a linha inteira: "3 rounds" é formato, "3 rounds leves de corrida" não.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from operations.services.wod_movement_matching import _is_one_typo_away, normalize_token


# --- Dias -------------------------------------------------------------------

WEEKDAY_LABELS = ('Segunda', 'Terca', 'Quarta', 'Quinta', 'Sexta', 'Sabado', 'Domingo')
_WEEKDAY_NAMES = {
    'segunda': 0, 'terca': 1, 'quarta': 2, 'quinta': 3, 'sexta': 4, 'sabado': 5, 'domingo': 6,
    'seg': 0, 'ter': 1, 'qua': 2, 'qui': 3, 'sex': 4, 'sab': 5, 'dom': 6,
    'monday': 0, 'tuesday': 1, 'wednesday': 2, 'thursday': 3, 'friday': 4, 'saturday': 5, 'sunday': 6,
}
_ORDINAL_DAY_RE = re.compile(r'([2-6])a$')
_NOT_A_DAY = frozenset(('segundo', 'terco', 'quarto', 'quinto', 'sexto'))
_FEIRA = frozenset(('feira', 'feria', 'fera', 'feiras'))
_DATE_RE = re.compile(
    r'\(?\s*(?:dia\s+)?\b\d{1,2}(?:[/.]\d{1,2}(?:[/.]\d{2,4})?|\s+de\s+[a-zç]+)\b\s*\)?', re.IGNORECASE,
)
_DAY_TAIL_RE = re.compile(r'\s*:\s*|\s+[-–—|]\s*|\s*[-–—|]\s+|\s+(?=\()')
_REST_DAY_RE = re.compile(
    r'(?:dia (?:de )?)?(?:descanso|off|day off|rest day|rest|folga|feriado|recesso|(?:box )?fechado'
    r'|sem (?:treino|aula|wod)|nao (?:tem|ha|havera) (?:treino|aula))(?! ativo)\b[^0-9]*'
)


@dataclass(frozen=True)
class DayMatch:
    weekdays: tuple[int, ...]
    rest: str = ''


def _weekdays_in(head: str) -> tuple[int, ...]:
    words = normalize_token(_DATE_RE.sub(' ', head)).replace('/', ' ').replace('+', ' ').split()
    if len(words) > 1 and words[0] in ('treino', 'wod', 'programacao', 'dia'):
        words = words[2:] if words[1] in ('de', 'da', 'do') else words[1:]
    found = []
    for index, word in enumerate(words):
        word = word.strip('.')
        if word in _FEIRA and found:
            continue
        if word == 'e' and found and index + 1 < len(words):
            continue
        ordinal = _ORDINAL_DAY_RE.match(word)
        if ordinal and index + 1 < len(words) and words[index + 1] in _FEIRA:
            found.append(int(ordinal.group(1)) - 2)
            continue
        weekday = _WEEKDAY_NAMES.get(word)
        if weekday is None and len(word) >= 5 and word not in _NOT_A_DAY:
            weekday = next(
                (value for name, value in _WEEKDAY_NAMES.items() if len(name) > 3 and _is_one_typo_away(word, name)),
                None,
            )
        if weekday is None:
            return ()
        found.append(weekday)
    return tuple(dict.fromkeys(found))


def match_day(line: str) -> DayMatch | None:
    """"SEG", "Terça-feira (29/12)", "Segunda e quarta" ou "Segunda: AMRAP 12 ..."."""
    text = (line or '').strip().rstrip(':').strip()
    if not text or not re.match(r'[\W\d]*[a-zA-Zç]', text):
        return None
    weekdays = _weekdays_in(text)
    if weekdays:
        return DayMatch(weekdays)
    for separator in _DAY_TAIL_RE.finditer(text):
        head, tail = text[:separator.start()], text[separator.end():].strip()
        weekdays = _weekdays_in(head)
        if weekdays and tail:
            if not _DATE_RE.sub('', tail).strip(' :-–—|()'):
                return DayMatch(weekdays)
            dated = _DATE_RE.match(tail)
            tail = tail[dated.end():].lstrip(' :-–—|') if dated else tail
            return DayMatch(weekdays, tail)
    return None


def match_numbered_day(line: str) -> int | None:
    """"Dia 1", "Treino 2", "Treino B": ordem do treino quando o texto não diz o dia."""
    match = re.fullmatch(r'(?:dia|day|treino|sessao) (\d|[a-f])', normalize_token(line))
    if not match:
        return None
    value = match.group(1)
    number = int(value) if value.isdigit() else ord(value) - ord('a') + 1
    return number if 1 <= number <= 7 else None


def is_rest_day(line: str) -> bool:
    return _REST_DAY_RE.fullmatch(normalize_token(line)) is not None


# --- Blocos -----------------------------------------------------------------

# (tipo, título fixo, nomes que aceitam continuação, nomes que só valem sozinhos)
_BLOCK_HEADERS = (
    ('mobility', None, ('mobilidade', 'mobility'), ('alongamento', 'alongamentos')),
    ('warmup', None, ('aquecimento', 'warm up', 'warmup'), ('aquec', 'aquecer')),
    ('strength', None, ('forca', 'strength'), ()),
    ('skill', None, ('skill', 'skills', 'skil', 'tecnica'), ()),
    ('skill', 'LPO', (), ('lpo', 'weightlifting', 'olimpico', 'levantamento olimpico')),
    ('skill', 'Ginástica', (), ('ginastica', 'gymnastics', 'gym')),
    ('cooldown', None, ('cooldown', 'cool down', 'descanso ativo', 'volta a calma', 'desaquecimento'), ()),
    ('metcon', 'Hyrox', (), ('hyrox',)),
    ('metcon', None, ('wod', 'metcon'),
     ('treino', 'treino do dia', 'wod do dia', 'workout', 'condicionamento', 'conditioning', 'parte principal')),
    ('custom', 'Acessórios', (), ('acessorio', 'acessorios', 'accessory', 'accessories')),
    ('custom', 'Finisher', (), ('finisher', 'finalizador')),
    ('custom', 'Extra', (), ('extra', 'bonus')),
)


@dataclass(frozen=True)
class HeaderMatch:
    kind: str
    title: str | None = None
    remainder: str = ''


def match_block_header(line: str) -> HeaderMatch | None:
    text = (line or '').strip()
    words = normalize_token(text).split()
    if not words or text[:1].isdigit():
        return None
    normalized = ' '.join(words)
    for kind, title, prefixes, alone in _BLOCK_HEADERS:
        if normalized in alone or normalized in prefixes:
            return HeaderMatch(kind, title)
        for alias in prefixes:
            if normalized.startswith(f'{alias} '):
                return HeaderMatch(kind, title, _text_after(text, len(alias.split())))
        if any(len(alias) >= 7 and _is_one_typo_away(normalized, alias) for alias in prefixes):
            return HeaderMatch(kind, title)
    if words[0].startswith('along') and len(words) <= 5:
        # "Alongar bem": instrução curta que abre o treino.
        return HeaderMatch('mobility', text.rstrip(':'))
    return None


def _text_after(text: str, word_count: int) -> str:
    """Trecho original depois das primeiras palavras do título."""
    pieces = list(re.finditer(r'[^\s\-–—:(]+', text))
    if len(pieces) <= word_count:
        return ''
    return text[pieces[word_count - 1].end():].strip().lstrip(':-–—|').strip()


_LEVELS = (
    ('RX', ('rx', 'rxd', 'as rx', 'rx masculino', 'rx feminino')),
    ('RX+', ('rx+',)),
    ('Scaled', ('scaled', 'scale', 'sc', 'escalado', 'escalada')),
    ('Intermediário', ('intermediario', 'intermediarios', 'intermediate', 'inter')),
    ('Iniciante', ('iniciante', 'iniciantes', 'beginner', 'beginners')),
    ('Avançado', ('avancado', 'avancados', 'advanced')),
    ('Adaptado', ('adaptado', 'adaptada', 'adaptacao', 'adaptacoes')),
    ('Elite', ('elite',)),
    ('Masters', ('master', 'masters')),
    ('Kids', ('kids', 'infantil')),
    ('Teens', ('teen', 'teens')),
)
_LEVEL_BY_NAME = {name: label for label, names in _LEVELS for name in names}


def match_level(line: str) -> str | None:
    """Nível sozinho na linha: os exercícios de baixo valem só para ele."""
    return _LEVEL_BY_NAME.get(normalize_token(line))


def match_inline_level(line: str) -> tuple[str, str] | None:
    """"Scaled: 10 pull up" -> ("Scaled", "10 pull up")."""
    match = re.match(r'^([^\d:]{2,16}?)\s*(?::|\s[-–—]|[-–—]\s)\s*(\S.*)$', line)
    label = match_level(match.group(1)) if match else None
    return (label, match.group(2).strip()) if label else None


def match_connector(line: str) -> str | None:
    """"Then", "Buy in": separam partes do mesmo treino. Devolve o título da parte, se houver."""
    normalized = normalize_token(line)
    if normalized in ('buy in', 'cash out'):
        return normalized.capitalize()
    if normalized in ('then', 'depois', 'e depois', 'em seguida', 'na sequencia', 'after', 'and then'):
        return ''
    return None


# --- Formatos ---------------------------------------------------------------

_MIN = r'(?:m|min|mins|minuto|minutos|minutes)'
_GROUP = r'(?: (?:em )?(?:duplas?|trios?|times?|equipes?|individual|pairs|teams?(?: of \d)?))?'
_CAP_RE = re.compile(rf'(?:(?:time |tempo )?cap(?: time)?|tc|tempo (?:limite|maximo)|limite)(?: de)? ?(\d+) ?{_MIN}?')
_PLAIN_TIME_RE = re.compile(rf'(\d+) ?{_MIN}')
_AMRAP_RE = re.compile(rf'(?:amrap(?: (?:de|em|x|of))? ?(\d+)? ?{_MIN}?|(\d+) ?{_MIN}? (?:de )?amrap){_GROUP}')
_FOR_TIME_RE = re.compile(rf'(?:for time|ft|por tempo|pelo tempo|contra o relogio)(?: (?:de|em))? ?(\d+)? ?{_MIN}?{_GROUP}')
_ROUNDS_RE = re.compile(
    r'(\d+) ?(?:x|rounds?|rds?|series|serie|sets?|voltas?|rft)(?: (?:de|of))?(?: (\d+(?:[.,]\d+)?) ?%)?' + _GROUP
)
_ROUND_RANGE_RE = re.compile(r'\d+ a \d+ (?:x|rounds?|rds?|series|sets?|voltas?)')
_EMOM_RE = re.compile(rf'e(\d*)mom(?: (?:x|de|por|for))? ?(\d+)? ?({_MIN}|rounds?|x|series|vezes)?{_GROUP}')
_EVERY_RE = re.compile(
    r'(?:a )?(?:cada|every) (?:(?P<sec>\d+) ?(?:s|seg|segundos?|sec|seconds)|(?P<one>minuto|minute)'
    rf'|(?P<min>\d+)(?: ?{_MIN})?(?: ?(?P<rest>\d\d?) ?(?:s|seg)?)?)'
    rf'(?: (?:por|for|x|durante))?(?: ?(?P<count>\d+) ?(?P<unit>x|rounds?|rds?|sets?|series|vezes|{_MIN})?)?'
)
_TABATA_RE = re.compile(rf'tabata(?: \d+ ?(?:rounds?|x|{_MIN})?)?(?: \d+/\d+)?')
_LADDER_RE = re.compile(r'(\d+(?:\s*[-–/]\s*\d+){2,}|\d+\s*[-–]\s*\d+)(?:\s*reps?)?', re.IGNORECASE)

# Formato colado no primeiro exercício: "For time 1000m row", "Tabata air squat".
BLOCK_SCHEME_PREFIX_RE = re.compile(
    r"^(?P<scheme>\d+\s*(?:rounds?|rds?|rft|x|voltas?)|for\s+time|tabata"
    r"|(?:amrap|emom)\s+(?:de\s+)?\d+\s*(?:min\w*|m\b|['’])?)(?:\s+(?:de|of))?[:,]?\s+(?P<rest>\S.*)$",
    re.IGNORECASE,
)


def _number(value: str) -> float:
    return float(value.replace(',', '.'))


def parse_scheme(line: str) -> dict | None:
    """Formato do bloco (rounds, AMRAP, EMOM, cap...) quando a linha é só isso."""
    text = (line or '').strip().rstrip(':.').strip()
    wrapped = re.fullmatch(r'\(([^()]*)\)', text)
    text = wrapped.group(1).strip() if wrapped else text
    single = _parse_single_scheme(text)
    if single is not None:
        return single
    # "5 rounds cap 20 min", "For time (cap 15')", "3 rounds for time".
    words = text.split()
    for index in range(1, len(words) if len(words) <= 10 else 0):
        first = _parse_single_scheme(' '.join(words[:index]))
        second = _parse_single_scheme(' '.join(words[index:])) if first else None
        if first and second and not set(first) & set(second) - {'format_spec', 'score_type'}:
            merged = {**second, **first}
            if 'format_spec' in first or 'format_spec' in second:
                merged['format_spec'] = text
            return merged
    return None


def _parse_single_scheme(text: str) -> dict | None:
    normalized = normalize_token(text).strip('. ')
    if not normalized:
        return None
    match = _CAP_RE.fullmatch(normalized)
    if match:
        return {'timecap_min': int(match.group(1)), 'score_type': 'for_time'}
    match = _PLAIN_TIME_RE.fullmatch(normalized) or re.fullmatch(r"(\d+)\s*['’]", text)
    if match:
        return {'timecap_min': int(match.group(1))}
    match = _AMRAP_RE.fullmatch(normalized)
    if match:
        minutes = match.group(1) or match.group(2)
        return _scheme(text, score_type='amrap', timecap_min=int(minutes) if minutes else None)
    match = _FOR_TIME_RE.fullmatch(normalized)
    if match:
        return _scheme(text, score_type='for_time', timecap_min=int(match.group(1)) if match.group(1) else None)
    match = _EMOM_RE.fullmatch(normalized)
    if match:
        every, quantity, unit = match.groups()
        counts_rounds = bool(quantity) and (bool(unit) and not re.fullmatch(_MIN, unit) or bool(every) and not unit)
        return _scheme(
            text, score_type='emom', interval_seconds=60 * int(every or 1),
            rounds=int(quantity) if counts_rounds else None,
            timecap_min=int(quantity) if quantity and not counts_rounds else None,
        )
    match = _EVERY_RE.fullmatch(normalized)
    if match:
        if match.group('sec'):
            interval = int(match.group('sec'))
        else:
            interval = 60 * int(match.group('min') or 1) + int(match.group('rest') or 0)
        in_minutes = bool(match.group('unit')) and re.fullmatch(_MIN, match.group('unit')) is not None
        count = int(match.group('count')) if match.group('count') else None
        return _scheme(
            text, interval_seconds=interval, rounds=None if in_minutes else count,
            timecap_min=count if in_minutes else None, score_type='rounds_reps' if count and not in_minutes else None,
        )
    match = _ROUNDS_RE.fullmatch(normalized)
    if match:
        percentage = _number(match.group(2)) if match.group(2) else None
        return _scheme(text, rounds=int(match.group(1)), inherited_load_percentage_rm=percentage)
    if _ROUND_RANGE_RE.fullmatch(normalized):
        return _scheme(text)
    if _TABATA_RE.fullmatch(normalized):
        return _scheme(text, score_type='tabata', interval_seconds=20)
    match = _LADDER_RE.fullmatch(text)
    if match:
        return _scheme(re.sub(r'\s*([-–/])\s*', r'\1', match.group(1)), score_type='rounds_reps')
    return None


def _scheme(text: str, **fields) -> dict:
    return {**{key: value for key, value in fields.items() if value is not None}, 'format_spec': text}


__all__ = [
    'BLOCK_SCHEME_PREFIX_RE', 'DayMatch', 'HeaderMatch', 'WEEKDAY_LABELS', 'is_rest_day', 'match_block_header',
    'match_connector', 'match_day', 'match_inline_level', 'match_level', 'match_numbered_day', 'parse_scheme',
]
