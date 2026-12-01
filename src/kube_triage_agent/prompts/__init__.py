"""Versioned prompt templates stored as text files in this package.

Each file is named <name>.<version>.txt and uses string.Template placeholders such as
$evidence. A change to a prompt is made in a new version file, and PROMPT_VERSION
selects the version that the agent uses.
"""

from functools import cache
from importlib import resources
from string import Template

PROMPT_VERSION = "v2"
PROMPT_NAMES = ("system", "investigate", "report", "report_retry")


@cache
def load_prompt(name: str, version: str = PROMPT_VERSION) -> Template:
    """Return the prompt template with the given name and version."""
    path = resources.files(__name__).joinpath(f"{name}.{version}.txt")
    return Template(path.read_text(encoding="utf-8"))


def render_prompt(name: str, version: str = PROMPT_VERSION, **values: str) -> str:
    """Fill a prompt template. Every placeholder must have a value."""
    return load_prompt(name, version).substitute(**values).strip()
