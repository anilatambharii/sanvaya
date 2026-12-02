"""What every part of the configuration file is built from."""

from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

# What the audit log, approvals and runs call the callers of a server that has no client keys.
# It is reserved: no team may have this name.
NO_TEAM = "no-team"

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
ModelName = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^\S+$")]
FilePath = Annotated[str, Field(min_length=1)]


class StrictModel(BaseModel):
    """Base model: immutable, no unknown keys, no input echoed in errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class SecretRef(StrictModel):
    """Where to read a secret from. The configuration file never holds the secret itself."""

    env: Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")] | None = None
    file_key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")] | None = None

    @model_validator(mode="before")
    @classmethod
    def _must_be_a_mapping(cls, value: Any) -> Any:
        if isinstance(value, str):
            raise ValueError(  # noqa: TRY004 - Pydantic only reports ValueError
                "must be a reference such as {env: NAME}; never write a key in this file"
            )
        return value

    @model_validator(mode="after")
    def _exactly_one_source(self) -> Self:
        if (self.env is None) == (self.file_key is None):
            raise ValueError("set exactly one of 'env' or 'file_key'")
        return self
