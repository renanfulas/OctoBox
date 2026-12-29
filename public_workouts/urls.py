"""Rotas internas (staff) do corredor de treinos — fora de /treinos/ de
proposito: essas telas exigem o login proprio do Curva (staff_auth.py),
nao a sessao de aluno que vive em /treinos/ (D.000 do CORDA).

O login fica em /login/curva/ (prefixo /login/) de proposito: e' o
mesmo prefixo que RequestSecurityMiddleware ja rate-limita no scope
'login' (shared_support/security/__init__.py) e que PUBLIC_SCHEMA_PATHS
ja isenta do middleware de tenant (control/middleware.py) — reaproveita
os dois sem precisar duplicar nenhum dos dois aqui."""

from django.urls import path

from .coach_builder import CoachProgramBuilderView, CoachProgramPreviewView, CoachProgramStatusView
from .coach_pwa import CoachManifestView, CoachPushSubscriptionView, CoachServiceWorkerView
from .views import (
    CoachAnalyticsView,
    CoachStudentDetailView,
    CoachStudentRosterView,
    CurvaStaffLoginView,
    CurvaStaffLogoutView,
    PublicWorkoutActivationQueueView,
)

urlpatterns = [
    path('login/curva/', CurvaStaffLoginView.as_view(), name='public-workout-staff-login'),
    path('login/curva/sair/', CurvaStaffLogoutView.as_view(), name='public-workout-staff-logout'),
    path(
        'public-workouts/ativacoes/',
        PublicWorkoutActivationQueueView.as_view(),
        name='public-workout-activation-queue',
    ),
    path('public-workouts/alunos/', CoachStudentRosterView.as_view(), name='public-workout-coach-roster'),
    path('public-workouts/coach/manifest.webmanifest', CoachManifestView.as_view(), name='public-workout-coach-manifest'),
    path('public-workouts/coach/sw.js', CoachServiceWorkerView.as_view(), name='public-workout-coach-sw'),
    path('public-workouts/coach/push', CoachPushSubscriptionView.as_view(), name='public-workout-coach-push'),
    # Excecao pedida pelo Renan: endereco curto em /treinos/. Nao colide com
    # o aluno (paginas do plano vivem em /renan/<slug>/) e continua exigindo
    # o login de staff do Curva -- so' o prefixo e' do corredor de treinos.
    path('treinos/coach', CoachAnalyticsView.as_view(), name='public-workout-coach-analytics'),
    path(
        'public-workouts/alunos/<int:account_id>/',
        CoachStudentDetailView.as_view(),
        name='public-workout-coach-student-detail',
    ),
    path(
        'public-workouts/alunos/<int:account_id>/treino/',
        CoachProgramBuilderView.as_view(),
        name='public-workout-coach-program',
    ),
    path(
        'public-workouts/alunos/<int:account_id>/treino/status',
        CoachProgramStatusView.as_view(),
        name='public-workout-coach-program-status',
    ),
    path(
        'public-workouts/alunos/<int:account_id>/treino/previa',
        CoachProgramPreviewView.as_view(),
        name='public-workout-coach-program-preview',
    ),
]
