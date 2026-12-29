"""
ARQUIVO: campanha de Natal 2026 da Curva — cada aluno presenteia uma pessoa
com o primeiro mes do Essencial.

COMO FUNCIONA:
- 1 Coupon na Stripe (COUPON_ID, 100% uma vez, so' no produto Essencial),
  criado por `manage.py create_christmas_gift_coupon`. Enquanto ele nao
  existir a campanha fica desligada: o pop-up nao aparece.
- 1 Promotion Code por aluno, derivado do id da conta (sem tabela nova).
  `metadata.referrer_account_id` diz quem presenteou.
- Sem limite de uso: cartao recusado consumia o codigo de uso unico antes
  de existir assinatura.
- O pop-up aparece ate POPUP_ENDS_AT; o presente vale ate REDEEM_ENDS_AT.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from datetime import datetime
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from django.conf import settings
from django.utils import timezone

from shared_support.platform_cache import platform_cache

CAMPAIGN = 'natal-2026'
COUPON_ID = 'curva-natal-2026'
_SAO_PAULO = ZoneInfo('America/Sao_Paulo')
POPUP_STARTS_AT = datetime(2026, 12, 23, tzinfo=_SAO_PAULO)
POPUP_ENDS_AT = datetime(2026, 12, 30, 23, 59, 59, tzinfo=_SAO_PAULO)
REDEEM_ENDS_AT = datetime(2027, 1, 5, 23, 59, 59, tzinfo=_SAO_PAULO)
_CODE_PATTERN = re.compile(r'NATAL-[A-Z2-7]{8}')


class ChristmasGiftUnavailable(RuntimeError):
    """O presente nao pode ser criado ou usado agora."""


def popup_open() -> bool:
    return POPUP_STARTS_AT <= timezone.now() <= POPUP_ENDS_AT


def redemption_open() -> bool:
    return timezone.now() <= REDEEM_ENDS_AT


def normalize_code(raw) -> str:
    code = (raw or '').strip().upper()
    return code if _CODE_PATTERN.fullmatch(code) else ''


def gift_code_for(account_id: int) -> str:
    digest = hmac.new(
        settings.SECRET_KEY.encode(), f'{CAMPAIGN}:{account_id}'.encode(), hashlib.sha256,
    ).digest()
    return 'NATAL-' + base64.b32encode(digest).decode('ascii')[:8]


def _stripe():
    secret_key = (getattr(settings, 'STRIPE_SECRET_KEY', '') or '').strip()
    if not secret_key:
        raise ChristmasGiftUnavailable('STRIPE_SECRET_KEY nao definida.')
    import stripe

    stripe.api_key = secret_key
    return stripe


def ensure_gift_code(account_id: int) -> str:
    """Garante o Promotion Code do aluno na Stripe e devolve o codigo."""
    code = gift_code_for(account_id)
    cache_key = f'curva:{CAMPAIGN}:gift:{account_id}'
    if platform_cache.get(cache_key) == code:
        return code
    stripe = _stripe()
    try:
        if not stripe.PromotionCode.list(code=code, limit=1).data:
            stripe.PromotionCode.create(
                promotion={'type': 'coupon', 'coupon': COUPON_ID},
                code=code,
                expires_at=int(REDEEM_ENDS_AT.timestamp()),
                metadata={'campaign': CAMPAIGN, 'referrer_account_id': str(account_id)},
            )
    except Exception as exc:
        raise ChristmasGiftUnavailable(type(exc).__name__) from exc
    platform_cache.set(cache_key, code, timeout=6 * 60 * 60)
    return code


def find_promotion_code_id(code: str, *, email: str = '') -> str:
    """'promo_...' se o presente ainda vale (para este e-mail); senao ''."""
    code = normalize_code(code)
    if not code or not redemption_open():
        return ''
    stripe = _stripe()
    try:
        found = stripe.PromotionCode.list(code=code, active=True, limit=1).data
    except Exception as exc:
        raise ChristmasGiftUnavailable(type(exc).__name__) from exc
    if not found:
        return ''
    promotion = found[0]
    metadata = promotion.metadata
    if isinstance(metadata, stripe.StripeObject):
        metadata = metadata.to_dict()
    if (metadata or {}).get('campaign') != CAMPAIGN:
        return ''
    if email and _is_referrer_email(metadata.get('referrer_account_id'), email):
        return ''
    return promotion.id


def _is_referrer_email(referrer_account_id, email: str) -> bool:
    """Ninguem usa o proprio presente."""
    from .models import PublicWorkoutAccount

    if not str(referrer_account_id or '').isdigit():
        return False
    referrer = PublicWorkoutAccount.objects.filter(pk=int(referrer_account_id)).values_list('email', flat=True).first()
    return bool(referrer) and referrer.strip().casefold() == email.strip().casefold()


def gift_url(code: str, *, base_url: str) -> str:
    query = urlencode({'utm_source': 'natal', 'utm_medium': 'indicacao', 'utm_campaign': CAMPAIGN})
    return f'{base_url.rstrip("/")}/treinos/presente/{code}/?{query}'


def whatsapp_url(code: str, *, base_url: str) -> str:
    message = (
        '🎁 Tenho um presente de Natal pra você!\n'
        'O primeiro mês da Curva (plano Essencial) por R$ 0.\n'
        f'Abre aqui: {gift_url(code, base_url=base_url)}'
    )
    return 'https://wa.me/?text=' + quote(message, safe='')
