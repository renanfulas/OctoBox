# Integridade da suíte e divisão dos arquivos grandes

O [inventário de maio](archive/broken-tests-inventory.md) registrou 193 casos
com falha ou erro de preparação em 896 testes. A estimativa de 24% veio de
[uma execução parcial](archive/baseline-2026-05-18.md). Para acompanhar a
situação atual, confira os casos executados e os motivos dos pulos no JUnit.

O diagnóstico local de 27/12/2026 encontrou 16 arquivos acima dos limites
na branch de desenvolvimento. A tabela usa como referência a base do PR,
`c156aa71`, que já incorporou várias extrações. Os três arquivos marcados
como já separados usam os módulos existentes na `main`.

| Arquivo | Base | PR | Teto no PR | Responsabilidade separada |
|---|---:|---:|---:|---|
| `boxcore/management/commands/seed_south_sp_box.py` | 780 | 656 | 780 | Cenários e dados de exemplo |
| `config/settings/base.py` | 822 | 687 | 822 | Ambiente, hosts e cache |
| `control/services.py` | 676 | 676 | 732 | Exclusão de usuários já separada em `tenant_user_lifecycle.py` |
| `operations/forms.py` | 444 | 444 | 600 | Datas já separadas em `forms_wod_weekly.py` |
| `operations/workout_board_views.py` | 829 | 829 | 909 | Validação já separada em `wod_weekly_view_helpers.py` |
| `public_workouts/admin.py` | 746 | 611 | 765 | Filtros e formulários |
| `public_workouts/models.py` | 1.485 | 1.342 | 1.541 | Sessões, séries, notificações e alertas de descanso |
| `public_workouts/notifications.py` | 813 | 693 | 813 | HTML dos e-mails |
| `public_workouts/services.py` | 1.532 | 1.485 | 1.534 | Dobras cutâneas |
| `public_workouts/templatetags/public_workouts_extras.py` | 986 | 710 | 988 | Gráficos de evolução da carga |
| `student_app/models.py` | 674 | 615 | 682 | Planos semanais e dias de treino |
| `student_app/views/public_workout_views.py` | 1.145 | 1.112 | 1.332 | Conversão de cargas e repetições |
| `student_identity/models.py` | 668 | 568 | 600 | Estados da identidade e consulta por schema |
| `student_identity/public_workout_views.py` | 1.165 | 1.112 | 1.200 | Redirecionamentos após login |
| `static/js/public_workouts/workout-guided.js` | 991 | 922 | 1.026 | Dados de apresentação do modo foco |
| `templates/public_workouts/workout.html` | 763 | 704 | 772 | Painel de periodização |

O [teste de tamanho](../../tests/test_file_size_ratchet.py) mantém os tetos da
base. A única exceção removida foi a de `student_identity/models.py`, que
passou a seguir o limite geral de 600 linhas.

## Como conferir

Siga o [guia da suíte](README.md) com PostgreSQL e Redis exclusivos para testes.
O pytest cria os schemas de isolamento dentro do banco de cada processo. O
workflow Full Test Suite valida os metadados de quarentena e roda também os
casos da lista. A execução com Redis obrigatório falha se ele estiver indisponível.

Para conferir a compatibilidade, rode `python manage.py check` e
`python manage.py makemigrations --check --dry-run`. Compare os imports,
os registros de tags e o HTML com os testes de contrato antes de publicar.
A execução de navegador é separada da suíte Python padrão.

```bash
node --test "tests/js/*.test.js"
python -m pytest tests/e2e/ --create-db --migrations --browser chromium
```
