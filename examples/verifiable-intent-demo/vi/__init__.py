"""Compact Verifiable Intent helpers for the AMW checkout demo.

Constraint type names and fulfillment shapes follow the Verifiable Intent
draft v0.1 constraint vocabulary:
https://github.com/agent-intent/verifiable-intent/blob/main/spec/constraints.md

This package is a demo compact form of Layer 2 autonomous constraints plus an
ES256 signature. It is not a full SD-JWT L1/L2/L3 chain.
"""

from .compact import (
    ConstraintCheckResult,
    Fulfillment,
    IntentMandate,
    SignedIntent,
    check_constraints,
    issue_intent,
    verify_signed_intent,
)

__all__ = [
    "ConstraintCheckResult",
    "Fulfillment",
    "IntentMandate",
    "SignedIntent",
    "check_constraints",
    "issue_intent",
    "verify_signed_intent",
]
