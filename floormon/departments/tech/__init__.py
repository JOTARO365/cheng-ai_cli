"""Technical departments (T-83, T-85, T-87).  Read-only tools only: a department gets a tool box built from its own list, a tool that
is not known is refused when the box is made, and a change is only ever a proposal for a person."""
from .toolbox import FORBIDDEN, PROPOSAL_KINDS, ToolBox, ToolError, ToolSpec

__all__ = ["FORBIDDEN", "PROPOSAL_KINDS", "ToolBox", "ToolError", "ToolSpec"]
