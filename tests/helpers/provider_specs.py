"""Check consumed operations against the bundled provider specifications."""

lazy import json
lazy import re
lazy from functools import cache
lazy from pathlib import Path
lazy from typing import Any

lazy import httpx2
lazy import pytest
lazy from jsonschema import Draft202012Validator, ValidationError

lazy from overture.catalog_contract.contract import is_array, is_object


def _nullable(value: Any) -> Any:
    if is_array(value):
        return [_nullable(item) for item in value]
    if not is_object(value):
        return value
    result = {key: _nullable(item) for key, item in value.items()}
    if result.pop("nullable", False):
        return {"anyOf": [result, {"type": "null"}]}
    return result


@cache
def _document(provider: str) -> dict[str, Any]:
    path = Path(__file__).resolve().parents[2] / "openapi" / f"{provider}-openapi.json"
    try:
        content = path.read_text()
    except FileNotFoundError:
        pytest.fail(
            f"Missing upstream OpenAPI specification for {provider} at '{path}'. "
            "Run `uv run python -m scripts.provider_specs` to prepare "
            "provider specifications.",
            pytrace=False,
        )
    return _nullable(json.loads(content))


class ProviderSpec:
    def __init__(self, provider: str, prefix: str = "") -> None:
        self.provider = provider
        self.prefix = prefix
        self.document = _document(provider)
        self._validators: dict[str, Any] = {}

    def resolve(self, schema: dict[str, Any]) -> dict[str, Any]:
        while "$ref" in schema:
            result = self.document
            for key in schema["$ref"].removeprefix("#/").split("/"):
                result = result[key]
            schema = result
        return schema

    def validate(self, value: object, schema: dict[str, Any]) -> None:
        key = json.dumps(schema, sort_keys=True)
        validator: Any = self._validators.get(key)
        if validator is None:
            validator = Draft202012Validator(
                {**schema, "components": self.document["components"]}
            )
            self._validators[key] = validator
        try:
            validator.validate(value)
        except ValidationError as exc:
            raise AssertionError(f"{list(exc.absolute_path)}: {exc.message}") from None

    def _parameter(self, value: str, schema: dict[str, Any]) -> None:
        schema = self.resolve(schema)
        converted: object = value
        kind = self.resolve(schema.get("anyOf", [schema])[0]).get("type")
        match kind:
            case "integer":
                converted = int(value)
            case "boolean":
                # Plex writes a flag as a number.
                flags = {"0", "1"} if self.provider == "plex" else {"true", "false"}
                assert value in flags
                converted = value in {"true", "1"}
            case "array":
                converted = value.split(",")
            case _:
                pass
        self.validate(converted, schema)

    def _template(self, method: str, path: str) -> str:
        """Return the published path that *path* calls."""
        paths = self.document["paths"]
        # A path named in full is the operation over one holding a placeholder.
        for name in sorted(paths, key=lambda name: name.count("{")):
            if method in paths[name] and re.fullmatch(
                re.sub(r"\{[^}]+\}", "[^/]+", name), path
            ):
                return name
        raise AssertionError(f"Undocumented: {method} {path}")

    def check(self, request: httpx2.Request) -> None:
        """Hold *request* to the parameters of the operation it calls."""
        path, method = (
            request.url.path.removeprefix(self.prefix),
            request.method.lower(),
        )
        template = self._template(method, path)
        # A placeholder and its value stand between the same slashes.
        path_values = {
            name.strip("{}"): value
            for name, value in zip(template.split("/"), path.split("/"), strict=True)
            if name.startswith("{")
        }
        path_item = self.document["paths"][template]
        operation = path_item[method]
        query = dict(request.url.params)
        # Plex documents these as global parameters in API Info, not per operation.
        if self.provider == "plex":
            for name, kind in {
                "includeFields": "string",
                "excludeFields": "string",
                "excludeElements": "string",
                "includeChildren": "integer",
                "X-Plex-Container-Start": "integer",
                "X-Plex-Container-Size": "integer",
            }.items():
                if name in query:
                    assert name in self.document["info"]["description"]
                    self._parameter(query.pop(name), {"type": kind})
        objects: list[dict[str, Any]] = []
        for raw in [*path_item.get("parameters", []), *operation.get("parameters", [])]:
            parameter = self.resolve(raw)
            name, location = parameter["name"], parameter["in"]
            schema = parameter.get("schema", {})
            if location == "query" and schema.get("type") == "object":
                objects.append(schema)
                continue
            values = (
                path_values
                if location == "path"
                else query
                if location == "query"
                else request.headers
            )
            if parameter.get("required"):
                assert name in values, name
            if name in values:
                self._parameter(values[name], schema)
                if location == "query":
                    query.pop(name)
        if objects:
            for schema in objects:
                self.validate(query, schema)
        else:
            assert not query, f"Undocumented query parameters: {query}"
