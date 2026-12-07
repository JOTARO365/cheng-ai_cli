"""Work orders for people on site (T-25, AF §5.17): a case becomes a checked document with the place, what to bring, what switching a device off
would cut, the steps, and how to verify.  Steps come from a reviewed playbook, or from a model and then they are labelled as a draft and the
risky ones are locked.  Text typed by users or written in logs is never a source of steps."""
from .generate import generate, from_guide
from .impact import impact
from .schema import STATUSES, WorkOrderError, validate

__all__ = ["STATUSES", "WorkOrderError", "from_guide", "generate", "impact", "validate"]
