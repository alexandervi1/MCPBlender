"""Schema and validation contract tests for scripting tools."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from server.tools.scripting import (
    ALLOWED_IMPORTS,
    TOOLS,
    EvaluateExpressionParams,
    ExecutePythonParams,
    InstallAddonParams,
)


def test_execute_python_schema_defaults_and_limits() -> None:
    params = ExecutePythonParams(code="x = 1")
    assert params.timeout_seconds == 10.0
    assert params.allowed_imports == sorted(ALLOWED_IMPORTS)
    assert params.return_last_expression is True

    with pytest.raises(ValidationError):
        ExecutePythonParams(code="x = 1", timeout_seconds=0)
    with pytest.raises(ValidationError):
        ExecutePythonParams(code="x = 1", timeout_seconds=121)
    with pytest.raises(ValidationError):
        ExecutePythonParams(code="x = 1", allowed_imports=["numpy"])
    with pytest.raises(ValidationError):
        ExecutePythonParams(code="import numpy")
    with pytest.raises(ValidationError):
        ExecutePythonParams(code="open('x')")


def test_execute_python_description_documents_limits() -> None:
    description = TOOLS["execute_python"].description
    assert "timeout_seconds" in description
    assert "C call" in description
    assert "not a security boundary" in description.lower()
    fields = ExecutePythonParams.model_fields
    assert "seconds" in str(fields["timeout_seconds"].description).lower()
    assert "not a security boundary" in str(fields["allowed_imports"].description).lower()
    assert "last expression" in str(fields["return_last_expression"].description).lower()


def test_evaluate_expression_description_documents_limits() -> None:
    description = TOOLS["evaluate_expression"].description
    assert "timeout_seconds" in description
    assert "C call" in description
    fields = EvaluateExpressionParams.model_fields
    assert "seconds" in str(fields["timeout_seconds"].description).lower()


def test_evaluate_expression_schema_defaults_and_limits() -> None:
    params = EvaluateExpressionParams(expression="1 + 1")
    assert params.timeout_seconds == 5.0
    with pytest.raises(ValidationError):
        EvaluateExpressionParams(expression="1 + 1", timeout_seconds=0)
    with pytest.raises(ValidationError):
        EvaluateExpressionParams(expression="1 + 1", timeout_seconds=61)
    with pytest.raises(ValidationError):
        EvaluateExpressionParams(expression="__import__('os').getcwd()")


def test_execute_python_timeout_maximum_110() -> None:
    params = ExecutePythonParams(code="x = 1", timeout_seconds=110)
    assert params.timeout_seconds == 110
    with pytest.raises(ValidationError):
        ExecutePythonParams(code="x = 1", timeout_seconds=111)


def test_scripting_descriptions_document_watchdog_and_object_mode() -> None:
    execute_description = TOOLS["execute_python"].description
    evaluate_description = TOOLS["evaluate_expression"].description
    assert "trace hook" not in execute_description.lower()
    assert "trace hook" not in evaluate_description.lower()
    assert "watchdog" in execute_description.lower()
    assert "OBJECT mode" in execute_description
    assert "finally: continue" in str(
        ExecutePythonParams.model_fields["timeout_seconds"].description
    )
    assert "trace hook" not in str(
        EvaluateExpressionParams.model_fields["timeout_seconds"].description
    ).lower()


def test_install_addon_description_documents_options() -> None:
    description = TOOLS["install_addon"].description.lower()
    for term in ("path", "enable", "overwrite", "module_name", "source_type", "zip", "py"):
        assert term in description
    fields = InstallAddonParams.model_fields
    assert "overwrite" in str(fields["overwrite"].description).lower()
    assert "source type" in str(fields["source_type"].description).lower()


def test_install_addon_schema_defaults_and_limits() -> None:
    params = InstallAddonParams(path="addon.py")
    assert params.enable is True
    assert params.overwrite is True
    assert params.module_name is None
    assert params.source_type == "auto"
    with pytest.raises(ValidationError):
        InstallAddonParams(path="")
    with pytest.raises(ValidationError):
        InstallAddonParams(path="addon.py", source_type="tar")
