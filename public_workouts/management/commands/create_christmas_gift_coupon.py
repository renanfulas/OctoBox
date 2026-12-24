"""Cria na Stripe o cupom da campanha de Natal: 100% no 1o mes, so' no Essencial.

Idempotente. Enquanto o cupom nao existir, o pop-up do app nao aparece.

    python manage.py create_christmas_gift_coupon
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from public_workouts import christmas_gift
from public_workouts.models import PublicWorkoutTier
from public_workouts.stripe_checkout import PublicWorkoutStripeNotConfiguredError, _resolve_price_id


class Command(BaseCommand):
    help = 'Cria o cupom de Natal da Curva na Stripe (1o mes do Essencial por R$ 0).'

    def handle(self, *args, **options):
        import stripe

        secret_key = (getattr(settings, 'STRIPE_SECRET_KEY', '') or '').strip()
        if not secret_key:
            raise CommandError('STRIPE_SECRET_KEY nao definida.')
        stripe.api_key = secret_key
        mode = 'LIVE' if '_live_' in secret_key else 'TESTE'

        try:
            stripe.Coupon.retrieve(christmas_gift.COUPON_ID)
        except stripe.InvalidRequestError as exc:
            if exc.code != 'resource_missing':
                raise
        else:
            self.stdout.write(f'[{mode}] O cupom {christmas_gift.COUPON_ID} ja existe.')
            return

        essential_product = stripe.Price.retrieve(_resolve_price_id(PublicWorkoutTier.ESSENCIAL)).product
        for tier in (PublicWorkoutTier.COMPLETO, PublicWorkoutTier.PREMIUM):
            try:
                price_id = _resolve_price_id(tier)
            except PublicWorkoutStripeNotConfiguredError:
                continue
            if stripe.Price.retrieve(price_id).product == essential_product:
                raise CommandError(
                    f'O plano {tier} usa o mesmo produto do Essencial na Stripe: o cupom valeria '
                    'para ele tambem. Separe os produtos antes de criar o cupom.'
                )

        stripe.Coupon.create(
            id=christmas_gift.COUPON_ID,
            name='Presente de Natal: 1º mês grátis',
            percent_off=100,
            duration='once',
            applies_to={'products': [essential_product]},
            redeem_by=int(christmas_gift.REDEEM_ENDS_AT.timestamp()),
            metadata={'campaign': christmas_gift.CAMPAIGN},
        )
        self.stdout.write(self.style.SUCCESS(f'[{mode}] Cupom {christmas_gift.COUPON_ID} criado.'))
