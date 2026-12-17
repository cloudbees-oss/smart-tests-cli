import codecs
import gzip
import io
import json
import os
import tempfile
import unittest
from unittest import mock

import responses  # type: ignore

from smart_tests.args4p.exceptions import BadCmdLineException
from smart_tests.commands.record.deployment import load_versions_file, parse_versions
from smart_tests.utils.http_client import get_base_url
from tests.cli_test_case import CliTestCase


class DeploymentTest(CliTestCase):
    environment = "staging"
    service = "payment"
    build_name = "jenkins-main-135"
    error_body = "Build 'jenkins-main-135' not found"

    def deployment_url(self):
        alias_name = f"deployment:{self.environment}:{self.service}"
        return (
            f"{get_base_url()}/intake/organizations/{self.organization}"
            f"/workspaces/{self.workspace}/builds/aliases/{alias_name}"
        )

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_record_deployment(self):
        responses.add(responses.PUT, self.deployment_url(), json={}, status=200)

        result = self.cli(
            "record", "deployment",
            "--build", self.build_name,
            "--environment", self.environment,
            "--service", self.service,
        )
        self.assert_success(result)

        put_call = next(c for c in responses.calls if c.request.method == "PUT")
        self.assert_json_orderless_equal(
            {"build": self.build_name},
            json.loads(put_call.request.body)
        )
        self.assertIn(self.service, result.output)
        self.assertIn(self.environment, result.output)
        self.assertIn(self.build_name, result.output)

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_record_deployment_build_not_found(self):
        """Without fail-fast mode: prints warning in yellow, exits 0 (doesn't halt CI)."""
        responses.add(responses.PUT, self.deployment_url(), json={"reason": self.error_body}, status=404)

        result = self.cli(
            "record", "deployment",
            "--build", self.build_name,
            "--environment", self.environment,
            "--service", self.service,
        )
        self.assert_success(result)
        self.assertIn(self.error_body, result.output)


class DeploymentFileParserTest(unittest.TestCase):
    def test_valid(self):
        items, skipped = parse_versions({"A": "1.0", "B": "2.0"})
        self.assertEqual([{"component": "A", "version": "1.0"}, {"component": "B", "version": "2.0"}], items)
        self.assertEqual(0, skipped)

    def test_trims_values(self):
        items, _ = parse_versions({"A": " 1.0\n"})
        self.assertEqual("1.0", items[0]["version"])

    def test_blank_values_skipped_and_counted(self):
        items, skipped = parse_versions({"A": "1.0", "B": "  ", "C": ""})
        self.assertEqual(["A"], [i["component"] for i in items])
        self.assertEqual(2, skipped)

    def test_all_blank_fails(self):
        with self.assertRaises(BadCmdLineException):
            parse_versions({"A": "", "B": " "})

    def test_empty_object_fails(self):
        with self.assertRaises(BadCmdLineException):
            parse_versions({})

    def test_non_object_top_level(self):
        for data in ([], ["A"], "A", 1, None):
            with self.assertRaises(BadCmdLineException):
                parse_versions(data)

    def test_non_string_values(self):
        for v in (1, 1.5, None, True, ["1"], {"a": "b"}):
            with self.assertRaises(BadCmdLineException):
                parse_versions({"A": v})

    def test_blank_name(self):
        for name in ("", "  "):
            with self.assertRaises(BadCmdLineException):
                parse_versions({name: "1.0"})

    def test_case_insensitive_duplicates(self):
        with self.assertRaises(BadCmdLineException) as cm:
            parse_versions({"CM_RES_PROCESS": "1", "cm_res_process": "2"})
        self.assertIn("CM_RES_PROCESS", str(cm.exception))

    def test_duplicate_even_when_one_is_blank(self):
        with self.assertRaises(BadCmdLineException):
            parse_versions({"A": "1", "a": ""})

    def test_limit(self):
        parse_versions({f"C{i}": "1" for i in range(500)})
        with self.assertRaises(BadCmdLineException):
            parse_versions({f"C{i}": "1" for i in range(501)})

    def _load(self, content: bytes):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "versions.json")
            with open(path, "wb") as f:
                f.write(content)
            return load_versions_file(open(path, "rb"))

    def test_load_bom(self):
        items, _ = self._load(codecs.BOM_UTF8 + b'{"A": "1.0"}')
        self.assertEqual([{"component": "A", "version": "1.0"}], items)

    def test_load_invalid_json(self):
        with self.assertRaises(BadCmdLineException):
            self._load(b'{"A": ')

    def test_load_duplicate_key(self):
        with self.assertRaises(BadCmdLineException):
            self._load(b'{"A": "1", "A": "2"}')

    def test_load_missing_file(self):
        f = io.StringIO()
        f.name = "nope.json"  # type: ignore
        f.read = mock.Mock(side_effect=FileNotFoundError())  # type: ignore
        with self.assertRaises(BadCmdLineException):
            load_versions_file(f)


class DeploymentFileTest(CliTestCase):
    environment = "qa"

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        self.url = (f"{get_base_url()}/intake/organizations/{self.organization}"
                    f"/workspaces/{self.workspace}/builds/deployments")

    def write(self, content, name="versions.json", binary=False):
        path = os.path.join(self.tmp, name)
        with open(path, "wb" if binary else "w") as f:
            f.write(content)
        return path

    def run_file(self, path, *extra):
        return self.cli("record", "deployment", "--environment", self.environment, "--file", path, *extra)

    def posts(self):
        return [c for c in responses.calls if c.request.url == self.url]

    def sent_payload(self):
        body = self.posts()[0].request.body
        if isinstance(body, bytes) and body[:2] == b"\x1f\x8b":
            body = gzip.decompress(body)
        return json.loads(body)

    def matched(self, *components):
        return {"results": [{"component": c, "status": "matched", "build": f"{c}-build", "alias": f"deployment:qa:{c}"}
                            for c in components]}

    # C1, C2
    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_option_validation(self):
        path = self.write('{"A": "1"}')
        cases = [
            ("both build and file", ["--build", "b", "--environment", "qa", "--file", path]),
            ("neither", ["--environment", "qa"]),
            ("service with file", ["--environment", "qa", "--file", path, "--service", "s"]),
            ("build without service", ["--build", "b", "--environment", "qa"]),
        ]
        for label, args in cases:
            with self.subTest(label):
                result = self.cli("record", "deployment", *args)
                self.assertNotEqual(0, result.exit_code, result.output)
        self.assertEqual(0, len(self.posts()))

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_environment_required_with_file(self):
        result = self.cli("record", "deployment", "--file", self.write('{"A": "1"}'))
        self.assertNotEqual(0, result.exit_code)
        self.assertEqual(0, len(self.posts()))

    # C3
    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_bad_files_send_nothing(self):
        cases = {
            "missing": os.path.join(self.tmp, "missing.json"),
            "not json": self.write("not json", "a.json"),
            "array": self.write('["A"]', "b.json"),
            "bad type": self.write('{"A": 1}', "c.json"),
            "empty object": self.write("{}", "d.json"),
            "empty file": self.write("", "e.json"),
            "too many": self.write(json.dumps({f"C{i}": "1" for i in range(501)}), "f.json"),
            "case duplicates": self.write('{"A": "1", "a": "2"}', "g.json"),
        }
        for label, path in cases.items():
            with self.subTest(label):
                result = self.run_file(path)
                self.assertNotEqual(0, result.exit_code, result.output)
                self.assertNotIn("Traceback", result.output)
        self.assertEqual(0, len(self.posts()))

    # C4
    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_all_blank_not_sent(self):
        result = self.run_file(self.write('{"A": "", "B": "  "}'))
        self.assertNotEqual(0, result.exit_code)
        self.assertEqual(0, len(self.posts()))

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_success_and_trim_and_blank_skipped(self):
        # C5, C6
        responses.add(responses.POST, self.url, json=self.matched("CM_RES_PROCESS", "ACMD_BOOKING"), status=200)
        path = self.write('{"CM_RES_PROCESS": " 6.8.3\\n", "ACMD_BOOKING": "3.2.3", "EMPTY": "  "}')
        result = self.run_file(path)
        self.assert_success(result)
        self.assertEqual(
            {"environment": "qa", "items": [{"component": "CM_RES_PROCESS", "version": "6.8.3"},
                                            {"component": "ACMD_BOOKING", "version": "3.2.3"}]},
            self.sent_payload())
        self.assertEqual(1, len(self.posts()))
        self.assertIn("CM_RES_PROCESS-build", result.output)
        self.assertIn("2 matched", result.output)
        self.assertIn("1 skipped", result.output)

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_bom_file(self):
        responses.add(responses.POST, self.url, json=self.matched("A"), status=200)
        result = self.run_file(self.write(codecs.BOM_UTF8 + b'{"A": "1.0"}', binary=True))
        self.assert_success(result)
        self.assertEqual("1.0", self.sent_payload()["items"][0]["version"])

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_100_entries(self):
        names = [f"COMP_{i}" for i in range(100)]
        responses.add(responses.POST, self.url, json=self.matched(*names), status=200)
        result = self.run_file(self.write(json.dumps({n: "1.0" for n in names})))
        self.assert_success(result)
        self.assertEqual(100, len(self.sent_payload()["items"]))
        self.assertEqual(1, len(self.posts()))
        self.assertIn("100 matched", result.output)

    def mixed_response(self):
        return {"results": [
            {"component": "A", "status": "matched", "build": "a-build", "alias": "deployment:qa:A"},
            {"component": "B", "status": "not_found"},
            {"component": "C", "status": "ambiguous", "candidates": ["c-1", "c-2"]},
            {"component": "D", "status": "invalid", "reason": "bad name"},
        ]}

    # C7
    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_partial_match_default_mode_exits_zero(self):
        responses.add(responses.POST, self.url, json=self.mixed_response(), status=200)
        result = self.run_file(self.write('{"A": "1", "B": "typo", "C": "3", "D": "4"}'))
        self.assertEqual(0, result.exit_code, result.output)
        for text in ("a-build", "typo", "NOT_FOUND", "c-1, c-2", "bad name", "1 matched", "1 not found",
                     "1 ambiguous", "1 invalid", "Warning"):
            self.assertIn(text, result.output)

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_partial_match_fail_fast_mode_exits_one(self):
        responses.replace(responses.GET, f"{get_base_url()}/intake/organizations/{self.organization}"
                          f"/workspaces/{self.workspace}/state", json={"isFailFastMode": True}, status=200)
        responses.add(responses.POST, self.url, json=self.mixed_response(), status=200)
        result = self.run_file(self.write('{"A": "1", "B": "typo", "C": "3", "D": "4"}'))
        self.assertEqual(1, result.exit_code, result.output)
        self.assertIn("NOT_FOUND", result.output)

    # C8
    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_dry_run(self):
        result = self.cli("--dry-run", "record", "deployment", "--environment", "qa",
                          "--file", self.write('{"A": "1", "B": "2", "C": ""}'))
        self.assert_success(result)
        self.assertIn("dry run: 2 components would be matched", result.output)
        self.assertEqual(0, len(self.posts()))

    # C9
    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_old_server(self):
        for status in (404, 405):
            with self.subTest(status):
                responses.replace(responses.POST, self.url, status=status) if self.posts() else \
                    responses.add(responses.POST, self.url, status=status)
                result = self.run_file(self.write('{"A": "1"}'))
                self.assertEqual(0, result.exit_code, result.output)
                self.assertIn("does not support --file", result.output)
                self.assertNotIn("Traceback", result.output)
