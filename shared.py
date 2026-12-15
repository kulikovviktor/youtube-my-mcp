from typing import Annotated, Literal

from mcp.types import ToolAnnotations
from pydantic import Field

READ = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=True)
ADD = ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True)
EDIT = ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True, openWorldHint=True)

Id = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{1,160}$")]
VideoId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{11}$")]
CommentId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,250}$")]
Page = Annotated[str, Field(min_length=1, max_length=2048)]
Limit = Annotated[int, Field(ge=1, le=50)]
Visibility = Literal["private", "unlisted", "public"]
