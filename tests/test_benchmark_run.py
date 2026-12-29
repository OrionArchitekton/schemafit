"""benchmarks/run.py prints totals only for a complete run over distinct inputs."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import pathlib
import subprocess

import pytest

from schemafit import __version__
from schemafit.cli import main as schemafit_cli

_SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "benchmarks" / "run.py"
_GOOD = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"x": {"type": "string"}},
    "required": ["x"],
}
_BAD = {"type": "object", "properties": {"x": {"type": "string"}}}


@pytest.fixture
def bench(monkeypatch, tmp_path, capsys):
    """Run the script over ``{file name: text}`` with this checkout's CLI.

    ``answer(exit code, stdout)`` can replace what the CLI says about ``two.json``.
    """
    spec = importlib.util.spec_from_file_location("benchmark_run", _SCRIPT)
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    def run(files, answer=None):
        def _schemafit(args, **kwargs):
            assert args[:2] == ["schemafit", "lint"]
            assert "--live-verify" not in args
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = schemafit_cli(args[1:])
            text = out.getvalue()
            if answer and args[2].endswith("two.json"):
                code, text = answer(code, text)
            return subprocess.CompletedProcess(args, code, text, err.getvalue())

        monkeypatch.setattr(subprocess, "run", _schemafit)
        for name, text in files.items():
            data = text if isinstance(text, bytes) else text.encode("utf-8")
            (tmp_path / name).write_bytes(data)
        code = script.main(str(tmp_path))
        return code, *capsys.readouterr()

    return run


def _assert_stopped(result, *names):
    code, out, err = result
    assert code == 1
    assert out == ""  # no totals
    for name in names:
        assert name in err


def test_lint_findings_are_valid_measurements(bench):
    code, out, err = bench({"one.json": json.dumps(_GOOD), "two.json": json.dumps(_BAD)})
    assert (code, err) == (0, "")
    assert out.splitlines()[:3] == [
        f"schemafit version: {__version__}",
        "schemas: 2 distinct",
        "provider results: 10 completed (5 per schema)",
    ]
    assert "error for >=1 provider: 1 (50%)" in out
    assert "no finding for any of the five: 1 (50%)" in out


@pytest.mark.parametrize("text", ["true", "false"])
def test_true_and_false_are_schemas(bench, text):
    code, out, err = bench({"one.json": json.dumps(_GOOD), "two.json": text})
    assert (code, err) == (0, "")
    assert "schemas: 2 distinct" in out
    assert "error for >=1 provider: 1 (50%)" in out  # the root has to be an object


@pytest.mark.parametrize(
    "text",
    ["{", "", "404: Not Found", b"\xff\xfe\x00", "[]", "null", "1", "[" * 100_000],
    ids=["cut", "empty", "text", "binary", "list", "null", "number", "deep"],
)
def test_a_broken_input_stops_the_run(bench, text):
    _assert_stopped(bench({"one.json": json.dumps(_GOOD), "two.json": text}), "two.json")


def test_every_broken_input_is_named(bench):
    files = {"one.json": "{", "ok.json": json.dumps(_GOOD), "two.json": "{"}
    _assert_stopped(bench(files), "one.json", "two.json")


def test_an_input_that_cannot_be_opened_stops_the_run(bench, tmp_path):
    (tmp_path / "two.json").mkdir()
    _assert_stopped(bench({"one.json": json.dumps(_GOOD)}), "two.json")


@pytest.mark.parametrize("indent", [None, 4])
def test_identical_inputs_stop_the_run(bench, indent):
    """The same schema under two names would count twice, however it is laid out."""
    files = {"one.json": json.dumps(_GOOD), "two.json": json.dumps(_GOOD, indent=indent)}
    _assert_stopped(bench(files), "one.json", "two.json")


def _without(change):
    """An answer whose report was changed by ``change(entry of the schema)``."""

    def answer(code, text):
        report = json.loads(text)
        change(next(iter(report.values())))
        return code, json.dumps(report)

    return answer


_FINDING = {"severity": "error", "keyword": "minLength", "rule_id": "r", "json_pointer": "#"}


@pytest.mark.parametrize(
    "findings",
    [
        None, {}, "", 0, False, {"0": _FINDING}, "minLength", [None], [_FINDING, "minLength"], [{}],
        [{**_FINDING, "severity": "bad"}], [{**_FINDING, "severity": None}],
        [{**_FINDING, "keyword": ["minLength"]}],
        [{key: value for key, value in _FINDING.items() if key != "keyword"}],
    ],
    ids=json.dumps,
)  # fmt: skip
def test_findings_that_are_not_a_list_of_findings_stop_the_run(bench, findings):
    files = {"one.json": json.dumps(_GOOD), "two.json": json.dumps(_BAD)}
    answer = _without(lambda entry: entry["gemini"].update(findings=findings))
    _assert_stopped(bench(files, answer), "two.json")


@pytest.mark.parametrize(
    "answer",
    [
        _without(lambda entry: entry.pop("cohere")),
        _without(lambda entry: entry["gemini"].pop("findings")),
        _without(lambda entry: entry.update(openai=None)),
        _without(lambda entry: entry.clear()),
        lambda code, text: (code, "{}"),
        lambda code, text: (code, "[]"),
        lambda code, text: (code, ""),
        lambda code, text: (code, text[:-20]),
        lambda code, text: (3, text),  # only 0 and 1 are results of a check
        lambda code, text: (0, text),
        _without(lambda entry: [result.update(findings=[]) for result in entry.values()]),
        lambda code, text: (code, text.replace("two.json", "one.json")),
    ],
    ids=["provider", "findings", "null", "no-provider", "object", "list", "empty", "cut", "exit",
         "exit 0 with errors", "exit 1 without errors", "another file"],
)  # fmt: skip
def test_a_report_that_does_not_answer_the_question_stops_the_run(bench, answer):
    files = {"one.json": json.dumps(_GOOD), "two.json": json.dumps(_BAD)}
    _assert_stopped(bench(files, answer), "two.json")


def test_no_schema_at_all_is_an_error(bench):
    code, out, _err = bench({})
    assert (code, out) == (2, "")
