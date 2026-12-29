"""Behaviour tests for the production backup shell scripts (POSIX only)."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts" / "linux"


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8", newline="\n")
    path.chmod(0o755)
    return path


@unittest.skipIf(os.name == "nt" or not shutil.which("bash"), "scripts de producao sao Linux")
class PgClientSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.pg_root = self.tmp / "pg"
        # Como na VPS: o cliente 14 nao le arquivo no formato do 16.
        _executable(self.pg_root / "14/bin/pg_restore", 'grep -q formato16 "$2" && exit 1; exit 0')
        _executable(self.pg_root / "16/bin/pg_restore", "exit 0")
        _executable(self.pg_root / "14/bin/pg_dump", "exit 0")
        self.path_bin = self.tmp / "path"
        _executable(self.path_bin / "pg_restore", "exit 0")
        _executable(self.path_bin / "pg_dump", "exit 0")

    def _call(self, snippet: str) -> str:
        env = dict(os.environ, OCTOBOX_PG_ROOT=str(self.pg_root))
        env["PATH"] = f"{self.path_bin}{os.pathsep}{env['PATH']}"
        result = subprocess.run(
            ["bash", "-c", f'set -euo pipefail; source "{SCRIPTS / "pg_client.sh"}"; {snippet}'],
            env=env, capture_output=True, text=True, check=True,
        )
        return result.stdout.strip()

    def _archive(self, name: str, content: str) -> Path:
        archive = self.tmp / name
        archive.write_text(content, encoding="utf-8")
        return archive

    def test_dump_uses_the_client_of_the_server_major(self):
        self.assertEqual(self._call("octobox_pg_bin pg_dump 14"), str(self.pg_root / "14/bin/pg_dump"))

    def test_dump_falls_back_to_path_without_a_matching_client(self):
        self.assertEqual(self._call("octobox_pg_bin pg_dump 13"), str(self.path_bin / "pg_dump"))

    def test_restore_prefers_the_server_major_when_it_reads_the_archives(self):
        archive = self._archive("novo.dump", "formato14")
        self.assertEqual(
            self._call(f'octobox_pg_restore_for 14 "{archive}"'),
            str(self.pg_root / "14/bin/pg_restore"),
        )

    def test_restore_moves_up_when_any_archive_needs_a_newer_client(self):
        new = self._archive("novo.dump", "formato14")
        legacy = self._archive("antigo.dump", "formato16")
        self.assertEqual(
            self._call(f'octobox_pg_restore_for 14 "{new}" "{legacy}"'),
            str(self.pg_root / "16/bin/pg_restore"),
        )

    def test_restore_never_goes_below_the_server_major(self):
        archive = self._archive("novo.dump", "formato14")
        self.assertEqual(
            self._call(f'octobox_pg_restore_for 15 "{archive}"'),
            str(self.pg_root / "16/bin/pg_restore"),
        )


@unittest.skipIf(os.name == "nt" or not shutil.which("bash"), "scripts de producao sao Linux")
class RuntimeCheckOffsiteBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.state = self.tmp / "app/shared/deploy-state"
        self.state.mkdir(parents=True)
        # Dump local recem-criado, como o que o deploy deixa.
        local_dump = self.tmp / "octobox-local.dump"
        local_dump.write_text("x", encoding="utf-8")
        (self.state / "last_backup_path").write_text(f"{local_dump}\n", encoding="utf-8")
        self.bin = self.tmp / "bin"
        _executable(self.bin / "systemctl", "exit 0")
        _executable(self.bin / "curl", """echo '{"healthy": true, "release_consistent": true}'""")

    def _copy_sent(self, name: str, hours_ago: int):
        path = self.state / name
        path.write_text("r2:bucket/arquivo\n", encoding="utf-8")
        moment = time.time() - hours_ago * 3600
        os.utime(path, (moment, moment))

    def _run(self, **extra):
        env = {
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "OCTOBOX_APP_HOME": str(self.tmp / "app"),
            "OCTOBOX_RUNTIME_DISK_THRESHOLD": "101",
        }
        env.update(extra)
        return subprocess.run(
            ["bash", str(SCRIPTS / "check_octobox_runtime.sh")],
            env=env, capture_output=True, text=True,
        )

    def test_fresh_offsite_copy_passes(self):
        self._copy_sent("last_backup_remote_path", hours_ago=2)
        result = self._run(OCTOBOX_BACKUP_REMOTE="r2:bucket")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stale_offsite_copy_fails_even_with_a_fresh_local_dump(self):
        self._copy_sent("last_backup_remote_path", hours_ago=40)
        result = self._run(OCTOBOX_BACKUP_REMOTE="r2:bucket")
        self.assertEqual(result.returncode, 1)
        self.assertIn("ultima copia externa tem 40h", result.stdout)

    def test_offsite_copy_never_sent_fails(self):
        result = self._run(OCTOBOX_BACKUP_REMOTE="r2:bucket")
        self.assertEqual(result.returncode, 1)
        self.assertIn("sem registro de envio externo", result.stdout)

    def test_offsite_copy_is_not_required_without_a_remote(self):
        result = self._run()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_stale_secrets_copy_fails(self):
        self._copy_sent("last_env_backup_remote_path", hours_ago=300)
        result = self._run(OCTOBOX_ENV_BACKUP_AGE_RECIPIENT="age1exemplo")
        self.assertEqual(result.returncode, 1)
        self.assertIn("backup dos segredos", result.stdout)

    def test_health_http_error_fails(self):
        # Banco fora: o health responde 503 e o `curl -f` sai com 22, sem corpo.
        _executable(self.bin / "curl", "exit 22")
        result = self._run()
        self.assertEqual(result.returncode, 1)
        self.assertIn("healthcheck falhou", result.stdout)


class BackupSyncReleaseTests(unittest.TestCase):
    def test_sync_runs_the_dump_script_of_its_own_release(self):
        script = (SCRIPTS / "backup_and_sync_postgres.sh").read_text(encoding="utf-8")
        self.assertNotIn('APP_DIR="${OCTOBOX_APP_HOME}/app"', script)
        self.assertIn('dirname -- "${BASH_SOURCE[0]}")/../.."', script)


@unittest.skipIf(os.name == "nt" or not shutil.which("bash"), "scripts de producao sao Linux")
class FailureNotificationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.calls = self.tmp / "calls"
        self.path_bin = self.tmp / "path"
        _executable(self.path_bin / "journalctl", "echo linha-do-registro")

    def _notify(self, *, email="ops@example.test", python_exit=0):
        _executable(
            self.path_bin / "python3",
            f'echo "$OCTOBOX_ALERT_UNIT $OCTOBOX_ALERT_LOG" >> "{self.calls}"; exit {python_exit}',
        )
        env = dict(os.environ, OCTOBOX_ALERT_EMAIL=email, STATE_DIRECTORY=str(self.tmp))
        env["PATH"] = f"{self.path_bin}{os.pathsep}{env['PATH']}"
        return subprocess.run(
            ["bash", str(SCRIPTS / "notify_failure.sh"), "octobox-backup.service"],
            env=env, capture_output=True, text=True,
        )

    def _sent(self) -> list[str]:
        return self.calls.read_text(encoding="utf-8").splitlines() if self.calls.exists() else []

    def test_sends_once_and_stays_quiet_until_the_window_passes(self):
        self.assertEqual(self._notify().returncode, 0)
        self.assertEqual(self._notify().returncode, 0)
        self.assertEqual(self._sent(), ["octobox-backup.service linha-do-registro"])
        old = time.time() - 13 * 3600
        os.utime(self.tmp / "octobox-backup.service.sent", (old, old))
        self._notify()
        self.assertEqual(len(self._sent()), 2)

    def test_failed_delivery_is_retried_next_time(self):
        self.assertNotEqual(self._notify(python_exit=1).returncode, 0)
        self.assertFalse((self.tmp / "octobox-backup.service.sent").exists())

    def test_without_an_address_nothing_is_sent(self):
        self.assertEqual(self._notify(email="").returncode, 0)
        self.assertEqual(self._sent(), [])


if __name__ == "__main__":
    unittest.main()
