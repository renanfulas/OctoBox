"""
ARQUIVO: shell de PWA instalavel do treinador (staff) do Curva.

POR QUE ELE EXISTE:
- As 3 telas do treinador (roster, ficha, analytics -- ver views.py) sao
  HTML simples sem nenhum suporte de PWA. O treinador usa sempre online
  (diferente do aluno na academia); este shell so' precisa habilitar
  "instalar como app" + notificacao push, nao modo offline.
- Deliberadamente mais simples que o PWA do aluno (student_app/views/
  public_workout_pwa.py): sem lista de precache, sem Cache Storage, sem
  IndexedDB. So' faltava o manifest e o service worker -- este arquivo
  os entrega, espelhando a convencao do projeto de servir os dois via
  view Django em vez de arquivo estatico.

O QUE ESTE ARQUIVO FAZ:
1. CoachManifestView: devolve o manifest.webmanifest do shell do treinador.
2. CoachServiceWorkerView: devolve um service worker minimo (install,
   activate, push, notificationclick -- sem fetch, de proposito, ver
   docstring da view).
3. CoachPushSubscriptionView: liga/desliga os avisos neste aparelho.
"""

from __future__ import annotations

import json

from django.conf import settings
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views.generic import View

from student_app.views.base import (
    STUDENT_APP_ICON_192, STUDENT_APP_ICON_512, STUDENT_APP_ICON_MASKABLE_512,
)
from student_app.views.public_workout_request import json_payload

from .models import PublicWorkoutStaffCredential, PublicWorkoutStaffPushSubscription
from .push import configured, subscribe_staff
from .staff_auth import SESSION_KEY, is_staff_authenticated


# Paleta oficial Curva (ver static/css/public_workouts/account.css :root --
# --curve-bg/--curve-cyan -- reaproveitada tambem em public_workouts/
# notifications.py pros e-mails). O shell de staff e' uma unica superficie
# escura sem header de cor distinta (curva-ops-topbar nao tem background
# proprio), entao background_color e theme_color sao o mesmo tom -- mesmo
# padrao do STUDENT_APP_THEME_COLOR em student_app/views/base.py (tom
# escuro do "chrome", nao o accent ciano usado em link/destaque).
COACH_PWA_BACKGROUND_COLOR = '#0a0e1a'
COACH_PWA_THEME_COLOR = '#0a0e1a'

COACH_PWA_START_URL = '/public-workouts/alunos/?source=pwa'

# service worker sem handler de `fetch`: ver comentario no topo do JS
# devolvido por CoachServiceWorkerView.get() pro raciocinio completo.
_COACH_SERVICE_WORKER_JS = """\
// Service worker minimo do shell PWA do treinador (Curva).
//
// POR QUE NAO TEM LISTENER DE `fetch` (intencional, nao um atalho):
// - o treinador usa esta area sempre online; nao existe tela dele que
//   precise abrir sem internet (diferente do aluno na academia, que tem
//   o PWA offline-first em templates/public_workouts/sw.js);
// - sem uso offline, nao ha dado de negocio pra servir do cache -- um
//   handler de fetch aqui so' adicionaria Cache Storage/IndexedDB que
//   ninguem usaria;
// - a amplitude do scope deste service worker (`/`, ver CoachManifestView
//   e o `register(..., { scope: '/' })` em coach/_base.html) NAO importa
//   especificamente por isso: um service worker sem listener de `fetch`
//   nunca intercepta navegacao nem serve nada em cache, entao nao ha
//   risco de colidir com o service worker do aluno em `/renan/<slug>/`
//   mesmo respondendo por um scope mais amplo. push/notificationclick
//   chegam pelo registration (Push API/Notifications API), nao pelo
//   scope de fetch -- a entrega dos dois independe da largura do scope.

self.addEventListener('install', function (event) {
  self.skipWaiting();
});

self.addEventListener('activate', function (event) {
  event.waitUntil(self.clients.claim());
});

// Fallback de URL quando o payload do push nao traz uma (nunca deveria
// faltar -- public_workouts/push.py sempre manda `url` -- mas um push
// antigo/externo malformado nao pode travar o notificationclick).
var COACH_FALLBACK_URL = '/public-workouts/alunos/';

self.addEventListener('push', function (event) {
  var payload = {};
  try { payload = event.data ? event.data.json() : {}; } catch (e) {}
  var options = {
    body: payload.body || 'Atualizacao de um aluno.',
    tag: payload.tag || 'curva-coach-update',
    data: { url: payload.url || COACH_FALLBACK_URL },
  };
  event.waitUntil(
    self.registration.showNotification(payload.title || 'Curva \\u00b7 treinador', options)
  );
});

self.addEventListener('notificationclick', function (event) {
  event.notification.close();
  var data = event.notification.data || {};
  event.waitUntil(clients.openWindow(data.url || COACH_FALLBACK_URL));
});
"""


class CoachManifestView(View):
    """Manifest do shell do treinador -- ver docstring do modulo pra URL
    sugerida de registro. `scope: '/'` e' deliberado (nao '/public-
    workouts/'): o service worker nao tem handler de `fetch`, entao um
    scope amplo nao arrisca interceptar nada do aluno em `/renan/<slug>/`
    -- ver CoachServiceWorkerView."""

    def get(self, request, *args, **kwargs):
        manifest = {
            'name': 'Curva · Treinador',
            'short_name': 'Curva',
            'description': 'Painel do treinador Curva: evolução dos alunos, ficha e analytics.',
            'start_url': COACH_PWA_START_URL,
            'scope': '/',
            'display': 'standalone',
            'orientation': 'portrait',
            'background_color': COACH_PWA_BACKGROUND_COLOR,
            'theme_color': COACH_PWA_THEME_COLOR,
            'icons': [
                {
                    'src': STUDENT_APP_ICON_192,
                    'sizes': '192x192',
                    'type': 'image/png',
                    'purpose': 'any',
                },
                {
                    'src': STUDENT_APP_ICON_512,
                    'sizes': '512x512',
                    'type': 'image/png',
                    'purpose': 'any',
                },
                {
                    'src': STUDENT_APP_ICON_MASKABLE_512,
                    'sizes': '512x512',
                    'type': 'image/png',
                    'purpose': 'maskable',
                },
            ],
        }
        return HttpResponse(json.dumps(manifest), content_type='application/manifest+json')


class CoachServiceWorkerView(View):
    """Service worker minimo do shell do treinador: so' install/activate/
    push/notificationclick. SEM handler de `fetch` -- ver comentario no
    topo do JS devolvido abaixo pro porque completo."""

    def get(self, request, *args, **kwargs):
        response = HttpResponse(_COACH_SERVICE_WORKER_JS, content_type='application/javascript')
        # O script sera' servido de dentro de '/public-workouts/coach/' mas
        # registrado com scope '/' (ver coach/_base.html) -- sem este
        # header o navegador rejeita o register() por scope maior que o
        # diretorio do proprio arquivo. Mesma convencao de
        # PublicWorkoutServiceWorkerView (student_app/views/public_workout_pwa.py).
        response['Service-Worker-Allowed'] = '/'
        return response


class CoachPushSubscriptionView(View):
    """GET diz se o push esta configurado e devolve a chave publica; POST
    inscreve o aparelho; DELETE revoga. Sem login responde 401 em JSON (e nao
    o redirect do mixin): quem chama e' fetch, que seguiria o 302 e leria a
    pagina de login como sucesso."""

    http_method_names = ['get', 'post', 'delete']

    def dispatch(self, request, *args, **kwargs):
        if not is_staff_authenticated(request):
            return JsonResponse({'error': 'login-required'}, status=401)
        return super().dispatch(request, *args, **kwargs)

    def _credential(self, request):
        return PublicWorkoutStaffCredential.objects.get(username=request.session[SESSION_KEY])

    def get(self, request, *args, **kwargs):
        ready = configured()
        return JsonResponse({
            'configured': ready,
            'public_key': settings.STUDENT_WEB_PUSH_VAPID_PUBLIC_KEY if ready else '',
        })

    def post(self, request, *args, **kwargs):
        if not configured():
            return JsonResponse({'error': 'push-not-configured'}, status=503)
        data = json_payload(request)
        if data is None:
            return HttpResponse(status=400)
        try:
            subscribe_staff(
                credential_id=self._credential(request).pk, data=data.get('subscription'),
                user_agent=request.META.get('HTTP_USER_AGENT', ''),
            )
        except (ValueError, TypeError):
            return JsonResponse({'error': 'invalid-subscription'}, status=400)
        return JsonResponse({'ok': True})

    def delete(self, request, *args, **kwargs):
        endpoint = str((json_payload(request) or {}).get('endpoint') or '').strip()
        if endpoint:
            PublicWorkoutStaffPushSubscription.objects.filter(
                credential=self._credential(request), endpoint=endpoint, revoked_at__isnull=True,
            ).update(revoked_at=timezone.now())
        return JsonResponse({'ok': True})
