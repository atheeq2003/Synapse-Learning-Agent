"""Celery workers and Beat (AD-14): thin sync task wrappers over async handlers.

An edge package like `http` and `cli`: it wires settings, engines and services together and holds
no rules of its own. Run `celery -A synapse.worker.app worker -Q map` (map builds), `... -Q
default`, and exactly one `celery -A synapse.worker.app beat`.
"""
