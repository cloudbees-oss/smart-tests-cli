import io
import os
from unittest import TestCase, mock

import responses  # type: ignore

from smart_tests.test_runners.auto import print_utf8
from smart_tests.utils.http_client import get_base_url
from tests.cli_test_case import CliTestCase

# Environment presented by a GitHub Actions job, where CI-aaS runs subset auto
GITHUB_ACTIONS_ENV = {
    "SMART_TESTS_TOKEN": CliTestCase.smart_tests_token,
    "GITHUB_ACTIONS": "true",
    "GITHUB_RUN_ID": "12345678",
    "GITHUB_RUN_ATTEMPT": "1",
    "GITHUB_REPOSITORY": "cloudbees-oss/smart-tests-cli",
    "GITHUB_JOB": "unit-tests",
    "RUNNER_NAME": "GitHub Actions 1",
}


def go_path(package, name, *subtests):
    """A Go test path as `record tests go-test` stores it: the last package segment, the test, its subtests"""
    return [{"type": "class", "name": package}, {"type": "testcase", "name": name}] + \
        [{"type": "subtest", "name": s} for s in subtests]


# The command CI-aaS runs
SUBSET_AUTO = ("subset", "auto", "--from-github-actions", "--get-tests-from-previous-sessions",
               "--output-exclusion-rules")


class AutoTest(CliTestCase):
    def setUp(self):
        # Before super().setUp(), which registers the mocked API at the base URL of this environment
        self.enterContext(mock.patch.dict(os.environ, GITHUB_ACTIONS_ENV, clear=True))
        super().setUp()

    def _respond(self, json=None, status=200):
        responses.replace(
            responses.POST,
            f"{get_base_url()}/intake/organizations/{self.organization}/workspaces/{self.workspace}/subset",
            json=json if json is not None else self._response("pytest"),
            status=status)

    def _response(self, recorded_cli_profile):
        """The stored paths of every shape, to skip, and the profile the server returns"""
        response = self.load_json_from_file(self.test_files_dir.joinpath('subset_response.json'))
        if recorded_cli_profile is not None:
            response["recordedCliProfile"] = recorded_cli_profile
        return response

    def _assert_no_subset_request(self):
        self.assertFalse([c for c in responses.calls if (c.request.url or '').endswith('/subset')])

    def _assert_prints(self, result, lines, kind):
        self.assert_success(result)
        expected = "".join(line + "\n" for line in [f"# smart-tests kind={kind}"] + lines)
        self.assertEqual(result.stdout_bytes, expected.encode('utf-8'))
        self.assertIn(f"{22 - len(lines)} of 22 tests to skip have a test path that subset auto can't turn into a "
                      f"{kind} test ID. They will run.", result.stderr)

    @responses.activate
    def test_subset_prints_pytest_node_ids_for_pytest(self):
        self._respond(self._response("pytest"))

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self._assert_prints(result, [
            "tests/test_a.py::test_x",
            "tests/test_a.py::TestCalc::test_mul[2]",
            "tests/test_a.py::test_q[a b::c]",
            "test_top.py::test_y",
            "tests/test_ü.py::test_日本",
        ], "pytest")

    @responses.activate
    def test_subset_prints_class_names_for_maven_gradle_and_ant(self):
        for profile in ("maven", "gradle", "ant"):
            with self.subTest(profile=profile):
                self._respond(self._response(profile))

                result = self.cli(*SUBSET_AUTO, mix_stderr=False)

                self._assert_prints(result, ["com.example.FooTest", "com.example.FooTest$Inner"], "class")

    @responses.activate
    def test_subset_prints_files_for_jest_and_vitest(self):
        for profile in ("jest", "vitest"):
            with self.subTest(profile=profile):
                self._respond(self._response(profile))

                result = self.cli(*SUBSET_AUTO, mix_stderr=False)

                self._assert_prints(result, ["src/a.test.ts", "src/my dir/a.test.ts"], "file")

    @responses.activate
    def test_subset_prints_files_as_stored_without_base(self):
        self._respond(self._response("jest"))

        result = self.cli(*SUBSET_AUTO, "--base", "src", mix_stderr=False)

        self._assert_prints(result, ["src/a.test.ts", "src/my dir/a.test.ts"], "file")

    @responses.activate
    def test_subset_prints_only_the_header_when_every_test_is_dropped(self):
        self._respond({"testPaths": [[{"type": "class", "name": "com.example.BarTest"}]],
                       "rest": [[{"type": "class", "name": "com.example.FooTest"}]],
                       "subsettingId": 456, "recordedCliProfile": "pytest"})

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        # the list is for pytest and skips nothing
        self.assertEqual(result.stdout, "# smart-tests kind=pytest\n")
        self.assertIn("1 of 1 tests to skip have a test path that subset auto can't turn into a pytest test ID.",
                      result.stderr)

    @responses.activate
    def test_subset_prints_nothing_before_any_results_are_recorded(self):
        self._respond(self._response(None))

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "")
        self.assertIn("no test results are recorded for this test suite yet, so all 22 tests to skip will run.",
                      result.stderr)

    @responses.activate
    def test_subset_prints_nothing_for_an_unsupported_profile(self):
        self._respond(self._response("cypress"))

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "")
        self.assertIn("subset auto doesn't support the cypress profile yet, so all 22 tests to skip will run.",
                      result.stderr)

    @responses.activate
    def test_subset_never_prints_an_id_that_a_test_to_run_also_has(self):
        # A class recorded twice, once to skip and once to run: skipping it would skip the one to run
        self._respond({"testPaths": [[{"type": "class", "name": "com.example.A"}]],
                       "rest": [[{"type": "class", "name": "com.example.A"}], [{"type": "class", "name": "com.example.B"}]],
                       "subsettingId": 456, "recordedCliProfile": "maven"})

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "# smart-tests kind=class\ncom.example.B\n")

    def _respond_go(self, to_skip, to_run=(go_path("other", "TestRun"),)):
        # With --output-exclusion-rules, the tests to skip are the subset's rest. With no test to run, nothing is
        # printed, so there is one by default.
        self._respond({"testPaths": list(to_run), "rest": list(to_skip), "subsettingId": 456,
                       "recordedCliProfile": "go-test"})

    @responses.activate
    def test_subset_prints_package_and_test_names_for_go(self):
        self._respond_go([
            go_path("store", "TestFoo"),
            [{"type": "file", "name": "pkg/store/x_test.go"}] + go_path("store", "TestBar"),
            go_path("http", "ExampleServe"),
        ])

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "# smart-tests kind=go\nstore TestFoo\nstore TestBar\nhttp ExampleServe\n")
        self.assertNotIn("can't turn into", result.stderr)

    @responses.activate
    def test_subset_go_never_prints_a_subtest_or_a_parent_whose_subtest_runs(self):
        # Skipping TestA would also skip its subtest z, which has to run
        self._respond_go([
            go_path("store", "TestA", "x"),
            go_path("store", "TestA"),
            go_path("store", "TestB"),
            go_path("store", "TestB", "y"),
        ], to_run=[go_path("store", "TestA", "z")])

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "# smart-tests kind=go\nstore TestB\n")
        self.assertIn("3 of 4 tests to skip have a test path that subset auto can't turn into a go test ID. They will run.",
                      result.stderr)

    @responses.activate
    def test_subset_go_never_prints_a_test_that_runs_under_another_file(self):
        # The printed ID has no file, so a test to run under another file would be skipped with it
        self._respond_go([
            [{"type": "file", "name": "pkg/store/x_test.go"}] + go_path("store", "TestA"),
            go_path("store", "TestB"),
            go_path("store", "TestC"),
        ], to_run=[
            [{"type": "file", "name": "internal/store/x_test.go"}] + go_path("store", "TestA"),
            [{"type": "file", "name": "internal/store/x_test.go"}] + go_path("store", "TestB", "y"),
        ])

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "# smart-tests kind=go\nstore TestC\n")
        self.assertIn("2 of 3 tests to skip", result.stderr)

    @responses.activate
    def test_subset_go_drops_names_the_plugin_rejects(self):
        self._respond_go([
            go_path("store", "helper"),
            go_path("my pkg", "TestA"),
            go_path("store", "Test.*"),
            go_path("#store", "TestA"),
            go_path("store", "TestOK"),
        ])

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "# smart-tests kind=go\nstore TestOK\n")
        self.assertIn("4 of 5 tests to skip", result.stderr)

    @responses.activate
    def test_subset_go_prints_a_test_once(self):
        self._respond_go([
            go_path("store", "TestA"),
            [{"type": "file", "name": "a_test.go"}] + go_path("store", "TestA"),
        ])

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "# smart-tests kind=go\nstore TestA\n")
        self.assertNotIn("can't turn into", result.stderr)

    @responses.activate
    def test_subset_sends_auto_with_zero_input_subsetting(self):
        self._respond()

        # stdin isn't read
        result = self.cli(*SUBSET_AUTO, mix_stderr=False, input="tests/test_a.py::test_x\n")

        self.assert_success(result)
        payload = self.decode_request_body(self.find_request('/subset').request.body)
        self.assertEqual(payload["testRunner"], "auto")
        self.assertEqual(payload["getTestsFromPreviousSessions"], True)
        self.assertEqual(payload["testPaths"], [])
        self.assertEqual(payload["fromGithubActions"], True)
        # Intake rejects an auto subset with either
        self.assertNotIn("subsettingId", payload)
        self.assertNotIn("dropFailureRateThreshold", payload)

    @responses.activate
    def test_subset_prints_nothing_in_observation_mode(self):
        response = self._response("pytest")
        response["isObservation"] = True
        self._respond(response)

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "")

    @responses.activate
    def test_subset_prints_nothing_while_the_model_is_in_training(self):
        response = self._response("pytest")
        response["isBrainless"] = True
        self._respond(response)

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "")

    @responses.activate
    def test_subset_prints_nothing_for_an_empty_result(self):
        self._respond({"testPaths": [], "rest": [], "subsettingId": 456})

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(result.stdout, "")

    @responses.activate
    def test_subset_prints_nothing_on_an_api_error(self):
        # 400 too: Intake rejects an auto request it can't serve, and the job must still run every test
        for status in (400, 500):
            with self.subTest(status=status):
                self._respond({}, status=status)

                result = self.cli(*SUBSET_AUTO, mix_stderr=False)

                self.assert_success(result)
                self.assertEqual(result.stdout, "")
                self.assertIn("Warning: the service failed to subset", result.stderr)

    @responses.activate
    def test_subset_fails_on_422(self):
        self._respond({}, status=422)

        result = self.cli(*SUBSET_AUTO, mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertEqual(result.stdout, "")

    @responses.activate
    def test_subset_needs_zero_input_subsetting(self):
        result = self.cli("subset", "auto", "--from-github-actions", "--output-exclusion-rules", mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("subset auto needs --get-tests-from-previous-sessions", result.stderr)
        self._assert_no_subset_request()

    @responses.activate
    def test_subset_rejects_an_input_snapshot(self):
        result = self.cli(*SUBSET_AUTO, "--input-snapshot-id", "123", mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("subset auto can't be used with --input-snapshot-id", result.stderr)
        self._assert_no_subset_request()

    @responses.activate
    def test_subset_needs_output_exclusion_rules(self):
        result = self.cli("subset", "auto", "--from-github-actions", "--get-tests-from-previous-sessions",
                          mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("subset auto needs --output-exclusion-rules", result.stderr)
        self._assert_no_subset_request()

    @responses.activate
    def test_subset_rejects_rest(self):
        result = self.cli(*SUBSET_AUTO, "--rest", os.path.join(self.dir, "rest.txt"), mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("subset auto can't be used with --rest", result.stderr)
        self._assert_no_subset_request()

    @responses.activate
    def test_there_is_no_record_tests_auto(self):
        result = self.cli("record", "tests", "auto", "--session", self.session, "report.xml", mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("Unknown command: auto", result.stderr)

    @responses.activate
    def test_there_is_no_detect_flakes_auto(self):
        result = self.cli("detect-flakes", "auto", "--session", self.session, mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("Unknown command: auto", result.stderr)


class PrintUtf8Test(TestCase):
    def test_writes_utf8_whatever_the_locale_encoding(self):
        text = "# smart-tests kind=pytest\ntests/test_ü.py::test_x\ntests/test_日本.py::test_y\n"
        out = io.BytesIO()
        # e.g. redirected stdout on Windows, which can't encode the 日本 line
        stdout = io.TextIOWrapper(out, encoding='cp1252')
        with mock.patch('sys.stdout', stdout):
            print_utf8(text)
        written = out.getvalue()
        stdout.detach()  # so that closing the wrapper doesn't close out

        self.assertEqual(written, text.encode('utf-8'))
