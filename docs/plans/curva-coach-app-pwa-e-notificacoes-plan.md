<!--
ARQUIVO: plano tecnico e de arquitetura do "app do treinador" da Curva —
empacotar roster/ficha/analytics (ja existentes) como PWA instalavel no
celular do Renan, e notificar o treinador quando um aluno finaliza o treino.

TIPO DE DOCUMENTO:
- plano tecnico de implementacao. Fases 1 a 4 implementadas e testadas
  (2026-12-23); falta a fase 5 (celular real, apos deploy).

AUTORIDADE:
- alta pra "o que falta construir" nesta feature especifica; runtime e
  testes continuam vencendo qualquer afirmacao daqui se divergirem depois.

POR QUE ELE EXISTE:
- Renan pediu uma tela de app pra ele (analytics + ficha de cada aluno,
  cargas/evolucao) parecida com a do aluno, instalavel no celular, mais
  notificacao quando aluno finaliza o treino. Pediu pra mapear o codigo
  da Curva antes de desenhar a arquitetura.
-->

# Plano: app do treinador (Curva) — PWA + notificação de treino concluído

## 0. Contexto e objetivo

Renan (dono/treinador da Curva) quer abrir, pelo celular, um "app" próprio
para:
1. ver o **roster de alunos** (quem treinou, quando, quem está sumindo);
2. abrir a **ficha de cada aluno** (cargas, evolução, versões do programa);
3. abrir o **analytics** da Curva;
4. receber uma **notificação quando um aluno finaliza o treino**.

A experiência deve ser **parecida e tão intuitiva quanto a do aluno**
(PWA instalável na tela inicial).

**Achado central do mapeamento: quase todo o "o quê" já existe.** O
trabalho real é (A) empacotar 3 telas já prontas como PWA instalável e
(B) abrir um canal de push para o treinador reaproveitando a outbox que
já existe para o aluno — não é construir essas telas do zero.

## 1. Estado atual verificado no código (não em docs de plano)

### 1.1 As 3 telas já existem, com dados e lógica prontos

Tudo em `public_workouts/views.py`, protegido por
`CurvaStaffLoginRequiredMixin` (`public_workouts/staff_auth.py`):

| Tela pedida | View existente | Rota | O que já faz |
|---|---|---|---|
| Lista de alunos | `CoachStudentRosterView` (views.py:222) | `/public-workouts/alunos/` | Classifica risco (alto/médio/saudável), dias sem treinar, bloco pedindo versão nova, renovação próxima, link WhatsApp — já teve o achado do Renan incorporado ("saber a evolução fácil, chamar aluno pra saber se tá tudo bem") |
| Ficha do aluno / cargas / evolução | `CoachStudentDetailView` (views.py:377) | `/public-workouts/alunos/<account_id>/` | Versões do programa, gráfico de evolução por movimento (`load_chart_points`), histórico de carga, gerar novo rascunho de IA (reaproveita `generate_ai_draft_for_subscription` — **decisão explícita do Renan: nunca editor manual linha a linha aqui**) |
| Analytics | `CoachAnalyticsView` (views.py:350) | `/treinos/coach` | Adesão, uso do app no celular, execução de sessão, carga/RIR, horário, com decisão sugerida no topo (`coach_analytics.py`) |

Todas cobertas por teste: `tests/test_public_workout_coach_dashboard.py`,
`tests/test_public_workout_coach_analytics.py`.

**Não confundir com `access/roles/coach.py`** — é um papel diferente
(coach de aula/presença do box, sistema de Roles/Membership do OctoBox).
`public_workouts` não usa esse sistema (ver docstring de `staff_auth.py`):
Curva não tem Box/Membership, as únicas contas internas vêm de
`PublicWorkoutStaffCredential`.

### 1.2 Essas telas HOJE não são PWA

`templates/public_workouts/coach_roster.html`, `coach_analytics.html`,
`coach_student_detail.html` são HTML solto (sem `{% extends %}`), cada
um com seu `<!DOCTYPE html>` próprio, CSS `account.css` + `staff_ops.css`,
navbar simples (`curva-ops-topbar`/`curva-ops-nav`). **Sem** manifest,
sem service worker, sem ícone de app, sem install prompt.

Comparar com o PWA do aluno (`templates/public_workouts/_base.html` +
`PublicWorkoutManifestView`/`PublicWorkoutServiceWorkerView` em
`student_app/views/public_workout_pwa.py`): manifest por plano, ícones
192/512/maskable, `theme-color`, install prompt inline, service worker
**offline-first** completo (cache de treino guiado, IndexedDB, push de
fim-de-descanso — ver `docs/decisions/0003-curva-rest-alert-worker.md`).

Essa complexidade offline existe porque o aluno treina na academia sem
sinal. **O treinador não tem esse problema** — ele consulta dados
online. Doutrina oficial do OctoBox mobile confirma o padrão certo pra
esse caso (`docs/architecture/octobox-mobile-architecture.md`, autoridade
alta): *"o PWA pode registrar service worker mínimo para shell e
experiência de instalação, mas não deve assumir responsabilidade por
operar dados de negócio offline."* — vale pro app do treinador tanto
quanto vale pra Grade de Aulas.

### 1.3 Push notification já existe — só pro aluno

- `PublicWorkoutPushSubscription` (models.py:675): FK só para
  `PublicWorkoutAccount` (aluno), nunca para staff.
- `public_workouts/push.py`: `subscribe()` (valida endpoint/host/VAPID),
  `send()`, `notify_account()`.
- `public_workouts/outbox.py`: outbox transacional (`PublicWorkoutOutboxMessage`),
  drenada por `drain_public_workout_outbox` (comando + timer systemd de
  1 min, ver `infra/hostgator-vps/systemd/octobox-public-workout-outbox.service`).
- **O gatilho que eu preciso já existe:** `training_sessions.py:192-202`
  — quando a sessão do aluno termina como `completed` (não `partial`),
  já enfileira `TOPIC_TRAINING_COMPLETED`, que `_dispatch` entrega como
  push **pro aluno** ("Treino concluído — Sua sessão foi registrada").
  Esse é exatamente o ponto de "aluno finalizou o treino" — só falta
  avisar o treinador no mesmo lugar.
- **Padrão já estabelecido para "mesmo evento, destinatário extra":**
  `public_workouts/billing.py:231-247` enfileira **duas** mensagens de
  outbox pro mesmo evento (`TOPIC_STAFF_NEW_SUBSCRIPTION` +
  `TOPIC_CLIENT_SUBSCRIPTION_ACTIVE`), com o comentário explícito "Mesmo
  evento, segunda mensagem". `_dispatch` de `TOPIC_STAFF_NEW_SUBSCRIPTION`
  também já resolve "múltiplos destinatários, sucesso parcial conta como
  entregue" (`outbox.py:93-107`). **Esse é o molde a copiar**, não um
  padrão novo.

## 2. Decisões de arquitetura

### D1 — PWA do treinador: shell leve, sem offline-first

Criar um shell PWA próprio pro mundo staff da Curva, análogo ao do
aluno mas deliberadamente mais simples:

- **Novo `CoachManifestView`** (paralelo a `PublicWorkoutManifestView`,
  `student_app/views/public_workout_pwa.py:234`), manifest único (não
  por plano): nome "Curva · Treinador", `start_url` = roster,
  `display: standalone`. **Ícone: decisão confirmada — reaproveitar o
  ícone OctoBox que já existe**, sem criar asset novo. Ele já é
  compartilhado entre o "OctoBox Aluno" (`student_app/views/base.py:41-43`,
  `STUDENT_APP_ICON_192/512/MASKABLE_512`) e o PWA por plano da Curva
  (`student_app/views/public_workout_pwa.py:91-93`, literalmente
  `PUBLIC_WORKOUT_ICON_192 = STUDENT_APP_ICON_192` etc.) — arquivos em
  `static/images/student-app-icon-192.png`, `-512.png`,
  `-maskable-512.png`, `-apple-touch-icon.png`, `.svg`. O manifest do
  treinador importa essas mesmas constantes, não duplica os arquivos.
- **Novo `CoachServiceWorkerView`**: service worker **sem handler de
  `fetch`** — só `install`/`activate`/`push`/`notificationclick`. Isso
  elimina de propósito o problema de "scope" (um SW só intercepta
  requisições de páginas que ele controla via `fetch`; sem esse handler,
  não há cache nem interceptação de navegação pra colidir com o SW por
  plano do aluno em `/renan/<slug>/`). Registrar em escopo `/` (servido
  na raiz, ex. `/coach-sw.js`) é seguro justamente por isso.
- **Novo template base** `templates/public_workouts/coach/_base.html`:
  carrega manifest + meta tags de PWA + registra o SW + install prompt
  (reaproveitar o script inline de `_base.html` do aluno, adaptado).
  `coach_roster.html`, `coach_student_detail.html`, `coach_analytics.html`
  passam a `{% extends %}` esse base em vez de repetir o `<html>` cada
  um — remove duplicação e dá o nav comum.
- **Nav do app**: continua os 3 links que já existem na topbar
  (Alunos / Analytics / Fila de ativação) — já é a navegação certa,
  só falta o invólucro de app.

**Por que não copiar o SW do aluno:** aquele SW resolve um problema que
o treinador não tem (treino sem sinal na academia). Copiá-lo importaria
complexidade de cache/IndexedDB que não tem o que cachear aqui — mais
código pra manter sem ganho. Doutrina oficial do OctoBox mobile já bate
com essa decisão (seção 1.2).

**Trade-off aceito:** sem offline, o app do treinador exige internet
pra abrir — aceitável, é o mesmo requisito que ele já tem hoje abrindo
essas páginas no navegador.

### D2 — Notificação "aluno finalizou o treino": segunda mensagem na outbox existente

**Não** criar uma fila/outbox nova. Replicar o molde de
`billing.py:231-247`:

1. **Novo modelo** `PublicWorkoutStaffPushSubscription` — mesma forma de
   `PublicWorkoutPushSubscription` (endpoint único, `subscription` JSON,
   `user_agent`, `revoked_at`, `last_error`, `last_push_sent_at`), mas
   `FK` pra `PublicWorkoutStaffCredential` em vez de `PublicWorkoutAccount`.
   Mundo staff continua separado do mundo aluno (mesma régua de
   `staff_auth.py`: Curva não reaproveita identidade de aluno pro staff
   nem vice-versa).
2. **Novo tópico** `TOPIC_STAFF_TRAINING_COMPLETED` em `outbox.py`.
3. Em `training_sessions.py:197-202`, ao lado do `enqueue_outbox` que já
   existe pro aluno, **enfileirar uma segunda mensagem** com o novo
   tópico — mesmo evento, mesmo commit, chave de idempotência
   independente (`topic:aggregate_type:aggregate_id:v1`, já não colide
   porque o tópico entra na chave). **Diferença em relação ao fluxo do
   aluno:** o `enqueue_outbox` do aluno só roda quando `not partial`
   (`training_sessions.py:194`); o novo, do staff, roda nos dois casos
   (`partial` e `completed`) — então esse segundo `enqueue_outbox` fica
   fora do `if not partial` que envolve o primeiro, cobrindo as duas
   saídas da função.
4. **Novo `_dispatch` branch**: busca a sessão, monta "{aluno} terminou
   o treino" (ou "{aluno} encerrou o treino como parcial" quando
   `outcome == 'partial'` — **decisão confirmada: avisa nos dois
   casos**, completo e parcial, com texto/tag diferentes pra você
   distinguir de cara na notificação) + link direto pra
   `CoachStudentDetailView` daquele aluno
   (`/public-workouts/alunos/<account_id>/`), envia pra **todas** as
   `PublicWorkoutStaffPushSubscription` ativas (broadcast — hoje só
   Renan/Giovanna, sem atribuição de aluno por treinador: fase
   multi-profissional ainda não chegou, ver
   `docs/plans/curva-influencer-acquisition-and-commission-plan.md`).
   Sucesso parcial conta como entregue, mesmo critério de
   `TOPIC_STAFF_NEW_SUBSCRIPTION` (`outbox.py:93-107`).
5. **Novo `push.py`**: `notify_staff(*, title, body, url, tag)` análogo
   a `notify_account`, e `subscribe_staff(*, username, data, user_agent)`
   análogo a `subscribe()`. A validação de endpoint/host (SSRF-safe,
   `push.py:34-73`) é extraída pra um helper privado compartilhado em
   vez de duplicada — é código sensível de segurança, não deve ter duas
   cópias para divergirem depois.
6. **Nova view** `CoachPushSubscriptionView` (POST assina / DELETE
   revoga), gated por `CurvaStaffLoginRequiredMixin`, resolvendo a
   credencial pelo `SESSION_KEY` da sessão staff — sem a complexidade de
   "identity_verified" do aluno (`student_app/views/public_workout_push.py`),
   porque o staff já passou por login de usuário/senha, não magic link.
7. Botão "ativar avisos" na tela do app do treinador (mesmo padrão visual
   do botão do aluno), registrando a subscription do navegador e
   chamando essa view.

**Por que não é uma mensagem só pros dois destinatários:** dispatch
único faria uma falha de um lado reenviar pro outro lado também (o
aluno já recebeu, teria push duplicado se a entrega ao treinador
falhasse e o retry rodasse de novo). Duas mensagens independentes —
cada uma com seu próprio retry/idempotência — é o padrão que o próprio
projeto já usa (`billing.py`) exatamente pra esse caso.

### D3 — Sessão mais longa no celular (confirmado)

Hoje `CurvaStaffLoginView` (views.py:96-106) já estende a sessão pra 8h
no login (comentário explícito: 30min do admin OctoBox é curto demais
pra Renan/Giovanna deixarem a tela aberta no dia). Pra um app que abre
e fecha várias vezes ao longo da semana no celular, 8h ainda pede login
~diário. A doutrina de mobile do OctoBox pede "sessão persistente por
dispositivo confiável" para uso recorrente.

**Decisão confirmada com o Renan:** mantém o login por **usuário e
senha** (`PublicWorkoutStaffCredential`, `/login/curva/`) — não troca
para link mágico por e-mail (esse é o mecanismo do aluno,
`PublicWorkoutLoginToken`, e ficaria separado de propósito, como hoje).
Só estende a duração da sessão **de 8h para 30 dias** nesse login
específico (`set_expiry`), mantendo `cycle_key()` no login (já existe)
e revogação imediata via `is_active=False` na credencial (já existe,
`is_staff_authenticated` revalida a cada request — desativar a linha
no Admin derruba a sessão na próxima requisição mesmo com os 30 dias).
**Não** importar login social (Google/Apple) — essa parte da doutrina
é para o público amplo do OctoBox; aqui são 2 contas conhecidas com
senha própria, trocar pra OAuth seria complexidade sem ganho real.

## 3. Fora de escopo (de propósito)

- **Não** recriar roster/ficha/analytics — já existem, já testados.
- **Não** usar `access/roles/coach.py` nem `Membership`/`Box` — mundo
  errado pra Curva.
- **Não** dar ao treinador um editor manual de treino — decisão já
  tomada (reaproveitar `generate_ai_draft_for_subscription`).
- **Não** clonar o service worker offline-first do aluno.
- **Não** vazar a existência de IA/agente pra superfície do aluno —
  essa feature é 100% do lado staff (ver memória
  `curva-ia-invisivel-ao-aluno`); nada aqui toca copy do aluno.

## 4. Riscos e pontos a validar

1. **Critério de instalabilidade sem `fetch` handler**: Chrome atual
   não exige handler de `fetch` pra considerar o PWA instalável, mas
   isso merece confirmação num celular real antes de fechar (passo de
   verificação abaixo) — se algum navegador-alvo exigir, adiciona-se um
   `fetch` passthrough trivial (`event.respondWith(fetch(event.request))`)
   sem implicar cache.
2. **Resolvido — `partial` também notifica.** Confirmado com o Renan:
   a notificação do staff dispara em `completed` **e** em `partial`
   (diferente do push do aluno, que continua só em `completed`).
3. **Broadcast pra todo staff ativo**: hoje são 2 pessoas (Renan,
   Giovanna) sem atribuição de aluno por treinador — broadcast está
   correto agora, mas vai precisar de filtro por "aluno pertence a qual
   profissional" quando a fase multi-profissional chegar. Não resolver
   isso agora (YAGNI), só deixar registrado aqui pra não surpreender
   depois.
4. **Resolvido — ícone/nome do app.** Reaproveita o ícone OctoBox já
   existente (`STUDENT_APP_ICON_192/512/MASKABLE_512`), sem asset novo.
   Nome "Curva · Treinador" (ajustável, é só string no manifest).
5. **Verificado nesta revisão — detalhe de implementação que quebraria
   em silêncio.** `outbox.py._dispatch` só entra no ramo de push se o
   tópico estiver na tupla do topo
   (`if message.topic in (TOPIC_TRAINING_COMPLETED, TOPIC_PUSH_WELCOME, TOPIC_PROGRAM_PUSH_READY):`).
   `TOPIC_STAFF_TRAINING_COMPLETED` **precisa entrar nessa tupla**,
   senão cai no `raise RuntimeError('topico de outbox desconhecido')`
   no fim da função e a mensagem fica morta na fila. O guard do novo
   `enqueue_outbox` também precisa manter `configured()` e "existe
   `PublicWorkoutStaffPushSubscription` ativa" — só tirar o `not
   partial`; sem esses dois, toda sessão completada numa tenant sem
   push configurado criaria uma mensagem fadada a morrer após
   `MAX_ATTEMPTS`, por nada.
6. **Verificado nesta revisão — simplificação real.** `push.send()` já
   é genérico (não referencia `.account` em nenhum lugar) — não precisa
   de um `send_staff` separado, só `notify_staff()` (o loop de
   destinatários) e `subscribe_staff()` (get_or_create com
   `PublicWorkoutStaffPushSubscription`).
7. **Verificado nesta revisão — risco de scope do SW removido.** Push e
   `notificationclick` não dependem do scope do service worker
   (`clients.openWindow(url)` abre qualquer URL do mesmo domínio); scope
   só decide qual página detecta "instalável", e isso só precisa
   acontecer no roster. Não é mais necessário o SW cobrir `/treinos/coach`.
8. **Verificado nesta revisão — CSRF.** A view de subscribe do aluno
   (`student_app/views/public_workout_push.py`) **não é isenta** de
   CSRF — o front-end manda `X-CSRFToken` lendo o cookie `csrftoken`
   (`static/js/public_workouts/workout-push.js:25,142`). A view nova do
   staff precisa do mesmo padrão no JS, ou o POST volta 403.
9. **Verificado nesta revisão — não bloqueia.** A sessão fica em Redis
   dedicado (`SESSION_ENGINE` = cache, alias próprio sem
   `KEY_FUNCTION`/particionamento por tenant — `config/settings/base.py:232`).
   30 dias é só TTL de uma chave; o único risco residual é o Redis
   despejar por memória sob pressão (política LRU), não um teto de
   prazo embutido.
10. **Verificado nesta revisão — não bloqueia, pré-requisito já
    conhecido.** `PUBLIC_WORKOUT_PUSH_ALLOWED_HOSTS` existe em
    `.env.example` mas vem vazio — precisa estar configurado (mesmo
    valor que já serve o push do aluno, ex. hosts do FCM/APNs web push)
    pra testar de ponta a ponta. Não é exigência nova desta feature.
11. **Edge case aceito, não é bug.** `endpoint` é único dentro de cada
    tabela (`PublicWorkoutPushSubscription` e
    `PublicWorkoutStaffPushSubscription`), mas não entre as duas. Se o
    mesmo navegador assinar os dois mundos (ex. Renan testando como
    aluno no mesmo aparelho), ficam dois registros independentes —
    sem conflito, dois canais de notificação sem relação um com o
    outro.

## 5. Plano de implementação (fases)

**Fase 1 — modelo e outbox (sem UI ainda)**
- Migration: `PublicWorkoutStaffPushSubscription`.
- `push.py`: extrair validação compartilhada, `subscribe_staff`, `notify_staff`.
- `outbox.py`: `TOPIC_STAFF_TRAINING_COMPLETED` + branch em `_dispatch`.
- `training_sessions.py`: segunda chamada de `enqueue_outbox`.
- Testes espelhando `public_workouts/test_curva_push.py`.

**Fase 2 — endpoint de inscrição**
- `CoachPushSubscriptionView` (POST/DELETE) + rota em `public_workouts/urls.py`.
- Botão "ativar avisos" na UI do treinador.

**Fase 3 — shell PWA**
- `CoachManifestView` + `CoachServiceWorkerView` + rotas.
- Ícones: reaproveitar `STUDENT_APP_ICON_192/512/MASKABLE_512` (sem
  asset novo).
- `templates/public_workouts/coach/_base.html`; migrar os 3 templates
  existentes pra estender esse base.
- Install prompt (reaproveitar JS do `_base.html` do aluno, adaptado).

**Fase 4 — sessão mais longa (D3, confirmado)**
- `set_expiry` de 8h → 30 dias no login staff (usuário+senha continua
  igual, só a duração da sessão muda).

**Fase 5 — verificação end-to-end**
- Instalar o app no celular real (Android e iPhone — o iOS tem
  particularidades de push já documentadas em
  `docs/decisions/0003-curva-rest-alert-worker.md` e
  `docs/runbooks/curva-push-operations.md`, vale reler antes de testar).
- Confirmar push chega com app fechado/tela bloqueada.
- Confirmar deep link da notificação abre a ficha certa do aluno.
- Rodar a suíte existente (`test_public_workout_coach_dashboard.py`,
  `test_public_workout_coach_analytics.py`, `test_curva_push.py`) sem
  regressão.

## 6. Pendências

Nenhuma — as três decisões abertas (notificar em `partial` também,
ícone/nome do app, duração da sessão) foram confirmadas com o Renan em
2026-12-04. Pronto para implementar a partir da Fase 1.

## 7. Execução em paralelo (dois agentes, sem sobreposição de arquivo)

As Fases 1 e 3 **não tocam nenhum arquivo em comum** — só a integração
final (rotas e os 3 templates existentes) é compartilhada, e essa fica
de fora dos dois agentes de propósito, feita depois, sequencial.

**Grupo A — backend (outbox/push/sessão).** Arquivos:
- `public_workouts/models.py` (novo `PublicWorkoutStaffPushSubscription`)
- migration nova — **gerar com `makemigrations`**, não numerar à mão
  (a última na `main` é `0052_program_open.py`,
  mas isso pode mudar até a hora de rodar)
- `public_workouts/push.py`: extrair a validação de endpoint/host
  (linhas 34-59 de hoje) pra um helper privado compartilhado; adicionar
  `subscribe_staff()` e `notify_staff()` — **`send()` não precisa
  mudar, já é genérico** (seção 4, ponto 6)
- `public_workouts/outbox.py`: novo tópico `TOPIC_STAFF_TRAINING_COMPLETED`
  **incluído na tupla do topo de `_dispatch`**, junto com
  `TOPIC_TRAINING_COMPLETED`/`TOPIC_PUSH_WELCOME`/`TOPIC_PROGRAM_PUSH_READY`
  (seção 4, ponto 5 — sem isso a mensagem morre como "tópico
  desconhecido")
- `public_workouts/training_sessions.py`: segundo `enqueue_outbox`, fora
  do `if not partial`, mas mantendo `configured()` e "existe
  `PublicWorkoutStaffPushSubscription` ativa" como guard
- a única linha de `public_workouts/views.py:105` (`set_expiry`)
- um teste novo `public_workouts/test_curva_staff_push.py` espelhando
  `public_workouts/test_curva_push.py`, cobrindo `completed` e `partial`

**Não toca** `urls.py` nem nenhum template.

**Grupo B — shell PWA do treinador.** Arquivos, todos novos (zero
sobreposição com o Grupo A): `public_workouts/coach_pwa.py`
(`CoachManifestView`/`CoachServiceWorkerView`, molde em
`student_app/views/public_workout_pwa.py:234-270`, reaproveitando
`STUDENT_APP_ICON_192/512/MASKABLE_512`), `templates/public_workouts/coach/_base.html`
(molde em `templates/public_workouts/_base.html:1-134`, install-prompt
adaptado das linhas 38-125, **sem** a parte offline/IndexedDB), e o
conteúdo do service worker mínimo (só `install`/`activate`/`push`/
`notificationclick`, sem `fetch`). **Não toca** `urls.py`, nem
`views.py`, nem os 3 templates `coach_roster.html`/
`coach_student_detail.html`/`coach_analytics.html` — produz o shell
novo pronto pra ser adotado na integração.

**Integração (sequencial, depois que A e B terminam — feita por mim, não
por agente):** registrar as rotas novas em `public_workouts/urls.py`
(manifest, sw, e a nova `CoachPushSubscriptionView` que usa as funções
do Grupo A), migrar os 3 templates existentes pra
`{% extends 'public_workouts/coach/_base.html' %}`, adicionar o botão
"ativar avisos" com o mesmo padrão de CSRF de
`static/js/public_workouts/workout-push.js:25,142` (manda
`X-CSRFToken` lendo o cookie `csrftoken` — a view não é isenta de
CSRF, seção 4 ponto 8), e rodar a suíte completa (`test_curva_staff_push.py`
novo + `test_curva_push.py`, `test_public_workout_coach_dashboard.py`,
`test_public_workout_coach_analytics.py` existentes) pra confirmar zero
regressão.
