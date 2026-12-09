"""A learner's own LLM provider key: saved encrypted, used only for that learner's calls.

`core/` holds the pure rules (the cipher's envelope, which keys are plausible). `service.py` runs
them under a learner's unit of work and writes the audit events. `port.py` gives the LLM gateway
the one lookup it needs. The API never returns a key; only the provider, the last four characters
and the date the key was saved.
"""
