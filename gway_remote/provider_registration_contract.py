"""Product-neutral reconciliation of locally authorized provider declarations.

The installed administrative registry is the authority. A declaration is
evidence of a binding, not a grant to launch a new executable, run a command,
or change a tool's transport authorization.
"""
import os

from .provider_registration_evidence import verify_installed


def reconcile_registered(raw, *, no_mutate=False):
    """Accept an exact existing binding, irrespective of declared tool class.

    Never replace a binding or add an executable from a caller's declaration.
    Both normal and no-mutate reconciliation return the same unchanged receipt.
    Tool classifications are declarations only; the current runtime catalog
    and transport authorization remain independent.
    """
    if os.name != "posix" or not hasattr(os, "geteuid") or os.geteuid() != 0:
        raise ValueError("local administrative registration required")
    evidence = verify_installed(raw)
    return {**evidence, "status": "already_registered",
            "authority_changed": False}
