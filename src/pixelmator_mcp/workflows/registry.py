"""Load, validate and bind versioned JSON workflow recipes."""

from __future__ import annotations

import json
import re
from importlib.resources import files
from pathlib import Path
from typing import Any, Iterable

from pixelmator_mcp.filesystem.paths import FilePolicy, PathPolicyError

from .models import PlannedStep, Recipe, WorkflowError, WorkflowPlan


_RECIPE_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_PARAM_TYPES = {"string", "integer", "number", "boolean", "input_file", "new_file"}
_STEP_CAPABILITIES = {
    "replace_text": ("document.replace_text",),
    "resize": ("document.resize",),
    "export": ("document.export",),
    "ui_menu": ("ui.observe", "ui.menu_select"),
}


def _json_value(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def _expect_mapping(value: Any, field: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise WorkflowError("invalid_recipe", f"Recipe field '{field}' must be an object", details={"field": field})
    return value


def _validate_param_value(value: Any, param_type: str, name: str) -> Any:
    if param_type == "string":
        if not isinstance(value, str):
            raise WorkflowError("invalid_arguments", f"Parameter '{name}' must be a string", details={"parameter": name, "expected": param_type})
        return value
    if param_type == "input_file" or param_type == "new_file":
        if not isinstance(value, (str, Path)) or not str(value).strip():
            raise WorkflowError("invalid_arguments", f"Parameter '{name}' must be a non-empty path", details={"parameter": name, "expected": param_type})
        return str(value)
    if param_type == "boolean":
        if not isinstance(value, bool):
            raise WorkflowError("invalid_arguments", f"Parameter '{name}' must be a boolean", details={"parameter": name, "expected": param_type})
        return value
    if param_type == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise WorkflowError("invalid_arguments", f"Parameter '{name}' must be an integer", details={"parameter": name, "expected": param_type})
        return value
    if param_type == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise WorkflowError("invalid_arguments", f"Parameter '{name}' must be a number", details={"parameter": name, "expected": param_type})
        return value
    return value


def _references(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        if set(value) == {"param"} and isinstance(value.get("param"), str):
            yield value["param"]
        else:
            for child in value.values():
                yield from _references(child)
    elif isinstance(value, list):
        for child in value:
            yield from _references(child)


def _resolve(value: Any, arguments: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        if "param" in value:
            if set(value) != {"param"} or not isinstance(value["param"], str):
                raise WorkflowError("invalid_recipe", "Parameter references must have exactly one 'param' field")
            return arguments[value["param"]]
        return {key: _resolve(item, arguments) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve(item, arguments) for item in value]
    return value


class WorkflowRegistry:
    """Discover built-in examples and user-authored JSON recipes.

    The user recipe directory takes precedence over the bundled examples when
    both define the same ID. Invalid files are retained in list results with a
    concise error so authors can repair them in place.
    """

    def __init__(self, recipe_dir: str | Path | None = None, *, include_bundled: bool = True):
        self.recipe_dir = Path(recipe_dir).expanduser() if recipe_dir is not None else None
        self._recipes: dict[str, Recipe] = {}
        self._load_errors: list[dict[str, object]] = []
        bundled_dir = Path(__file__).resolve().parents[1] / "resources" / "recipes"
        source_tree_recipe_dir = Path(__file__).resolve().parents[3] / "recipes"
        if not bundled_dir.exists() and source_tree_recipe_dir.exists():
            bundled_dir = source_tree_recipe_dir
        if include_bundled:
            self._load_directory(bundled_dir, replace_existing=False)
        if self.recipe_dir is not None:
            self._load_directory(self.recipe_dir, replace_existing=True)

    def _load_directory(self, directory: Path, *, replace_existing: bool) -> None:
        if not directory.exists():
            return
        if not directory.is_dir():
            self._load_errors.append({"path": str(directory), "code": "recipe_directory_invalid", "message": "Recipe path is not a directory"})
            return
        for path in sorted(directory.glob("*.json"), key=lambda item: item.name.casefold()):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                recipe = self._parse_recipe(raw, path)
                if recipe.id in self._recipes and not replace_existing:
                    self._load_errors.append({"path": str(path), "code": "duplicate_recipe_id", "message": f"Duplicate recipe ID: {recipe.id}"})
                    continue
                self._recipes[recipe.id] = recipe
            except (OSError, json.JSONDecodeError, WorkflowError, TypeError, ValueError) as error:
                code = getattr(error, "code", "invalid_recipe")
                message = getattr(error, "message", str(error))
                self._load_errors.append({"path": str(path), "code": code, "message": message})

    def get(self, recipe_id: str) -> Recipe:
        try:
            return self._recipes[recipe_id]
        except KeyError as error:
            raise WorkflowError("workflow_not_found", f"Workflow recipe was not found: {recipe_id}", details={"recipe_id": recipe_id}) from error

    def recipes(self) -> tuple[Recipe, ...]:
        return tuple(self._recipes[key] for key in sorted(self._recipes))

    def normalize_arguments(self, recipe_id: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Validate argument types and canonicalize path values for hashing."""
        recipe = self.get(recipe_id)
        bound = self._bind_arguments(recipe, arguments)
        normalized: dict[str, Any] = {}
        for name, value in bound.items():
            if recipe.parameters[name]["type"] in {"input_file", "new_file"}:
                path = Path(value).expanduser()
                if not path.is_absolute():
                    path = Path.cwd() / path
                normalized[name] = str(path.resolve(strict=False)).casefold()
            else:
                normalized[name] = value
        return normalized

    def list_workflows(self) -> list[dict[str, object]]:
        entries: list[dict[str, object]] = []
        for recipe in self.recipes():
            steps = [_json_value(step) for step in recipe.steps]
            capabilities = sorted({cap for step in recipe.steps for cap in _STEP_CAPABILITIES.get(step["op"], ())})
            entries.append({
                "id": recipe.id,
                "description": recipe.raw.get("description", ""),
                "schema_version": recipe.schema_version,
                "parameters": recipe.parameters,
                "step_count": len(recipe.steps),
                "required_capabilities": capabilities,
                "requires_ui": any(step["op"] == "ui_menu" for step in recipe.steps),
                "target_document": recipe.target_document,
                "steps": steps,
                "source": str(recipe.source) if recipe.source else None,
            })
        entries.extend({"valid": False, **error} for error in self._load_errors)
        return entries

    @staticmethod
    def recipe_schema() -> dict[str, Any]:
        schema = files("pixelmator_mcp.resources").joinpath("schema/recipe-v1.schema.json")
        return json.loads(schema.read_text(encoding="utf-8"))

    def prepare(self, recipe_id: str, arguments: dict[str, Any], *, file_policy: FilePolicy | None = None) -> WorkflowPlan:
        recipe = self.get(recipe_id)
        policy = file_policy or FilePolicy()
        if not isinstance(arguments, dict):
            raise WorkflowError("invalid_arguments", "Workflow arguments must be an object")
        bound = self._bind_arguments(recipe, arguments)

        source: Path | None = None
        if recipe.input is not None:
            input_expression = _resolve(recipe.input, bound)
            try:
                source = policy.resolve_input(input_expression)
            except PathPolicyError as error:
                raise WorkflowError(error.code, error.message, details=error.details) from error
            for name, definition in recipe.parameters.items():
                if definition["type"] == "input_file" and name in bound:
                    bound[name] = source if recipe.input == {"param": name} else bound[name]

        for name, definition in recipe.parameters.items():
            if definition["type"] != "new_file" or name not in bound:
                continue
            extension = definition.get("extension")
            candidate = Path(bound[name]).expanduser()
            if extension and candidate.suffix.casefold() != extension.casefold():
                raise WorkflowError("invalid_arguments", f"Parameter '{name}' must use the {extension} extension", details={"parameter": name, "extension": extension})
            try:
                bound[name] = policy.resolve_output(bound[name], inputs=(source,) if source else ())
            except PathPolicyError as error:
                raise WorkflowError(error.code, error.message, details=error.details) from error

        planned: list[PlannedStep] = []
        outputs: list[Path] = []
        capabilities: set[str] = set()
        for index, raw_step in enumerate(recipe.steps):
            op = raw_step["op"]
            params = {key: _resolve(value, bound) for key, value in raw_step.items() if key not in {"op", "id"}}
            if op == "export":
                try:
                    destination = policy.resolve_output(params["path"], inputs=(source,) if source else ())
                except PathPolicyError as error:
                    raise WorkflowError(error.code, error.message, details=error.details) from error
                expected_extensions = {"png": {".png"}, "jpg": {".jpg", ".jpeg"}, "jpeg": {".jpg", ".jpeg"}}[params["format"]]
                if destination.suffix.casefold() not in expected_extensions:
                    raise WorkflowError("invalid_arguments", "Export format and output extension do not match", details={"format": params["format"], "path": str(destination)})
                params["path"] = str(destination)
                key = str(destination).casefold()
                if any(str(existing).casefold() == key for existing in outputs):
                    raise WorkflowError("output_collision", "Two export steps resolve to the same output path", details={"path": str(destination)})
                outputs.append(destination)
            step_id = raw_step.get("id") or f"step-{index + 1:02d}"
            planned.append(PlannedStep(index, op, params, step_id))
            capabilities.update(_STEP_CAPABILITIES[op])

        requires_ui = any(step.op == "ui_menu" for step in planned)
        document_owner = "user_open_document" if requires_ui else "workflow_private_copy"
        if requires_ui and recipe.target_document != "active_gui":
            raise WorkflowError("invalid_recipe", "UI recipes must declare target_document='active_gui'")
        if requires_ui and source is not None:
            raise WorkflowError("invalid_recipe", "A UI recipe cannot also claim a file input or private working copy")
        if not requires_ui and source is None:
            raise WorkflowError("invalid_recipe", "A file workflow must declare an input file")

        normalized_args = {key: _json_value(value) for key, value in bound.items()}
        preview = {
            "recipe_id": recipe.id,
            "schema_version": recipe.schema_version,
            "parameters": normalized_args,
            "input": str(source) if source else None,
            "steps": [{"index": step.index, "id": step.step_id, "op": step.op, "params": _json_value(step.params)} for step in planned],
            "outputs": [str(path) for path in outputs],
            "output_collisions": [],
            "required_capabilities": sorted(capabilities),
            "requires_ui": requires_ui,
            "document_owner": document_owner,
        }
        return WorkflowPlan(recipe, bound, source, tuple(planned), tuple(outputs), tuple(sorted(capabilities)), requires_ui, document_owner, preview)

    @staticmethod
    def _bind_arguments(recipe: Recipe, arguments: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(arguments, dict):
            raise WorkflowError("invalid_arguments", "Workflow arguments must be an object")
        unknown = sorted(set(arguments) - set(recipe.parameters))
        if unknown:
            raise WorkflowError("invalid_arguments", "Unknown workflow parameters were supplied", details={"parameters": unknown})
        bound: dict[str, Any] = {}
        for name, definition in recipe.parameters.items():
            if name in arguments:
                raw = arguments[name]
            elif "default" in definition:
                raw = definition["default"]
            elif definition.get("required", True):
                raise WorkflowError("invalid_arguments", f"Required workflow parameter is missing: {name}", details={"parameter": name})
            else:
                continue
            bound[name] = _validate_param_value(raw, definition["type"], name)
        return bound

    @staticmethod
    def _parse_recipe(raw: Any, source: Path) -> Recipe:
        data = _expect_mapping(raw, "root")
        schema_version = data.get("schema_version")
        if isinstance(schema_version, bool) or schema_version != 1:
            raise WorkflowError("invalid_recipe", "Only workflow schema_version 1 is supported", details={"schema_version": schema_version})
        recipe_id = data.get("id")
        if not isinstance(recipe_id, str) or not _RECIPE_ID.fullmatch(recipe_id):
            raise WorkflowError("invalid_recipe", "Recipe ID must use lowercase letters, digits, '.', '_' or '-'", details={"id": recipe_id})

        raw_parameters = _expect_mapping(data.get("parameters", {}), "parameters")
        parameters: dict[str, dict[str, Any]] = {}
        for name, definition in raw_parameters.items():
            if not isinstance(name, str) or not name or not isinstance(definition, dict):
                raise WorkflowError("invalid_recipe", "Parameter definitions must be named objects", details={"parameter": str(name)})
            param_type = definition.get("type")
            if param_type not in _PARAM_TYPES:
                raise WorkflowError("invalid_recipe", f"Unsupported parameter type for '{name}'", details={"parameter": name, "type": param_type})
            if param_type == "new_file":
                extension = definition.get("extension")
                if not isinstance(extension, str) or not re.fullmatch(r"\.[A-Za-z0-9]{1,8}", extension):
                    raise WorkflowError("invalid_recipe", f"new_file parameter '{name}' must declare a simple extension")
            parameters[name] = dict(definition)

        raw_steps = data.get("steps")
        if not isinstance(raw_steps, list) or not raw_steps:
            raise WorkflowError("invalid_recipe", "Recipe steps must be a non-empty array")
        if len(raw_steps) > 100:
            raise WorkflowError("invalid_recipe", "A recipe may contain at most 100 steps")
        steps: list[dict[str, Any]] = []
        for index, raw_step in enumerate(raw_steps):
            step = _expect_mapping(raw_step, f"steps[{index}]")
            op = step.get("op")
            if op not in _STEP_CAPABILITIES:
                raise WorkflowError("invalid_recipe", f"Unsupported workflow operation: {op}", details={"step": index, "op": op})
            if "id" in step and (not isinstance(step["id"], str) or not step["id"].strip()):
                raise WorkflowError("invalid_recipe", f"Step {index} has an invalid id")
            WorkflowRegistry._validate_step(step, index, parameters)
            steps.append(dict(step))

        input_spec = data.get("input")
        if input_spec is not None:
            if not isinstance(input_spec, dict) or set(input_spec) != {"param"}:
                raise WorkflowError("invalid_recipe", "Recipe input must reference one input_file parameter")
            name = input_spec["param"]
            if name not in parameters or parameters[name]["type"] != "input_file":
                raise WorkflowError("invalid_recipe", "Recipe input must reference an input_file parameter", details={"parameter": name})
        target_document = data.get("target_document")
        if target_document is not None and target_document != "active_gui":
            raise WorkflowError("invalid_recipe", "target_document supports only 'active_gui'")

        has_ui = any(step["op"] == "ui_menu" for step in steps)
        if has_ui:
            if target_document != "active_gui" or input_spec is not None:
                raise WorkflowError("invalid_recipe", "UI recipes must target active_gui and cannot declare a file input")
            if any(step["op"] != "ui_menu" for step in steps):
                raise WorkflowError("invalid_recipe", "UI recipes may contain only semantic UI steps")
        elif input_spec is None:
            raise WorkflowError("invalid_recipe", "File workflows must declare an input file")

        for reference in _references({"input": input_spec, "steps": steps}):
            if reference not in parameters:
                raise WorkflowError("invalid_recipe", f"Recipe references an undefined parameter: {reference}", details={"parameter": reference})
        outputs = data.get("outputs", [])
        if not isinstance(outputs, list) or not all(isinstance(item, dict) for item in outputs):
            raise WorkflowError("invalid_recipe", "Recipe outputs must be an array of objects")
        return Recipe(recipe_id, schema_version, parameters, tuple(steps), input_spec, target_document, tuple(outputs), source, data)

    @staticmethod
    def _validate_step(step: dict[str, Any], index: int, parameters: dict[str, dict[str, Any]]) -> None:
        op = step["op"]
        allowed = {
            "replace_text": {"op", "id", "layer_path", "text"},
            "resize": {"op", "id", "width", "preserve_aspect"},
            "export": {"op", "id", "format", "path"},
            "ui_menu": {"op", "id", "menu_path", "expected"},
        }[op]
        extra = sorted(set(step) - allowed)
        if extra:
            raise WorkflowError("invalid_recipe", f"Step {index} has unsupported fields", details={"step": index, "fields": extra})
        if op == "replace_text":
            layer = step.get("layer_path")
            if not isinstance(layer, list) or not layer or not all(isinstance(part, str) and part for part in layer):
                raise WorkflowError("invalid_recipe", f"replace_text step {index} requires a non-empty layer_path array")
            cls = WorkflowRegistry
            cls._validate_expression(step.get("text"), "string", parameters, f"steps[{index}].text")
        elif op == "resize":
            width = step.get("width")
            if isinstance(width, bool) or not isinstance(width, int) or width < 1:
                raise WorkflowError("invalid_recipe", f"resize step {index} requires a positive integer width")
            aspect = step.get("preserve_aspect", True)
            if not isinstance(aspect, bool):
                raise WorkflowError("invalid_recipe", f"resize step {index} preserve_aspect must be boolean")
        elif op == "export":
            format_name = step.get("format")
            if format_name not in {"png", "jpg", "jpeg"}:
                raise WorkflowError("invalid_recipe", f"export step {index} supports png, jpg or jpeg")
            cls = WorkflowRegistry
            cls._validate_expression(step.get("path"), "new_file", parameters, f"steps[{index}].path")
        elif op == "ui_menu":
            menu_path = step.get("menu_path")
            if not isinstance(menu_path, list) or not menu_path or not all(isinstance(part, str) and part.strip() for part in menu_path):
                raise WorkflowError("invalid_recipe", f"ui_menu step {index} requires a menu_path array")
            expected = step.get("expected")
            if not isinstance(expected, dict) or not expected.get("kind"):
                raise WorkflowError("invalid_recipe", f"ui_menu step {index} requires an expected condition with a kind")
            for ref in _references(expected):
                if ref not in parameters:
                    raise WorkflowError("invalid_recipe", f"UI condition references an undefined parameter: {ref}", details={"parameter": ref})

    @staticmethod
    def _validate_expression(value: Any, expected_type: str, parameters: dict[str, dict[str, Any]], field_name: str) -> None:
        if isinstance(value, dict):
            if set(value) != {"param"} or not isinstance(value["param"], str):
                raise WorkflowError("invalid_recipe", f"{field_name} must be a literal or a parameter reference")
            name = value["param"]
            definition = parameters.get(name)
            allowed_types = {expected_type}
            if expected_type == "string":
                allowed_types = {"string"}
            if not definition or definition["type"] not in allowed_types:
                raise WorkflowError("invalid_recipe", f"{field_name} references a parameter of the wrong type", details={"parameter": name, "expected": expected_type})
            return
        if expected_type == "string" and not isinstance(value, str):
            raise WorkflowError("invalid_recipe", f"{field_name} must be a string")
        if expected_type == "new_file" and not isinstance(value, str):
            raise WorkflowError("invalid_recipe", f"{field_name} must be a new_file parameter reference")


RecipeRegistry = WorkflowRegistry
