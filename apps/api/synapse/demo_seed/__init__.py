"""The demo learner's history: the fixture (`config/demo-learner.yaml`), the rules that check and
time it (`core/`), and the seed that rebuilds the demo account from it in one maintenance
transaction.

It is not a module: it calls each module's service and owns no table. `synapse seed-demo` and the
daily Beat job both run it.
"""
