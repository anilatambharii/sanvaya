"""What every part of the configuration file is built from."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
ModelName = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^\S+$")]
FilePath = Annotated[str, Field(min_length=1)]


class StrictModel(BaseModel):
    """Base model: immutable, no unknown keys, no input echoed in errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)
