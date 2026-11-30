"""The product name, kept in one place so that a rename is cheap.

Package metadata in ``pyproject.toml`` is the only other source. A rename would also have to move
the ``sanvaya`` package directory.
"""

from typing import Final

PRODUCT_NAME: Final = "Sanvaya"
SLUG: Final = "sanvaya"
DISTRIBUTION: Final = SLUG
DEFAULT_CONFIG_FILENAME: Final = f"{SLUG}.yaml"
