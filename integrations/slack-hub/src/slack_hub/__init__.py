"""Host-side Slack hub (company A).

Merge point: the performance limiter branch also owns modules in this package.
This file stays import-free so the two branches can combine without an import cycle.
"""
