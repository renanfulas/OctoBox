"""Estados e opções da identidade, do vínculo e das jornadas de convite."""

from __future__ import annotations

from django.db import models


class StudentIdentityStatus(models.TextChoices):
    PENDING = 'pending', 'Pendente'
    ACTIVE = 'active', 'Ativa'
    TRANSFERRED = 'transferred', 'Transferida'
    BLOCKED = 'blocked', 'Bloqueada'


# O corredor de treinos autentica por PublicWorkoutAccount (token de
# e-mail proprio, ver public_workout_login.py). Nao adicionar provider
# aqui por causa dele (S1 do CORDA, Onda B1) — isso mudaria o enum que
# governa o login do app de box, e toda query que assume google|apple
# passaria a ter um terceiro caso.
class StudentIdentityProvider(models.TextChoices):
    GOOGLE = 'google', 'Google'
    APPLE = 'apple', 'Apple'


class StudentTransferStatus(models.TextChoices):
    REQUESTED = 'requested', 'Solicitada'
    COMPLETED = 'completed', 'Concluída'
    CANCELED = 'canceled', 'Cancelada'


class StudentInvitationChannel(models.TextChoices):
    EMAIL = 'email', 'E-mail'
    WHATSAPP = 'whatsapp', 'WhatsApp'


class StudentInvitationType(models.TextChoices):
    INDIVIDUAL = 'individual', 'Individual'
    OPEN_BOX = 'open_box', 'Box com aprovação'


class StudentOnboardingJourney(models.TextChoices):
    MASS_BOX_INVITE = 'mass_box_invite', 'Link em massa do box'
    IMPORTED_LEAD_INVITE = 'imported_lead_invite', 'Lead importado'
    REGISTERED_STUDENT_INVITE = 'registered_student_invite', 'Aluno já cadastrado'


class StudentInvitationDeliveryStatus(models.TextChoices):
    SENT = 'sent', 'Enviado'
    FAILED = 'failed', 'Falhou'
    DELIVERED = 'delivered', 'Entregue'
    DELAYED = 'delayed', 'Atrasado'
    BOUNCED = 'bounced', 'Bounce'
    COMPLAINED = 'complained', 'Reclamado'
    SUPPRESSED = 'suppressed', 'Suprimido'


class StudentBoxMembershipStatus(models.TextChoices):
    PENDING_APPROVAL = 'pending_approval', 'Aguardando aprovação'
    ACTIVE = 'active', 'Ativo'
    INACTIVE = 'inactive', 'Inativo'
    SUSPENDED_FINANCIAL = 'suspended_financial', 'Suspenso financeiro'
    REVOKED = 'revoked', 'Revogado'
    EXPIRED = 'expired', 'Expirado'


class StudentConsentDocumentKind(models.TextChoices):
    WAIVER = 'waiver', 'Termo de responsabilidade'
    PARQ = 'parq', 'PAR-Q'
    # Onda B1 do CORDA: cobre IA (parser de treino), transferencia
    # internacional e retencao de 12 meses — dado de saude do corredor
    # de treinos (public_workouts/models.py: PublicWorkoutAssessment).
    HEALTH_DATA = 'health_data', 'Dado de saude'


class StudentParqOutcome(models.TextChoices):
    CLEAR = 'clear', 'Sem risco'
    FLAGGED = 'flagged', 'Risco sinalizado'
