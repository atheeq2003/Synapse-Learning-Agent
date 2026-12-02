"""Cost of one call, in whole micro-USD (1_000_000 = $1)."""

from synapse.platform.llm.config import Price

TOKENS_PER_PRICE_UNIT = 1_000_000


def cost_micro_usd(price: Price, input_tokens: int, output_tokens: int) -> int:
    """Tokens times the per-million price, rounded up so spend is never under-counted."""
    total = input_tokens * price.input_per_mtok + output_tokens * price.output_per_mtok
    return -(-total // TOKENS_PER_PRICE_UNIT)
