<!-- ARQUIVO: lição 0004 — SET search_path passou a aparecer na contagem de queries. -->
# 0004 — O `SET search_path` por query sempre existiu; o django-tenants 4.x só o tornou visível

- **date:** 2026-12-23
- **area:** `conftest.py:108`, `requirements.txt:2`, `config/settings/base.py:558`
- **status:** active

## O que mudou
Django 6.0.11 → 6.1.4 e django-tenants 3.10.1 → 4.1.3. Os orçamentos de query ficaram como estavam:
o `conftest.py` tira o `SET search_path` da captura. `TENANT_LIMIT_SET_CALLS` continua desligado.

## Por quê
Depois do bump, a contagem de queries quase dobrou e pareceu que o django-tenants passara a emitir mais
`SET`. O `log_statement=all` do Postgres mostrou o contrário: a 3.10.1 já enviava um `SET` antes de cada
query, por um cursor cru do psycopg3 que `CaptureQueriesContext` não enxerga. A 4.x usa o cursor do Django.

A 3.x também ficou para trás em segurança: as correções publicadas entre outubro e dezembro de 2026
(injeção de SQL por `schema_name`, acesso entre tenants) só existem na 4.x.

## Lição / padrão reutilizável
Contagem de queries do Django não é o tráfego do banco. Antes de subir orçamento ou ligar flag porque "a lib
passou a emitir mais queries", compare o log do servidor nas duas versões.
