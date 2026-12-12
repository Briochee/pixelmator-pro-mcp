"""Shared, strict input models for tools and saved workflows."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, StrictStr, model_validator


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)


class DocumentInfoInput(StrictInput):
    path: StrictStr = Field(description="Path to a saved .pxd or supported image file.")
    include_text: bool = Field(
        default=False,
        description="Include text layer contents in the returned layer summary.",
    )


class ResizeEdit(StrictInput):
    op: Literal["resize"]
    width: PositiveInt
    height: PositiveInt | None = None
    preserve_aspect: bool = True


class ReplaceTextEdit(StrictInput):
    op: Literal["replace_text"]
    layer_path: list[StrictStr] = Field(min_length=1)
    text: StrictStr


ImageEdit = Annotated[ResizeEdit | ReplaceTextEdit, Field(discriminator="op")]


class ProcessImageInput(StrictInput):
    input_path: StrictStr
    edits: list[ImageEdit] = Field(
        description="Ordered edits. Supported operations: resize and replace_text."
    )
    output_path: StrictStr


class PreviewInput(StrictInput):
    path: StrictStr
    max_dimension: PositiveInt = Field(default=1024, le=2048)


class WorkflowValidateInput(StrictInput):
    recipe_id: StrictStr
    arguments: dict[str, object] = Field(default_factory=dict)


class WorkflowRunInput(WorkflowValidateInput):
    request_key: StrictStr | None = None
    rows: list[dict[str, object]] | None = None

    @model_validator(mode="after")
    def validate_run_shape(self) -> "WorkflowRunInput":
        if self.rows is not None and self.arguments:
            raise ValueError("Provide either arguments or rows, not both")
        if self.rows is not None and not self.rows:
            raise ValueError("rows must contain at least one item")
        return self


class RunIdInput(StrictInput):
    run_id: StrictStr


class UIObserveInput(StrictInput):
    capture: bool = False
    max_tree_nodes: PositiveInt = Field(default=120, le=500)


UIActionKind = Literal["press", "select_menu", "set_value", "click", "drag"]


class UIActInput(StrictInput):
    observation_id: StrictStr
    action: UIActionKind
    element_id: StrictStr | None = None
    value: StrictStr | None = None
    menu_path: list[StrictStr] | None = None
    point: "NormalizedPoint | None" = None
    start: "NormalizedPoint | None" = None
    end: "NormalizedPoint | None" = None
    button: Literal["left", "right"] = "left"
    expected: dict[str, object] | None = None

    @model_validator(mode="after")
    def validate_action_fields(self) -> "UIActInput":
        if self.action in {"press", "set_value"} and not self.element_id:
            raise ValueError(f"{self.action} requires element_id")
        if self.action == "set_value" and self.value is None:
            raise ValueError("set_value requires value")
        if self.action == "select_menu" and not (self.menu_path or self.element_id):
            raise ValueError("select_menu requires menu_path or element_id")
        if self.action == "click" and self.point is None:
            raise ValueError("click requires point")
        if self.action == "drag" and (self.start is None or self.end is None):
            raise ValueError("drag requires start and end")
        return self


class NormalizedPoint(StrictInput):
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)
