from pathlib import Path

import pytest

from synapse.platform.llm.config import (
    DEFAULT_PRICES_FILE,
    DEFAULT_ROLES_FILE,
    Price,
    load_llm_config,
)
from synapse.platform.llm.cost import cost_micro_usd
from synapse.platform.llm.errors import LlmConfigError

ROLES = (
    "roles:\n"
    "  large: { provider: fixture, model: fixture }\n"
    "  small: { provider: fixture, model: fixture }\n"
)
PRICES = "models:\n  fixture: { input_per_mtok: 0, output_per_mtok: 0 }\n"


def files(tmp_path: Path, roles: str = ROLES, prices: str = PRICES) -> tuple[Path, Path]:
    (tmp_path / "llm.yaml").write_text(roles, encoding="utf-8")
    (tmp_path / "prices.yaml").write_text(prices, encoding="utf-8")
    return tmp_path / "llm.yaml", tmp_path / "prices.yaml"


def test_shipped_config_loads_and_every_role_has_a_price() -> None:
    config = load_llm_config(DEFAULT_ROLES_FILE, DEFAULT_PRICES_FILE)
    for role in ("large", "small"):
        spec = config.spec(role)
        assert config.price(spec.model).input_per_mtok > 0
    assert config.price("fixture").output_per_mtok == 0


def test_role_maps_to_provider_and_model(tmp_path: Path) -> None:
    roles = ROLES.replace(
        "small: { provider: fixture, model: fixture }", "small: { provider: anthropic, model: m }"
    )
    config = load_llm_config(
        *files(
            tmp_path,
            roles,
            PRICES.replace("}\n", "}\n  m: { input_per_mtok: 1, output_per_mtok: 2 }\n"),
        )
    )
    assert (config.spec("small").provider, config.spec("small").model) == ("anthropic", "m")
    assert config.spec("large").model == "fixture"


@pytest.mark.parametrize(
    ("input_tokens", "output_tokens", "expected"),
    [
        (0, 0, 0),
        (1_000_000, 0, 3_000_000),
        (0, 1_000_000, 15_000_000),
        (1000, 500, 10_500),
        # Rounded up: a single token still costs at least one micro-USD.
        (1, 0, 3),
    ],
)
def test_cost_math_is_whole_micro_usd(input_tokens: int, output_tokens: int, expected: int) -> None:
    price = Price(input_per_mtok=3_000_000, output_per_mtok=15_000_000)
    assert cost_micro_usd(price, input_tokens, output_tokens) == expected


def test_cost_rounds_up_never_down() -> None:
    price = Price(input_per_mtok=1, output_per_mtok=1)
    assert cost_micro_usd(price, 1, 0) == 1
    assert cost_micro_usd(price, 1_000_001, 0) == 2


def test_unknown_model_has_no_price() -> None:
    config = load_llm_config(DEFAULT_ROLES_FILE, DEFAULT_PRICES_FILE)
    with pytest.raises(LlmConfigError, match="no price for model nope"):
        config.price("nope")


@pytest.mark.parametrize(
    ("roles", "prices", "message"),
    [
        (
            "roles:\n  large: { provider: fixture, model: fixture }\n",
            PRICES,
            "no entry for role small",
        ),
        (ROLES, "models: {}\n", "no price for model fixture"),
        (
            ROLES.replace("fixture, model", "openai, model"),
            PRICES,
            "invalid at roles.large.provider",
        ),
        (ROLES + "extra: 1\n", PRICES, "invalid"),
        ("roles: [unclosed", PRICES, "cannot read it"),
        (ROLES, "models:\n  fixture: { input_per_mtok: -1, output_per_mtok: 0 }\n", "invalid"),
    ],
)
def test_bad_files_stop_with_one_line(
    tmp_path: Path, roles: str, prices: str, message: str
) -> None:
    with pytest.raises(LlmConfigError, match=message):
        load_llm_config(*files(tmp_path, roles, prices))


def test_missing_file_is_a_config_error(tmp_path: Path) -> None:
    with pytest.raises(LlmConfigError, match="cannot read it"):
        load_llm_config(tmp_path / "nope.yaml", tmp_path / "also-nope.yaml")


REDUCED = (
    "reduced: { provider: fixture, model: fixture-small, max_output_tokens: 40, "
    "max_history_messages: 3 }\n"
)


def test_the_shipped_config_names_a_reduced_profile_on_a_cheaper_model() -> None:
    config = load_llm_config(DEFAULT_ROLES_FILE, DEFAULT_PRICES_FILE)
    assert config.reduced is not None
    assert config.reduced.model == "claude-haiku-5-5"
    assert (
        config.price(config.reduced.model).output_per_mtok
        < config.price(config.spec("large").model).output_per_mtok
    )
    assert config.reduced.max_output_tokens < 1024


def test_a_config_without_a_reduced_profile_has_none(tmp_path: Path) -> None:
    assert load_llm_config(*files(tmp_path)).reduced is None


PRICED_SMALL = PRICES.replace(
    "}\n", "}\n  fixture-small: { input_per_mtok: 0, output_per_mtok: 0 }\n"
)


def test_a_reduced_profile_is_read(tmp_path: Path) -> None:
    config = load_llm_config(*files(tmp_path, ROLES + REDUCED, PRICED_SMALL))
    assert config.reduced is not None
    assert (config.reduced.provider, config.reduced.model) == ("fixture", "fixture-small")
    assert config.reduced.max_output_tokens == 40
    assert config.reduced.max_history_messages == 3


def test_a_reduced_model_needs_a_price(tmp_path: Path) -> None:
    with pytest.raises(LlmConfigError, match="no price for model fixture-small"):
        load_llm_config(*files(tmp_path, ROLES + REDUCED))


def test_a_reduced_profile_with_a_zero_ceiling_is_refused(tmp_path: Path) -> None:
    bad = ROLES + REDUCED.replace("max_output_tokens: 40", "max_output_tokens: 0")
    with pytest.raises(LlmConfigError, match=r"llm\.yaml"):
        load_llm_config(*files(tmp_path, bad, PRICED_SMALL))
