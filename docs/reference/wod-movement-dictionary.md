# WOD Movement Dictionary

Dicionário canônico de movimentos para o parser de Smart Paste.

**Regras:**
- `slug` é o identificador técnico (snake_case, imutável).
- `aliases` são todas as formas que coaches usam em texto livre (PT-BR, EN, abreviações).
- Match é case-insensitive, ignora acentos.
- O nome casa inteiro ou com sobras inofensivas ("com halter", "sincro", "cada lado"). Palavra a mais que pode ser
  outro exercício ("ring row", "agachamento frontal") exige alias próprio: sem ele, a linha vira pergunta na conferência.
- Plural ("lunges", "flexões") e um erro de digitação em nome longo ("dedlift") são aceitos sem alias.
- "agachamento" ou "squat" sem carga nem séries, fora de Força e Skill, é lido como `air_squat`.
- Se nada casar, a linha vai para a IA (quando ligada) ou para a conferência do coach.

---

## Formato

```
slug | aliases (separados por vírgula)
```

---

## Movimentos Olímpicos e Derivados

| slug | aliases |
|---|---|
| `power_snatch` | power snatch, p snatch, p.snatch, psnatch |
| `squat_snatch` | squat snatch, sqt snatch, full snatch, snatch, arranco |
| `hang_power_snatch` | hang power snatch, hang p snatch, hps |
| `hang_squat_snatch` | hang squat snatch, hang snatch, h snatch |
| `muscle_snatch` | muscle snatch |
| `snatch_pull` | snatch pull, puxada de arranco |
| `overhead_squat` | overhead squat, ohs, ovh squat, agachamento overhead, agachamento de arranco |
| `snatch_balance` | snatch balance, s balance, sn balance |
| `power_clean` | power clean, p clean |
| `squat_clean` | squat clean, sqt clean, full clean, clean |
| `hang_squat_clean` | hang squat clean, hang clean, h clean, hsc |
| `hang_power_clean` | hang power clean, hpc |
| `muscle_clean` | muscle clean |
| `clean_pull` | clean pull, puxada de clean |
| `clean_and_jerk` | clean and jerk, clean jerk, clean & jerk, c&j, c & j, cj, arremesso |
| `push_jerk` | push jerk, p jerk |
| `split_jerk` | split jerk, s jerk |
| `push_press` | push press, pp, push pr |
| `shoulder_press` | shoulder press, press, strict press, military press, militar press, press militar, sho press, desenvolvimento, desenvolvimento de ombro, desenvolvimento militar |
| `shoulder_to_overhead` | shoulder to overhead, ground to overhead, s2oh, sto, s to oh, s2o, g2oh |

---

## Ginástica / Calistenia

| slug | aliases |
|---|---|
| `pull_up` | pull up, pull-up, pullup, pu, kipping pull up, butterfly pull up, barra fixa |
| `strict_pull_up` | strict pull up, strict pu, str pull up, barra fixa estrita |
| `chest_to_bar` | chest to bar, c2b, ctb, chest to bar pull up, peito na barra |
| `ring_row` | ring row, remada na argola, remada nas argolas, remada invertida, inverted row |
| `jumping_pull_up` | jumping pull up |
| `bar_muscle_up` | bar muscle up, bmu, bar mu, muscle up na barra |
| `ring_muscle_up` | ring muscle up, rmu, ring mu, muscle up na argola, muscle up nas argolas |
| `push_up` | push up, push-up, pushup, flexão, flexao, flexão de braço |
| `hand_release_push_up` | hand release push up, hrpu, hr push up, push up hand release |
| `strict_push_up` | strict push up, str push up |
| `hollow_rock` | hollow rock, hollow body rock, hollow |
| `hollow_hold` | hollow hold, hollow body hold, canoa |
| `arch_hold` | arch hold, arch rock, superman hold |
| `v_up` | v up, v-up, vup, canivete, abdominal canivete |
| `sit_up` | sit up, sit-up, situp, abmat sit up, abdominal |
| `rowing_sit_up` | abdominal remador, remador, abdominal remada |
| `russian_twist` | russian twist, giro russo, abdominal russo |
| `leg_raise` | leg raise, elevação de pernas, elevação de perna, infra, abdominal infra |
| `hanging_knee_raise` | hanging knee raise, knee raise, hkr |
| `flutter_kick` | flutter kick |
| `toes_to_bar` | toes to bar, t2b, ttb, toes 2 bar, toe to bar, pé na barra, pés na barra |
| `strict_toes_to_bar` | strict toes to bar, strict t2b, str t2b |
| `knees_to_elbow` | knees to elbow, k2e, kte |
| `handstand_push_up` | handstand push up, hspu, handstand pu, hpu, flexão de cabeça para baixo |
| `strict_handstand_push_up` | strict handstand push up, strict hspu, str hspu |
| `handstand_walk` | handstand walk, hsw, hw, caminhada em parada de mão, andar de parada de mão |
| `handstand_hold` | handstand hold, handstand, parada de mão, hs hold |
| `shoulder_tap` | shoulder tap, toque no ombro |
| `ring_dip` | ring dip, rd, dip na argola, dip nas argolas |
| `bar_dip` | bar dip, dip, paralela |
| `box_dip` | box dip, box dips, dip no banco, dips no banco, dip na caixa, dips na caixa, tríceps banco, tríceps no banco |
| `kipping_swing` | kipping swing, kipping, kip swing, kip |
| `rope_climb` | rope climb, rc, subida na corda, subida de corda, subir na corda |
| `legless_rope_climb` | legless rope climb, leg less rope climb, leg less, legless |
| `l_sit` | l sit, l-sit |
| `pistol_squat` | pistol squat, pistol, pistol sq |
| `air_squat` | air squat, agachamento livre sem carga, agachamento sem carga, agachamento no ar, bodyweight squat |
| `jump_squat` | jump squat, squat jump, jumping squat, agachamento com salto, agachamento saltando |
| `wall_sit` | wall sit, cadeirinha, isometria na parede |

---

## Levantamento / Força

| slug | aliases |
|---|---|
| `back_squat` | back squat, agachamento, agachamento livre, agachamento costas, agachamento nas costas, squat, bs |
| `front_squat` | front squat, front sq, fs, agachamento frontal, agachamento na frente |
| `box_squat` | box squat, agachamento na caixa, agachamento no banco |
| `bulgarian_split_squat` | bulgarian split squat, bulgarian squat, agachamento búlgaro, afundo búlgaro, búlgaro, split squat |
| `deadlift` | deadlift, dl, levantamento terra, terra |
| `romanian_deadlift` | romanian deadlift, rdl, stiff, stiff leg deadlift, terra romeno, levantamento terra romeno |
| `sumo_deadlift` | sumo deadlift, sumo dl, terra sumô, levantamento terra sumô |
| `sumo_deadlift_high_pull` | sumo deadlift high pull, sdhp, sdlhp |
| `good_morning` | good morning, bom dia |
| `bent_over_row` | bent over row, barbell row, bor, remada curvada, remada, remada unilateral, remada baixa |
| `floor_press` | floor press |
| `bench_press` | bench press, supino, supino reto, bench |
| `overhead_press` | overhead press, ohp |
| `lunge` | lunge, lunges, front lunge, back lunge, reverse lunge, forward lunge, walking lunge, step lunge, afundo, passada, avanço, avanço andando |
| `front_rack_lunge` | front rack lunge |
| `overhead_lunge` | overhead lunge, oh lunge, ohl, overhead walking lunge, oh walking lunge, avanço overhead |
| `jumping_lunge` | jumping lunge, jump lunge, lunge jump, avanço com salto |
| `side_lunge` | side lunge, lateral lunge, afundo lateral, avanço lateral |
| `goblet_squat` | goblet squat, goblet |
| `thruster` | thruster, thrusters |
| `wall_ball` | wall ball, wallball, wall ball shot, wb, wbs, wall boll |
| `dumbbell_snatch` | dumbbell snatch, db snatch, haltere snatch, snatch com halter, snatch halter |
| `dumbbell_clean` | dumbbell clean, db clean, clean com halter |
| `devil_press` | devil press, devils press |
| `man_maker` | man maker |
| `cluster` | cluster, squat clean thruster |
| `farmer_carry` | farmer carry, farmers carry, farmer walk, farmers walk, caminhada do fazendeiro |
| `front_rack_carry` | front rack carry |
| `overhead_carry` | overhead carry |
| `sandbag_carry` | sandbag carry, bag carry |
| `sled_push` | sled push, empurrar trenó, trenó |
| `sled_pull` | sled pull, puxar trenó |
| `box_step_over` | box step over, step over |

---

## Kettlebell

| slug | aliases |
|---|---|
| `kettlebell_swing` | kettlebell swing, kbs, kb swing, swing |
| `kettlebell_swing_american` | kbs american, kbs a, american kb swing, american swing, kb swing americano, kbs am |
| `kettlebell_swing_russian` | kbs russian, kbs r, russian kb swing, russian swing, kb swing russo |
| `kettlebell_press` | kettlebell press, kb press |
| `turkish_get_up` | turkish get up, tgu, turco |
| `kettlebell_snatch` | kettlebell snatch, kb snatch |
| `kettlebell_clean` | kettlebell clean, kb clean |

---

## Cardio / Monoestrutural

| slug | aliases |
|---|---|
| `run` | run, corrida, rum, correr, running, trote, trotar |
| `row` | row, remo, rower, rowing, remo ergômetro |
| `bike` | bike, bicicleta, assault bike, air bike, airbike, echo bike, bike erg, bikeerg, assault |
| `ski` | ski, skierg, ski erg |
| `double_under` | double under, du, double-under, dubs, corda dupla, salto duplo, pulo duplo de corda |
| `single_under` | single under, su, pular corda, corda simples, pulo de corda, pulo de corda simples, pulo simples de corda, salto simples, corda |
| `burpee` | burpee, burpees, burpe |
| `burpee_over_bar` | burpee over bar, burpee over the bar, burpee over barbell, bob, burpee ob, burpee por cima da barra, bar facing burpee, bfb |
| `burpee_box_jump_over` | burpee box jump over, bbjo |
| `burpee_box_jump` | burpee box jump, burpee b jump, bbj |
| `burpee_broad_jump` | burpee broad jump |
| `burpee_pull_up` | burpee pull up |
| `burpee_to_target` | burpee to target, burpee com alvo |
| `box_jump` | box jump, bj, salto no caixote, salto na caixa, salto no caixa, pulo na caixa |
| `box_jump_over` | box jump over, bjo, salto por cima, salto por cima da caixa |
| `step_up` | step up, step-up, box step up, step box, step na caixa, subida na caixa, subida no caixote, subida no banco |
| `broad_jump` | broad jump, salto horizontal |
| `shuttle_run` | shuttle run, shouttle run, shuttle, sr, vai e vem |
| `wall_walk` | wall walk, wall walks, ww |
| `bear_crawl` | bear crawl, arrastar, andar de urso, caminhada do urso |
| `jumping_jack` | jumping jack, polichinelo |
| `mountain_climber` | mountain climber, escalador, alpinista |
| `high_knees` | high knees, high knee, joelho alto, skipping, corrida estacionária |
| `butt_kick` | butt kick, calcanhar no glúteo |
| `inchworm` | inchworm, inch worm, minhoca |
| `tuck_jump` | tuck jump, salto grupado |

---

## Outros / Acessórios

| slug | aliases |
|---|---|
| `ghd_sit_up` | ghd sit up, ghd, ghd su |
| `back_extension` | back extension, be, extensão lombar |
| `plank` | plank, prancha, prancha frontal, plank hold |
| `side_plank` | side plank, prancha lateral |
| `bird_dog` | bird dog |
| `dead_bug` | dead bug |
| `superman` | superman |
| `band_pull_apart` | band pull apart, bpa |
| `face_pull` | face pull, fp |
| `hip_thrust` | hip thrust, ht |
| `glute_bridge` | glute bridge, gb, ponte glúteo |
| `calf_raise` | calf raise, panturrilha, elevação de panturrilha |
| `lateral_raise` | lateral raise, lr, elevação lateral |
| `curl` | curl, bicep curl, biceps curl, rosca, rosca direta, rosca bíceps |
| `tricep_extension` | tricep extension, triceps, tríceps, tríceps testa, tríceps francês |

---

## Notas do parser

### Abreviações de carga

| Padrão no texto | Interpretação |
|---|---|
| `40/25` | carga masculino/feminino em kg |
| `65%` | porcentagem do RM |
| `70%` | porcentagem do RM |
| `Semana 2` | contexto de progressão (não é carga) |

### Formatos de set/rep

| Padrão | Significado |
|---|---|
| `3x` | 3 rounds do bloco |
| `7 rounds` | 7 rounds do bloco |
| `21/15/9` | formato piramidal (3 sub-rounds com reps decrescentes) |
| `Emom 20m` | Every Minute on the Minute, 20 minutos |
| `Amrap 16m` | As Many Rounds As Possible, 16 minutos |
| `A cada 30s por 15 x` | intervalo de 30s, 15 repetições |
| `10m`, `14m`, `15m` | timecap em minutos |

### Formato de letra para Emom

```
A 6 push jerk   → bloco A, 6 reps, movimento push jerk
B 10 a 12 t2b   → bloco B, 10-12 reps, movimento toes_to_bar
C 5 Hang clean  → bloco C, 5 reps, movimento hang_squat_clean
D 2 RC          → bloco D, 2 reps, movimento rope_climb
E rest          → bloco E, descanso (nenhum movimento)
```

### Aliases ambíguos

| Texto | Resolve para | Observação |
|---|---|---|
| `rum` | `run` | Erro de digitação comum (mobile BR) |
| `t2b` | `toes_to_bar` | Não confundir com `knees_to_elbow` |
| `bob` | `burpee_over_bar` | Contexto: "cada quebra 3 BOB" = penalidade |
| `rc` | `rope_climb` | Dentro de bloco Emom |
| `bjo` | `box_jump_over` | PT-BR abreviado |
| `bmu` / `25 pull up` | `bar_muscle_up` / `pull_up` | Separados por `/` = alternativa Rx vs scaled |
| `s balance` | `snatch_balance` | Abreviação de "snatch balance" |
| `corda` | `single_under` | "subida na corda" → `rope_climb`; "corda dupla" → `double_under` |
| `muscle up` | nenhum | Pode ser na barra ou na argola: o coach escolhe na conferência |
| `kbs a` | `kettlebell_swing_american` | `a` = american, distingue de russian |
| `hspu` | `handstand_push_up` | `strict hspu` → `strict_handstand_push_up` |
| `wall boll` | `wall_ball` | Erro de digitação comum |

---

## Manutenção

- Adicionar novo slug: inserir linha na seção correta + adicionar aliases conhecidos.
- Nunca remover slug — marcar como `deprecated: true` e manter aliases para retrocompatibilidade.
- Novos aliases descobertos em revisões da IA: adicionar aqui para que a leitura resolva sozinha na próxima vez.
- Revisão trimestral: checar slugs sem aliases PT-BR e adicionar.
