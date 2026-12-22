import json
from typing import IO, Annotated, Any, Dict, List, Tuple

import click

import smart_tests.args4p.typer as typer
from smart_tests import args4p
from smart_tests.app import Application
from smart_tests.args4p.converters import fileText
from smart_tests.args4p.exceptions import BadCmdLineException
from smart_tests.utils.commands import Command
from smart_tests.utils.exceptions import print_error_and_die
from smart_tests.utils.fail_fast_mode import set_fail_fast_mode, warn_and_exit_if_fail_fast_mode
from smart_tests.utils.smart_tests_client import SmartTestsClient
from smart_tests.utils.tracking import Tracking, TrackingClient

# the server rejects larger batches, so fail early with a clearer message
MAX_ITEMS = 500

# matching can take a while for many components, so allow a longer read than the default (5, 60)
DEPLOYMENTS_TIMEOUT = (5, 180)


def _open_versions_file(path: str) -> IO:
    # fileText() raises raw OSError, which args4p would not turn into a usage error.
    # Binary mode, so that decoding (UTF-8, with or without BOM) doesn't depend on the platform locale.
    try:
        return fileText(mode="rb")(path)
    except OSError as e:
        raise ValueError(f"cannot open the file: {e.strerror or e}")


def parse_versions(data: Any) -> Tuple[List[Dict[str, str]], int]:
    """
    Validate the content of a versions.json ({"<component>": "<version>"}).

    :return: (items to send, number of components skipped because their version was blank)
    :raise BadCmdLineException: if the content is invalid, or nothing is left to send
    """
    if not isinstance(data, dict):
        raise BadCmdLineException(
            'The versions file must be a JSON object such as {"COMPONENT": "1.2.3"}, '
            f'but its top level is {type(data).__name__}')

    seen: Dict[str, str] = {}
    items: List[Dict[str, str]] = []
    skipped = 0
    for name, version in data.items():
        if not isinstance(name, str) or not name.strip():
            raise BadCmdLineException(f"The versions file contains an empty component name: {name!r}")
        if not isinstance(version, str):
            raise BadCmdLineException(
                f"The version of component '{name}' must be a string, but it is {type(version).__name__}")
        key = name.lower()
        if key in seen:
            raise BadCmdLineException(
                f"Components '{seen[key]}' and '{name}' differ only by case. Keep one of them")
        seen[key] = name

        version = version.strip()
        if not version:
            skipped += 1
            continue
        items.append({"component": name, "version": version})

    if not items:
        suffix = f" ({skipped} blank values skipped)" if skipped else ""
        raise BadCmdLineException("The versions file has no component with a version" + suffix)
    if len(items) > MAX_ITEMS:
        raise BadCmdLineException(
            f"The versions file has {len(items)} components, but at most {MAX_ITEMS} are allowed")
    return items, skipped


def _reject_duplicate_keys(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    d: Dict[str, Any] = {}
    for k, v in pairs:
        if k in d:
            raise BadCmdLineException(f"The versions file lists component '{k}' more than once")
        d[k] = v
    return d


def load_versions_file(f: IO) -> Tuple[List[Dict[str, str]], int]:
    """Read and validate an opened versions.json. See parse_versions."""
    name = getattr(f, "name", "versions file")
    try:
        with f:
            text = f.read()
        if isinstance(text, bytes):
            text = text.decode("utf-8-sig")
        # a UTF-8 BOM written by Windows tools survives a text-mode read as U+FEFF
        text = text.lstrip("\ufeff")
        data = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except FileNotFoundError:
        raise BadCmdLineException(f"File not found: {name}")
    except json.JSONDecodeError as e:
        raise BadCmdLineException(f"{name} is not valid JSON: {e}")
    except (IOError, UnicodeDecodeError) as e:
        raise BadCmdLineException(f"Cannot read {name}: {e}")
    return parse_versions(data)


def _print_results(items: List[Dict[str, str]], results: List[dict], skipped: int) -> int:
    """Print one row per component and a summary. Return the number of components that did not match."""
    versions = {i["component"]: i["version"] for i in items}
    by_lower = {k.lower(): k for k in versions}
    seen = set()
    rows = []
    counts = {"matched": 0, "not_found": 0, "ambiguous": 0, "invalid": 0}
    for r in results:
        component = str(r.get("component"))
        status = r.get("status")
        key = by_lower.get(component.lower(), component)
        seen.add(key)
        if status == "matched":
            detail = f"build {r.get('build')}"
        elif status == "not_found":
            detail = "no release build has this version. Check for a typo"
        elif status == "ambiguous":
            detail = "several builds match: " + ", ".join(r.get("candidates") or [])
        else:
            status = "invalid"
            detail = r.get("reason") or "rejected by the server"
        counts[status] += 1
        rows.append((component, versions.get(key, "?"), status.upper(), detail))
    for component in versions:
        if component not in seen:
            counts["invalid"] += 1
            rows.append((component, versions[component], "INVALID", "the server returned no result for it"))

    headers = ("COMPONENT", "VERSION", "STATUS", "DETAIL")
    widths = [max(len(str(r[i])) for r in [headers] + rows) for i in range(3)]
    for row in [headers] + rows:
        click.echo("  ".join(str(row[i]).ljust(widths[i]) for i in range(3)) + "  " + row[3])

    summary = (f"{counts['matched']} matched, {counts['not_found']} not found, "
               f"{counts['ambiguous']} ambiguous, {counts['invalid']} invalid")
    if skipped:
        summary += f"; {skipped} skipped because the version was blank"
    click.echo(summary)
    return len(rows) - counts["matched"]


@args4p.command(help="Record a deployment. With --build, sets alias deployment:{environment}:{service} -> build. "
                     "With --file, maps component versions to builds and sets the aliases")
def deployment(
    app: Application,
    build_name: Annotated[str | None, typer.Option(
        "--build",
        help="Build name. Requires --service. Mutually exclusive with --file",
        metavar="NAME",
    )] = None,
    environment: Annotated[str | None, typer.Option(
        "--environment",
        help="Deployment environment name",
        metavar="NAME",
        required=True,
    )] = None,
    service: Annotated[str | None, typer.Option(
        "--service",
        help="Service name. Required with --build, not allowed with --file",
        metavar="NAME",
    )] = None,
    versions_file: Annotated[IO | None, typer.Option(
        "--file",
        help="JSON file mapping component names to deployed versions (see above). Mutually exclusive with --build",
        type=_open_versions_file,
        metavar="FILE",
    )] = None,
):
    """Record a deployment

    With --file, FILE is a JSON file that maps each component name to the version
    deployed for it. List as many components as you need, such as:

    {
      "CM_RES_PROCESS": "6.8.3",
      "ACMD_BOOKING": "3.2.3"
    }

    Each component version is matched to the build that produced it, and the alias
    deployment:{environment}:{component} is set to that build.

    Component names that differ only by case are rejected, and components with a
    blank version are skipped.
    """
    tracking_client = TrackingClient(Command.RECORD_DEPLOYMENT, app=app)

    def die(msg: str):
        print_error_and_die(msg, tracking_client, Tracking.ErrorEvent.USER_ERROR)

    if build_name is not None and versions_file is not None:
        die("--build and --file are mutually exclusive. Specify only one of them")
    if build_name is None and versions_file is None:
        die("Specify either --build (with --service) or --file")
    if versions_file is not None and service is not None:
        die("--service cannot be used with --file. The components are taken from the file")
    if build_name is not None and service is None:
        die("--service is required with --build")
    if environment is None or not environment.strip():
        die("--environment is required")

    client = SmartTestsClient(app=app, tracking_client=tracking_client)
    set_fail_fast_mode(client.is_fail_fast_mode())

    if versions_file is None:
        alias_name = f"deployment:{environment}:{service}"
        try:
            res = client.request("put", f"builds/aliases/{alias_name}", payload={"build": build_name})
            res.raise_for_status()
            click.echo(f"Deployment of '{service}' in '{environment}' now points to build '{build_name}'")
        except Exception as e:
            warn_and_exit_if_fail_fast_mode(f"Failed to record deployment: {e}")
        return

    try:
        items, skipped = load_versions_file(versions_file)
    except BadCmdLineException as e:
        die(str(e))

    try:
        res = client.request("post", "builds/aliases",
                             payload={"environment": environment, "items": items},
                             compress=True, timeout=DEPLOYMENTS_TIMEOUT)
        if app.dry_run:
            # the response is a fake without a real body
            suffix = f" ({skipped} skipped because the version was blank)" if skipped else ""
            click.echo(f"dry run: {len(items)} components would be matched{suffix}")
            return
        if res.status_code in (404, 405):
            warn_and_exit_if_fail_fast_mode(
                f"Failed to record deployment: the server answered HTTP {res.status_code} for --file, so it either "
                "does not support it or serves it at a different path than this CLI expects. "
                "Check that the CLI and the server are on matching versions, or use --build with --service")
            return
        res.raise_for_status()
        results = res.json().get("results", [])
    except Exception as e:
        warn_and_exit_if_fail_fast_mode(f"Failed to record deployment: {e}")
        return

    problems = _print_results(items, results, skipped)
    if problems:
        warn_and_exit_if_fail_fast_mode(
            f"Warning: {problems} of {len(items)} components were not matched to a build, "
            "so their deployment aliases were not updated. Check the versions above")
