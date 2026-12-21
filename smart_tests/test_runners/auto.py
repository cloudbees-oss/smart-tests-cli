import re
import sys
from typing import List, Set, Tuple

import click

from ..args4p.exceptions import BadCmdLineException
from ..commands.subset import Subset
from ..testpath import TestPath
from . import smart_tests
from .pytest import pytest_node_id

# The kind of test ID that the tests of each CLI profile get, named after the test paths that profile
# records. The list says its kind in its first line, and a test-framework plugin uses only a list of its
# kind. A profile that isn't listed prints nothing: add it here with its plugin.
KIND_BY_PROFILE = {
    'pytest': 'pytest',
    'maven': 'class',
    'gradle': 'class',
    'ant': 'class',
    'jest': 'file',
    'vitest': 'file',
    'go-test': 'go',
}

# A top-level Go test: go test skips tests by name, and a subtest can't share a -skip pattern with them
GO_TEST_NAME = re.compile(r'(Test|Example|Fuzz)\w*')


def header(kind: str) -> str:
    """The first line of a list, which says the kind of all its test IDs. Readers that only know plain
    IDs ignore it, as it starts with '#'."""
    return f"# smart-tests kind={kind}"


def auto_test_id(test_path: TestPath, kind: str) -> str | None:
    """
    The test ID that `subset auto` prints for a test path, as the test framework names the test:

    - kind `pytest`: the node ID of a file, a class and a test case, with a .py file
    - kind `class`: the name of a class
    - kind `file`: a file, as it was recorded
    - kind `go`: the package as recorded (the last segment of its import path), a space, and a top-level test

    None if the test path doesn't have the shape of its kind, and for an ID that can't be one plain line.
    """
    types = [c.get('type') for c in test_path]
    test_id: str | None
    if kind == 'pytest':
        test_id = pytest_node_id(test_path)
    elif kind in ('class', 'file') and types == [kind]:
        test_id = test_path[0].get('name')
    elif kind == 'go':
        test_id = _go_test_id(test_path)
    else:
        test_id = None

    if not _is_plain_line(test_id):
        return None
    return test_id


def _go_package_and_test(test_path: TestPath) -> List[Tuple[str, str]]:
    """The (type, name) of each part of a Go test path but its file, which says nothing the package doesn't."""
    return [(c.get('type') or '', c.get('name') or '') for c in test_path if c.get('type') != 'file']


def _go_test_id(test_path: TestPath) -> str | None:
    parts = _go_package_and_test(test_path)
    if [t for t, _ in parts] != ['class', 'testcase']:
        return None
    (_, package), (_, name) = parts
    if not package or package.split() != [package] or package.startswith('#') or not GO_TEST_NAME.fullmatch(name):
        return None
    return f"{package} {name}"


def go_test_ids(output: List[TestPath], rests: List[TestPath]) -> Tuple[List[str], int]:
    """
    The Go test IDs to print for the tests to skip, each once, and how many tests to skip aren't printed.
    An ID has no file, and skipping a test skips its subtests. So a test isn't printed when any path in the
    tests to run has its package and test (a subtest, or the same test under another file), and no subtest is.
    """
    running: Set[Tuple[str, str]] = set()
    for test_path in rests:
        parts = _go_package_and_test(test_path)
        if [t for t, _ in parts[:2]] == ['class', 'testcase']:
            running.add((parts[0][1], parts[1][1]))
    ids: List[str] = []
    printed: Set[str] = set()
    dropped = 0
    for test_path in output:
        test_id = auto_test_id(test_path, 'go')
        if test_id is None or tuple(test_id.split(' ', 1)) in running:
            dropped += 1
        elif test_id not in printed:
            printed.add(test_id)
            ids.append(test_id)
    return ids, dropped


def _is_plain_line(test_id: str | None) -> bool:
    """
    Readers of the list split it into lines, strip each line and ignore lines that start with '#'.
    So an ID must be one line, without spaces at either end, and not start with '#'.
    """
    if not test_id:
        return False
    return test_id.splitlines() == [test_id] and test_id == test_id.strip() and not test_id.startswith('#')


def print_utf8(text: str):
    """
    Writes to stdout as UTF-8, whatever the locale's encoding is. The list is read as UTF-8, and in the
    locale's encoding (e.g. cp1252 on Windows) a test ID it can't encode would fail the whole list.
    """
    sys.stdout.flush()
    out = click.get_binary_stream('stdout')
    out.write(text.encode('utf-8'))
    out.flush()


@smart_tests.subset
def subset(client: Subset):
    """(Internal) Print the tests to skip as test IDs of any test framework

    Used by CloudBees CI-aaS; not a supported public interface. It may change without notice.

    It doesn't detect the test framework. It sends the internal 'auto' profile, and the real profile is
    set when results are recorded. Needs --get-tests-from-previous-sessions and --output-exclusion-rules,
    and reads no tests from arguments or stdin.

    The server returns the recorded CLI profile (the session's own, else the latest one in its test
    suite), which decides the kind of test ID: 'pytest' (node IDs) for pytest, 'class' (class names) for
    Maven, Gradle and Ant, 'file' (files) for Jest and Vitest, or 'go' ('<package> <TestName>', the package
    as go-test records it: the last segment of its import path) for go-test. Prints a first line
    '# smart-tests kind=<kind>', then one test ID per line for the tests to skip. A test whose test path
    doesn't fit the kind isn't printed, so it runs. Neither is a Go subtest, nor a Go test with any path to
    run (a subtest, or the same test under another file), since skipping a Go test skips its subtests. It
    prints nothing for any other profile, before any results are recorded, with no tests to skip, and when
    the subset has no test to run.
    """

    if not client.is_get_tests_from_previous_sessions:
        raise BadCmdLineException("subset auto needs --get-tests-from-previous-sessions.")
    if client.input_snapshot_id is not None:
        raise BadCmdLineException("subset auto can't be used with --input-snapshot-id.")
    # The output must be the tests to skip: a test that isn't printed then runs.
    if not client.is_output_exclusion_rules:
        raise BadCmdLineException("subset auto needs --output-exclusion-rules.")
    if client.rest:
        raise BadCmdLineException("subset auto can't be used with --rest.")

    # With --output-exclusion-rules, output is the tests to skip, and rests the tests to run
    def output_handler(output: List[TestPath], rests: List[TestPath]):
        if not output:
            return
        profile = client.recorded_cli_profile
        kind = KIND_BY_PROFILE.get(profile) if profile else None
        if kind is None:
            reason = (f"subset auto doesn't support the {profile} profile yet" if profile
                      else "no test results are recorded for this test suite yet")
            click.echo(f"Warning: {reason}, so all {len(output)} tests to skip will run.", err=True)
            return

        if kind == 'go':
            # A test printed once for two of its test paths isn't dropped
            lines, dropped = go_test_ids(output, rests)
        else:
            lines = [line for line in (auto_test_id(tp, kind) for tp in output) if line is not None]
            dropped = len(output) - len(lines)
        if dropped:
            click.echo(
                f"Warning: {dropped} of {len(output)} tests to skip have a test path that subset auto can't turn "
                f"into a {kind} test ID. They will run.",
                err=True)
        # The header even when every test was dropped: the list is for this kind, and skips nothing
        print_utf8("\n".join([header(kind)] + lines) + "\n")

    client.output_handler = output_handler
    client.run()
