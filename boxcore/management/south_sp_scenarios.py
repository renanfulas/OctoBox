"""Dados dos cenários da academia de exemplo na zona sul de São Paulo."""

from __future__ import annotations

from decimal import Decimal

from finance.model_definitions import BillingCycle
from operations.models import SessionStatus

SEED_TAG = '[seed-south-sp-box]'

USER_BLUEPRINTS = [
    {
        'username': 'owner_morumbi',
        'email': 'owner@octobox-demo.local',
        'first_name': 'Fernando',
        'last_name': 'Azevedo',
        'group': 'Owner',
        'is_staff': True,
        'is_superuser': True,
    },
    {
        'username': 'manager_vila_andrade',
        'email': 'manager@octobox-demo.local',
        'first_name': 'Mayara',
        'last_name': 'Lima',
        'group': 'Manager',
    },
    {
        'username': 'recepcao_santo_amaro',
        'email': 'recepcao@octobox-demo.local',
        'first_name': 'Julia',
        'last_name': 'Santos',
        'group': 'Recepcao',
    },
    {
        'username': 'coach_brooklin',
        'email': 'coach1@octobox-demo.local',
        'first_name': 'Renan',
        'last_name': 'Costa',
        'group': 'Coach',
    },
    {
        'username': 'coach_campo_belo',
        'email': 'coach2@octobox-demo.local',
        'first_name': 'Bruna',
        'last_name': 'Moraes',
        'group': 'Coach',
    },
    {
        'username': 'coach_saude',
        'email': 'coach3@octobox-demo.local',
        'first_name': 'Diego',
        'last_name': 'Rocha',
        'group': 'Coach',
    },
]

FIRST_NAMES = [
    'Ana', 'Beatriz', 'Bruna', 'Camila', 'Carla', 'Carolina', 'Clara', 'Daniela', 'Debora', 'Eduarda',
    'Elaine', 'Fernanda', 'Gabriela', 'Helena', 'Isabela', 'Jaqueline', 'Juliana', 'Karen', 'Larissa',
    'Leticia', 'Luana', 'Mariana', 'Melissa', 'Nathalia', 'Nicole', 'Patricia', 'Priscila', 'Rafaela',
    'Renata', 'Sabrina', 'Sara', 'Tatiane', 'Valentina', 'Vanessa', 'Vitoria', 'Yasmin', 'Adriana',
    'Amanda', 'Bianca', 'Cecilia', 'Aline', 'Alice', 'Barbara', 'Cristina', 'Evelyn', 'Flavia', 'Giovana',
    'Heloisa', 'Ingrid', 'Jessica', 'Luciana', 'Marina', 'Michele', 'Monique', 'Pamela', 'Paula', 'Samira',
    'Thiago', 'Bruno', 'Caio', 'Carlos', 'Danilo', 'Diego', 'Eduardo', 'Felipe', 'Fernando', 'Gabriel',
    'Guilherme', 'Henrique', 'Igor', 'Joao', 'Jonathan', 'Kaique', 'Leonardo', 'Lucas', 'Marcelo', 'Marcos',
    'Matheus', 'Murilo', 'Nicolas', 'Otavio', 'Paulo', 'Pedro', 'Rafael', 'Ricardo', 'Rodrigo', 'Samuel',
    'Thierry', 'Tiago', 'Vinicius', 'Wesley', 'Yuri', 'Alexandre', 'Anderson', 'Arthur', 'Cesar', 'Douglas',
]

LAST_NAMES = [
    'Silva', 'Santos', 'Oliveira', 'Souza', 'Pereira', 'Costa', 'Rodrigues', 'Almeida', 'Nascimento', 'Lima',
    'Araujo', 'Fernandes', 'Carvalho', 'Gomes', 'Martins', 'Rocha', 'Ribeiro', 'Alves', 'Monteiro', 'Mendes',
    'Barbosa', 'Freitas', 'Teixeira', 'Correia', 'Cardoso', 'Moraes', 'Batista', 'Campos', 'Rezende', 'Vieira',
    'Cavalcanti', 'Moreira', 'Castro', 'Melo', 'Peixoto', 'Assis', 'Pinto', 'Leal', 'Borges', 'Dias',
]

NEIGHBORHOODS = [
    'Santo Amaro', 'Morumbi', 'Brooklin', 'Campo Belo', 'Saude', 'Vila Mariana', 'Vila Andrade',
    'Jabaquara', 'Moema', 'Ipiranga', 'Chacara Santo Antonio', 'Campo Grande',
]

PLAN_BLUEPRINTS = [
    {
        'name': 'Essencial 2x',
        'price': Decimal('229.90'),
        'billing_cycle': BillingCycle.MONTHLY,
        'sessions_per_week': 2,
        'description': f'{SEED_TAG} Plano de entrada para alunos com rotina enxuta.',
    },
    {
        'name': 'Performance 3x',
        'price': Decimal('259.90'),
        'billing_cycle': BillingCycle.MONTHLY,
        'sessions_per_week': 3,
        'description': f'{SEED_TAG} Plano principal da carteira com frequencia media.',
    },
    {
        'name': 'Unlimited',
        'price': Decimal('309.90'),
        'billing_cycle': BillingCycle.MONTHLY,
        'sessions_per_week': 7,
        'description': f'{SEED_TAG} Plano premium para alunos de alta frequencia.',
    },
    {
        'name': 'Kids 2x',
        'price': Decimal('199.90'),
        'billing_cycle': BillingCycle.MONTHLY,
        'sessions_per_week': 2,
        'description': f'{SEED_TAG} Oferta complementar para grade infantil.',
    },
]

SESSION_BLUEPRINTS = [
    ('Cross 06h', -1, 6, 0, 60, 18, SessionStatus.COMPLETED),
    ('Cross 07h', 0, 7, 0, 60, 18, SessionStatus.SCHEDULED),
    ('Cross 09h', 0, 9, 0, 60, 16, SessionStatus.SCHEDULED),
    ('Mobility 12h30', 0, 12, 30, 45, 14, SessionStatus.SCHEDULED),
    ('Kids 17h', 0, 17, 0, 50, 14, SessionStatus.SCHEDULED),
    ('Cross 18h', 0, 18, 0, 60, 24, SessionStatus.SCHEDULED),
    ('Cross 19h15', 0, 19, 15, 60, 26, SessionStatus.SCHEDULED),
    ('Open Box 20h30', 0, 20, 30, 90, 20, SessionStatus.OPEN),
    ('Cross 06h', 1, 6, 0, 60, 18, SessionStatus.SCHEDULED),
    ('Cross 07h', 1, 7, 0, 60, 18, SessionStatus.SCHEDULED),
    ('Cross 12h', 1, 12, 0, 60, 16, SessionStatus.SCHEDULED),
    ('Cross 18h', 1, 18, 0, 60, 24, SessionStatus.SCHEDULED),
    ('Cross 19h15', 1, 19, 15, 60, 26, SessionStatus.SCHEDULED),
    ('Gymnastics 20h30', 1, 20, 30, 60, 16, SessionStatus.SCHEDULED),
    ('Cross 06h', 2, 6, 0, 60, 18, SessionStatus.SCHEDULED),
    ('Cross 07h', 2, 7, 0, 60, 18, SessionStatus.SCHEDULED),
    ('Cross 18h', 2, 18, 0, 60, 24, SessionStatus.SCHEDULED),
    ('Cross 19h15', 2, 19, 15, 60, 26, SessionStatus.SCHEDULED),
    ('Cross 07h', 3, 7, 0, 60, 18, SessionStatus.SCHEDULED),
    ('Cross 18h', 3, 18, 0, 60, 24, SessionStatus.SCHEDULED),
    ('Cross 19h15', 3, 19, 15, 60, 26, SessionStatus.SCHEDULED),
    ('Cross 09h', 4, 9, 0, 60, 18, SessionStatus.SCHEDULED),
    ('Kids 10h30', 4, 10, 30, 50, 14, SessionStatus.SCHEDULED),
    ('Open Box 11h30', 4, 11, 30, 90, 20, SessionStatus.OPEN),
]
