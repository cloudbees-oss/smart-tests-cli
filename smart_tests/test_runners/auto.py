import sys
from typing import List

import click

from ..args4p.exceptions import BadCmdLineException
from ..commands.subset import Subset
from ..testpath import TestPath
from . import smart_tests
from .pytest import pytest_node_id


def auto_test_id(test_path: TestPath) -> str | None:
    """
    The line `subset auto` prints for a test path: `<kind> <id>`, split at the first space.

    The kind comes from the shape of the test path, not from the test framework, which `subset auto`
    doesn't know. Frameworks that record the same shape use the same IDs:

    - `pytest <node id>`: exactly a file, a class and a test case, with a .py file
    - `class <class name>`: exactly a class (Maven, Gradle, Ant, ...)
    - `file <file>`: exactly a file, as it was recorded (Jest, Vitest, RSpec, ...)

    None for any other test path, and for an ID that can't be one plain line.
    """
    types = [c.get('type') for c in test_path]
    if types == ['file', 'class', 'testcase']:
        kind, test_id = 'pytest', pytest_node_id(test_path)
    elif types == ['class']:
        kind, test_id = 'class', test_path[0].get('name')
    elif types == ['file']:
        kind, test_id = 'file', test_path[0].get('name')
    else:
        return None

    if not _is_plain_line(test_id):
        return None
    return f"{kind} {test_id}"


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

    Prints one line per test to skip, '<kind> <id>': 'pytest <node id>', 'class <class name>' or
    'file <file>'. A test whose test path doesn't fit any kind isn't printed, so it runs.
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
        lines = [line for line in (auto_test_id(tp) for tp in output) if line is not None]
        dropped = len(output) - len(lines)
        if dropped:
            click.echo(
                f"Warning: {dropped} of {len(output)} tests to skip have a test path that subset auto can't turn "
                "into a test ID. They will run.",
                err=True)
        if lines:
            print_utf8("\n".join(lines) + "\n")

    client.output_handler = output_handler
    client.run()
