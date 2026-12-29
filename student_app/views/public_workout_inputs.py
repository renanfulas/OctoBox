"""Conversão dos valores de carga e repetições enviados pelo aluno."""

from __future__ import annotations


def _decimal_or_none(value):
    if value is None:
        return None
    from decimal import Decimal, InvalidOperation

    try:
        result = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError(f'valor numerico invalido: {value!r}') from exc
    # json.loads aceita os literais NaN/Infinity/-Infinity (extensao nao
    # padrao) -- Decimal(str(float('inf'))) constroi sem erro, entao sem
    # este cheque um payload assim passaria pra frente como Decimal nao
    # finito (Decimal('NaN') < 0 levanta InvalidOperation mais na frente,
    # virando 500 em vez de 400).
    if not result.is_finite():
        raise ValueError(f'valor numerico invalido: {value!r}')
    return result


def _reps_or_none(value):
    if value is None:
        return None
    # bool e subclasse de int em Python -- isinstance(True, int) e True,
    # entao o cheque de bool precisa vir antes, senao reps=true viraria
    # reps=1 silenciosamente.
    if isinstance(value, bool):
        raise ValueError(f'reps precisa ser um numero inteiro: {value!r}')
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise ValueError(f'reps precisa ser um numero inteiro: {value!r}')
