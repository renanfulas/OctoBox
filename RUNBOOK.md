# OctoBox Operations Runbook (Manual de Operações) 📖

Este guia contém os procedimentos operacionais para manter o OctoBox seguro, performático e resiliente após o endurecimento (Hardening).

## 🛡️ Segurança e Segredos

### 1. Rotação de Chaves
- **DJANGO_SECRET_KEY**: Nunca use a chave padrão de desenvolvimento. No deploy, gere uma nova:
  ```bash
  python -c 'import secrets; print(secrets.token_urlsafe(50))'
  ```
- **ADMIN_INIT_PASSWORD**: Se precisar reinicializar o sistema via `/api/system/init`, verifique se o segredo no `.env` foi alterado após o primeiro uso.

### 2. Scanners de CI/CD
O projeto está configurado com GitHub Actions (`security-scanners.yml`) que rodam:
- **Bandit**: Análise estática do código em busca de vulnerabilidades (ex: injeção).
- **Pip-Audit**: Verifica se as bibliotecas no `requirements.txt` possuem falhas conhecidas (CVEs).
- **Safety**: Check complementar de segurança de dependências.

### 3. Acesso do servidor ao GitHub (repositório privado)
O usuário `octobox` lê o código e os arquivos Git LFS pela chave `/srv/octobox/.ssh/id_ed25519`,
cadastrada no GitHub como *deploy key* somente leitura. Em servidor novo, crie a chave e cadastre-a
antes do primeiro bootstrap, usando `OCTOBOX_REPO=git@github.com:renanfulas/OctoBox.git`.

---

## 🚀 Performance e Escala

### 1. Monitoramento (APM)
- Ativamos o **Sentry** no `production.py`. Verifique o dashboard periodicamente em busca de:
  - **Slow Queries**: Logamos qualquer consulta > 200ms.
  - **Memory Spikes**: Monitore o worker do Celery durante imports grandes.

### 2. Celery e Workers
- O OctoBox usa Celery para processar imports de alunos.
- **Runbook de Alerta**: Se a fila de "Jobs Recentes" no Dashboard estiver travada, reinicie os workers:
  ```bash
  celery -A config worker -l info
  ```

---

## 💾 Backups e Recuperação (Incident Response)

Produção roda em PostgreSQL na VPS. Os comandos antigos `create_snapshot` e
`restore_snapshot` **não fazem backup nem restauram nada** (o primeiro não existe e
o segundo está desativado). Use:

| Preciso de | Onde |
|---|---|
| Ver se o backup está em dia, forçar um agora | [backup.md](docs/rollout/hostgator/backup.md) |
| Restaurar o banco inteiro (sempre em banco novo) | [restore.md](docs/rollout/hostgator/restore.md) |
| Restaurar um box só | [restore-and-rollback-drill.md](docs/rollout/restore-and-rollback-drill.md#parte-c-drill-de-restore-por-tenant) |
| Recuperar o `octobox.env` (segredos) | [backup-env-secrets.md](docs/rollout/hostgator/backup-env-secrets.md) |

Antes de uma mudança grande, na VPS:

```bash
sudo systemctl start octobox-backup.service
journalctl -u octobox-backup.service -n 20 --no-pager
```

---
*Gerado via Autopilot - OctoBox Fortress (Fase Final)*
