"""Contract checks for the restore drill's explicitly opted-in scratch replay."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts/lab/ops_db_restore_drill.sh"


def test_restore_replay_is_opt_in_and_scratch_only():
    source = SCRIPT.read_text()
    hook = source.split('if [ "$replay_erasures_opt_in" = yes ]; then', 1)[1].split("\nfi\n\nMAXID", 1)[0]
    assert 'restore --replay-erasures' in source
    assert 'replay_erasures_opt_in=no' in source
    assert '"$2" = "--replay-erasures"' in source
    assert 'drill_public_id="${DRILL_ERASURE_PUBLIC_ID:-}"' in hook
    assert 'scratch-postgres.${SCRATCH}.svc.cluster.local:5432/operations' in hook
    assert 'audit-secrets -o jsonpath=\'{.data.verifier-dsn}\'' in hook
    assert '"--apply", "--no-storage", "--require-drill-target", target' in hook
    assert "REPLAY_FIRST=\"$(replay_erasures_once)\"" in hook
    assert "REPLAY_SECOND=\"$(replay_erasures_once)\"" in hook
    assert 'r.get("replayed", 0) >= 1' in hook
    assert 'r.get("replayed") == 0 and r.get("needs_replay") == 0' in hook
    assert "REPLAY_FIRST" not in source.split('if [ "$replay_erasures_opt_in" = yes ]; then', 1)[0]


def test_replay_hook_does_not_put_dsns_in_exec_arguments_or_output():
    hook = SCRIPT.read_text().split('if [ "$replay_erasures_opt_in" = yes ]; then', 1)[1].split("\nfi\n\nMAXID", 1)[0]
    assert 'printf \'%s\\n%s\\n%s\\n\' "$drill_ops_dsn" "$drill_audit_dsn" "$drill_public_id"' in hook
    assert 'exec -i deploy/api-service -- python -c' in hook
    assert 'sys.argv = ["replay_erasures.py", "--apply", "--no-storage", "--require-drill-target", target]' in hook
    assert 'say "authoritative erasure replay applied' in hook
    assert "$drill_audit_dsn" not in hook.split('python -c \'', 1)[1]
