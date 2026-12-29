#!/usr/bin/env bash
# Escolha explicita dos binarios cliente do PostgreSQL (use com `source`).
#
# Por que existe: um servidor pode ter clientes de varios majors lado a lado. O
# pg_wrapper do Debian/Ubuntu escolhe a versao pelo contexto (com --host usa a
# mais nova; sem --host usa a do cluster padrao). Isso pode gerar um dump em
# formato mais novo que o do servidor, que o `pg_restore --list` do servidor
# nao consegue ler.

: "${OCTOBOX_PG_ROOT:=/usr/lib/postgresql}"

# octobox_pg_bin <programa> <major>: binario daquele major; sem ele, o do PATH.
octobox_pg_bin() {
  local candidate="${OCTOBOX_PG_ROOT}/$2/bin/$1"
  if [[ -x "$candidate" ]]; then
    printf '%s\n' "$candidate"
  else
    command -v "$1"
  fi
}

# octobox_pg_restore_for <major_minimo> <arquivo...>: o menor pg_restore instalado
# com major >= minimo que le todos os arquivos (dumps antigos podem ter sido
# gerados por um cliente mais novo que o servidor). Sem candidato, devolve o do
# PATH para que o erro real apareca em quem chamou.
octobox_pg_restore_for() {
  local minimum="$1"
  shift
  local candidate major archive readable
  while IFS= read -r candidate; do
    [[ -x "$candidate" ]] || continue
    major="${candidate%/bin/pg_restore}"
    major="${major##*/}"
    [[ "$major" =~ ^[0-9]+$ ]] && (( major >= minimum )) || continue
    readable=1
    for archive in "$@"; do
      "$candidate" --list "$archive" >/dev/null 2>&1 || { readable=0; break; }
    done
    if (( readable )); then
      printf '%s\n' "$candidate"
      return 0
    fi
  done < <(printf '%s\n' "${OCTOBOX_PG_ROOT}"/*/bin/pg_restore | sort -V)
  command -v pg_restore
}
