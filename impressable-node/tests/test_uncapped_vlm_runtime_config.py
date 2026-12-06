"""The committed grading settings keep proposal judging uncapped per view, behind one per-job guard.

Since M3 3.5 (12 Nov 2026) the settings that grade are the GPU worker's compose file, which matches the
live worker; the top-level docker-compose.yml became the self-hosting file and runs no worker (3.6).
"""
from pathlib import Path

from tests.private_files import needs_private

ROOT = Path(__file__).resolve().parents[2]
WORKER = (ROOT / "compose.gpu-worker.yml").read_text(encoding="utf-8")


def test_the_worker_settings_do_not_restore_a_per_view_vlm_cap() -> None:
    assert "PREMIUM_MAX_VLM_CALLS_PER_VIEW: " not in WORKER or \
        "PREMIUM_MAX_VLM_CALLS_PER_VIEW: ${PREMIUM_MAX_VLM_CALLS_PER_VIEW:-}" in WORKER
    assert "PREMIUM_MAX_VLM_CALLS_PER_VIEW=12" not in WORKER
    assert "PREMIUM_MAX_VLM_CALLS_PER_VIEW: \"12\"" not in WORKER


def test_independent_hosted_attempt_guard_remains_pinned() -> None:
    assert "PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB: ${PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB:-4000}" in WORKER


@needs_private("scripts/evals/run_premium_pair_gate_smoke.py", "scripts/run_premium_singles_audit_batch.py")
def test_hosted_smoke_profiles_chunk_family_packets_at_eight_members() -> None:
    pair_runner = (ROOT / "scripts/evals/run_premium_pair_gate_smoke.py").read_text(
        encoding="utf-8"
    )
    batch_runner = (ROOT / "scripts/run_premium_singles_audit_batch.py").read_text(
        encoding="utf-8"
    )

    assert 'os.environ["PREMIUM_FAMILY_PACKET_MAX_MEMBERS"] = "8"' in pair_runner
    assert '"family_packet_max_members": 8' in batch_runner
    assert '"PREMIUM_FAMILY_PACKET_MAX_MEMBERS": str(args.family_packet_max_members)' in batch_runner


@needs_private("impressable-node/.env.example")
def test_the_private_local_stack_does_not_restore_a_per_view_vlm_cap() -> None:
    """The private repository's older local stack (its own docker-compose.yml and two settings examples)."""
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    root_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    node_example = (ROOT / "impressable-node/.env.example").read_text(encoding="utf-8")
    assert 'PREMIUM_MAX_VLM_CALLS_PER_VIEW: "${PREMIUM_MAX_VLM_CALLS_PER_VIEW:-}"' in compose
    assert "PREMIUM_MAX_VLM_CALLS_PER_VIEW=\n" in root_example
    assert "PREMIUM_MAX_VLM_CALLS_PER_VIEW=\n" in node_example
    for text in (compose, root_example, node_example):
        assert "PREMIUM_MAX_VLM_CALLS_PER_VIEW=12" not in text
    assert 'PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB: "${PREMIUM_MAX_OPENROUTER_ATTEMPTS_PER_JOB:-120}"' in compose
