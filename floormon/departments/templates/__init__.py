"""Adding a department (T-81): a template, a request that needs the owner and an IT administrator (R3), and a command file for a
person to run.  The program never creates the department's folders, operating-system user or database role by itself."""
from .build import TEMPLATES, TemplateError, build_department, load_template
from .request import apply_add, command_file, request_add
from .canary import run_canary

__all__ = ["TEMPLATES", "TemplateError", "build_department", "load_template", "apply_add", "command_file", "request_add", "run_canary"]
