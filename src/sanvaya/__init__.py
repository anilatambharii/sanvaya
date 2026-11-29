"""A self-hosted, OpenAI-compatible control layer for AI models."""

from importlib.metadata import version

from sanvaya._brand import DISTRIBUTION

__version__ = version(DISTRIBUTION)

__all__ = ["__version__"]
