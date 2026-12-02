"""Who may do which action to which target (T-62 / SEC-2).  See docs/APPROVALS.md.

An approval says that people agreed to something.  This says whether the person who asked was
allowed to ask it *of that target*: their own account, somebody in their department, or anybody.
Default deny, checked when the request is made and again when the doer is about to act.
"""
from floormon.authz.core import (Authz, AuthzError, Directory, Person, Target, AccountsDirectory,  # noqa: F401
                                 approval_hooks, rule_gaps)
