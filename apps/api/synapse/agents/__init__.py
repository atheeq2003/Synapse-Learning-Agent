"""The agent layer: a supervisor and read-only specialists, each run as a bounded loop on the
gateway's `step` (see docs/adr/0013-agent-layer.md).

This package holds the tables, the limits and the stop reasons. The runner, the specialists and
the tools arrive with the stories that build them.
"""
