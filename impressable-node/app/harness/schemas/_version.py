"""
harness.schemas._version
========================

Schema version constants for all harness contract types.

Each schema module reads from this file so that version bumps are
made in exactly one place.  Version strings follow MAJOR.MINOR
semantics:
  - Minor bump = backwards-compatible field additions.
  - Major bump = breaking schema change requiring migration.
"""

# Top-level job record schema version
JOB_SCHEMA_VERSION: str = "1.0"

# Event log record schema version
EVENT_SCHEMA_VERSION: str = "1.0"

# Decision ledger record schema version
DECISION_SCHEMA_VERSION: str = "1.0"

# Family result schema version
FAMILY_RESULT_SCHEMA_VERSION: str = "1.0"

# Review packet schema version
REVIEW_PACKET_SCHEMA_VERSION: str = "1.0"

# VLM judge packet schema version
JUDGE_PACKET_SCHEMA_VERSION: str = "judge_packet.v1"

# Tool trace schema version
TOOL_TRACE_SCHEMA_VERSION: str = "1.0"
