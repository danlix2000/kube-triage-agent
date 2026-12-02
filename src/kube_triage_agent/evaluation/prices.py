"""Token prices from a local file, for the cost of each investigation.

The repository ships no prices, because they differ by provider, region, and contract and
change over time. Without a prices file the evaluation reports tokens only.
"""

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

DEFAULT_PRICES_FILE = Path("eval-prices.yaml")
TOKENS_PER_PRICE_UNIT = 1_000_000


class PricesError(ValueError):
    """The prices file cannot be read or is invalid."""


class ModelPrice(BaseModel):
    """The price of one million input tokens and of one million output tokens."""

    model_config = ConfigDict(extra="forbid")

    input_per_million_tokens: float = Field(ge=0)
    output_per_million_tokens: float = Field(ge=0)


class Prices(BaseModel):
    """Prices by model, named as provider:model like the --model option."""

    model_config = ConfigDict(extra="forbid")

    currency: str = Field(default="USD", min_length=1)
    models: dict[str, ModelPrice]

    def cost(self, model: str, input_tokens: int | None, output_tokens: int | None) -> float | None:
        """Return the cost of the tokens, or None without a price or without token counts."""
        price = self.models.get(model)
        if price is None or input_tokens is None or output_tokens is None:
            return None
        return (
            input_tokens * price.input_per_million_tokens
            + output_tokens * price.output_per_million_tokens
        ) / TOKENS_PER_PRICE_UNIT


def load_prices(path: Path) -> Prices:
    """Read and validate a prices file."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise PricesError(f"Could not read the prices file {path}: {error}") from error
    try:
        return Prices.model_validate(data)
    except ValidationError as error:
        raise PricesError(f"The prices file {path} is invalid: {error}") from error
