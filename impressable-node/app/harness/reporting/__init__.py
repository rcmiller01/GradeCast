"""
harness.reporting
=================

Downstream packaging and report-shaping layer.

Responsibilities
----------------
- Consume canonical machine/reviewed results
- Prepare report-facing result bundles
- Assemble grading input packages
- Assemble valuation input packages
- Generate user/workspace-facing summaries
- Build structured evaluation reports

Design rule
-----------
Reporting is downstream from runtime.
The runtime decides truth; reporting decides packaging and presentation shape.
Grading and valuation logic remain outside harness core — this package
emits the input packages they consume.
"""

__all__: list[str] = []
