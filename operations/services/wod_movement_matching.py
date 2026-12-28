"""
ARQUIVO: reconhecimento do nome do exercício escrito pelo coach.

POR QUE ELE EXISTE:
- "air squat" não é "back squat" e "corda simples" não é subir na corda. Achar um
  pedaço conhecido dentro do texto não basta: o resto do nome precisa ser inofensivo.

PONTOS CRITICOS:
- na dúvida devolve None. A linha vira pergunta na conferência, em vez de o aluno
  receber vídeo e RM de outro exercício.
- funções puras: recebem o dicionário já carregado e não leem arquivo.
"""

from __future__ import annotations

from functools import lru_cache
import re
import unicodedata


# Palavras que não mudam o exercício: ligação, medida, dupla, ritmo e nível.
_STOP_WORDS = frozenset(
    'a o as os e em no na nos nas de da do das dos com c por para pra cada x of the with and per to each ao'.split()
)
_FILLER_WORDS = frozenset(
    '''rep repeticao serie set round m min km cal caloria metro kg lb s seg segundo minuto
    sync sincro sincronizado sincronizada synchro junto junta dupla trio individual tempo pausa pause
    time total unbroken ubk rx scaled leve medio media moderado moderada pesado pesada light heavy
    lado perna braco alternado alternada alternando alternating alt livre max maximo ate falha
    pratica tecnica opcional rm pr direto direta lento lenta controlado controlada rapido rapida
    bg sandbag colete vest'''.split()
)
_IMPLEMENT_WORDS = frozenset(
    'db dumbbell halter haltere kb kettlebell plate anilha bastao pvc medball'.split()
)
_HARMLESS_WORDS = _STOP_WORDS | _FILLER_WORDS | _IMPLEMENT_WORDS

# Sozinhas dizem pouco: qualquer palavra a mais pode ser outro exercício.
_GENERIC_ALIASES = frozenset(
    '''squat agachamento press clean snatch swing row remo remada dip hollow corda curl rosca jump jerk
    raise extension hold walk carry terra supino triceps panturrilha abdominal ghd ski'''.split()
)
# "Bom dia, galera" é cumprimento; só "8 bom dia" é exercício.
_GENERIC_PHRASES = frozenset((('bom', 'dia'),))
# Mudam o exercício mesmo sem aparecer no dicionário.
_CHANGING_WORDS = frozenset(
    '''zercher cossack landmine arnold pendlay renegade inverted invertido invertida inclinado inclinada
    declinado declinada bulgaro bulgara bulgarian split romeno romena unilateral isometrico isometrica
    isometria iso negativo negativa excentrico excentrica trap knee joelho
    below above high low alto alta baixo baixa salto pulo'''.split()
)

# Aparecem em nomes compostos, mas soltas só dizem onde ou como ("saída do rack").
_PLACE_WORDS = frozenset('rack body erg alvo target banco parede shot'.split())

_PLURAL_EXCEPTIONS = {'toes': 'toe', 'ups': 'up', 'biceps': 'biceps', 'triceps': 'triceps', 'abs': 'abs'}


def normalize_token(value: str) -> str:
    normalized = unicodedata.normalize('NFKD', value or '')
    ascii_value = ''.join(char for char in normalized if not unicodedata.combining(char))
    ascii_value = ascii_value.lower().replace('-', ' ')
    ascii_value = re.sub(r'[^a-z0-9/%.+ ]+', ' ', ascii_value)
    return re.sub(r'\s+', ' ', ascii_value).strip()


def _singular(token: str) -> str:
    if token in _PLURAL_EXCEPTIONS:
        return _PLURAL_EXCEPTIONS[token]
    if len(token) <= 3 or not token.endswith('s') or token.endswith('ss'):
        return token
    if len(token) >= 6 and token.endswith('oes'):
        return f'{token[:-3]}ao'
    if len(token) >= 6 and token.endswith('ais'):
        return f'{token[:-3]}al'
    if token.endswith(('ches', 'shes', 'sses', 'ores', 'eres')):
        return token[:-2]
    return token[:-1]


def name_tokens(value: str) -> tuple[str, ...]:
    return tuple(_singular(token.strip('.+/')) for token in normalize_token(value).split() if token.strip('.+/'))


def _meaningful(tokens) -> tuple[str, ...]:
    return tuple(token for token in tokens if token not in _STOP_WORDS and not token[0].isdigit())


def is_only_filler(value: str) -> bool:
    """Sobrou só medida ou comentário ("de prática", "cada lado"): não há nome de exercício."""
    return all(token in _HARMLESS_WORDS or token[0].isdigit() for token in name_tokens(value))


@lru_cache(maxsize=8)
def _build_index(entries):
    exact, loose, phrases, joined, vocabulary = {}, {}, [], {}, set(_CHANGING_WORDS)
    for slug, aliases in entries:
        for alias in aliases:
            tokens = name_tokens(alias)
            meaningful = _meaningful(tokens)
            if not meaningful:
                continue
            exact.setdefault(tokens, slug)
            # "kbs a" perde a letra ao tirar palavras de ligação e viraria "kbs".
            if tokens == meaningful or len(meaningful) > 1:
                loose.setdefault(meaningful, slug)
                phrases.append((meaningful, slug))
            compact = ''.join(meaningful)
            if len(compact) >= 6:
                joined.setdefault(compact, slug)
            vocabulary.update(meaningful)
    phrases.sort(key=lambda item: (len(item[0]), len(' '.join(item[0]))), reverse=True)
    return exact, loose, tuple(phrases), joined, frozenset(vocabulary - _HARMLESS_WORDS - _PLACE_WORDS)


def _find_phrase(tokens, phrase):
    size = len(phrase)
    for start in range(len(tokens) - size + 1):
        if tokens[start:start + size] == phrase:
            return tokens[:start] + tokens[start + size:]
    return None


def _is_one_typo_away(written: str, known: str) -> bool:
    """Uma letra trocada, a mais, a menos ou duas vizinhas invertidas."""
    if abs(len(written) - len(known)) > 1 or written == known:
        return False
    prefix = 0
    while prefix < min(len(written), len(known)) and written[prefix] == known[prefix]:
        prefix += 1
    left, right = written[prefix:], known[prefix:]
    return (
        left[1:] == right[1:] or left[1:] == right or left == right[1:]
        or (len(left) > 1 and len(right) > 1 and left[:2] == right[1::-1] and left[2:] == right[2:])
    )


def match_movement(name: str, entries, *, exact_only: bool = False) -> str | None:
    """Slug do exercício ou None quando o nome não é claro o bastante."""
    exact, loose, phrases, joined, vocabulary = _build_index(tuple(entries))
    tokens = name_tokens(name)
    if not tokens:
        return None
    meaningful = _meaningful(tokens)
    found = exact.get(tokens) or loose.get(meaningful)
    if found or exact_only or not meaningful:
        return found

    for phrase, slug in phrases:
        rest = _find_phrase(meaningful, phrase)
        if rest is None:
            continue
        extras = [token for token in rest if token not in _HARMLESS_WORDS]
        is_generic = phrase in _GENERIC_PHRASES or (len(phrase) == 1 and phrase[0] in _GENERIC_ALIASES)
        if not extras or (not is_generic and not any(token in vocabulary for token in extras)):
            return slug
        # Sobrou nome que pode ser de outro exercício; ainda pode ser só erro de digitação.
        break

    core = tuple(token for token in meaningful if token not in _FILLER_WORDS)
    compact = ''.join(core)
    if len(compact) < 6:
        return None
    if compact in joined:
        return joined[compact]
    if all(token in vocabulary for token in core):
        # Palavras certas numa combinação desconhecida não são erro de digitação.
        return None
    # "burpess" é "burpees" com um erro: o plural não pode contar como segundo erro.
    spellings = (compact, compact[:-1]) if compact.endswith('s') else (compact,)
    candidates = {
        slug for known, slug in joined.items() if any(_is_one_typo_away(spelling, known) for spelling in spellings)
    }
    return candidates.pop() if len(candidates) == 1 else None


__all__ = ['is_only_filler', 'match_movement', 'name_tokens', 'normalize_token']
