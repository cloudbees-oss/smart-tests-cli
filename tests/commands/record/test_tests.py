import gzip
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

import responses  # type: ignore

from smart_tests.commands.record.tests import INVALID_TIMESTAMP, RecordTests, parse_launchable_timeformat, summarize_case_events
from smart_tests.utils.http_client import get_base_url
from tests.cli_test_case import CliTestCase


class TestsTest(CliTestCase):
    report_files_dir = Path(__file__).parent.joinpath(
        '../../data/maven/').resolve()

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_with_group_name(self):
        # also testing the use of @session_file syntax here
        with tempfile.NamedTemporaryFile(mode="w+", delete=False) as tmp:
            tmp.write(self.session)
            tmp.flush()
            session_file = tmp.name

        result = self.cli('record', 'tests', 'maven', '--session', f'@{session_file}', '--group', 'hoge',
                          str(self.report_files_dir) + "**/reports/")

        self.assert_success(result)
        request = json.loads(gzip.decompress(self.find_request('/events').request.body).decode())
        self.assertCountEqual(request.get("group", []), "hoge")

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_filename_in_error_message(self):
        # emulate smart-tests record build

        normal_xml = str(Path(__file__).parent.joinpath('../../data/broken_xml/normal.xml').resolve())
        broken_xml = str(Path(__file__).parent.joinpath('../../data/broken_xml/broken.xml').resolve())
        result = self.cli(
            'record',
            'tests',
            'file',
            '--session',
            self.session,
            normal_xml,
            broken_xml)

        def remove_backslash(input: str) -> str:
            # Hack for Windowns. They containts double escaped backslash such
            # as \\\\
            if sys.platform == "win32":
                return input.replace("\\", "")
            else:
                return input

        # making sure the offending file path name is being printed.
        self.assertIn(remove_backslash(broken_xml), remove_backslash(result.output))

        # normal.xml
        self.assertIn('open_class_user_test.rb', gzip.decompress(self.find_request('/events').request.body).decode())

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_upload_raw_files(self):
        uploads = []

        def callback(request):
            body = request.body
            if hasattr(body, 'read'):
                body = body.read()
            self.assertEqual(int(request.headers['Content-Length']), len(body))
            self.assertTrue(request.headers['Content-Type'].startswith('multipart/form-data; boundary='))
            uploads.append(self.multipart_fields(request.headers['Content-Type'], body))
            return 200, {}, ''

        responses.add_callback(
            responses.POST,
            f"{get_base_url()}/intake/organizations/{self.organization}/workspaces/{self.workspace}"
            f"/builds/{self.build_name}/test_sessions/{self.session_id}/test_result_file",
            callback=callback)

        xml_a = Path(__file__).parent.joinpath('../../data/googletest/output_a.xml').resolve()
        xml_b = Path(__file__).parent.joinpath('../../data/googletest/output_b.xml').resolve()
        result = self.cli('record', 'tests', 'googletest', '--session', self.session, str(xml_a), str(xml_b))

        self.assert_success(result)
        self.assertNotIn("Error uploading raw test result file", result.output)
        self.assertEqual(len(uploads), 2)
        for path in (xml_a, xml_b):
            fields = next(f for f in uploads if f['file'].filename == path.name)
            self.assertEqual(fields['file'].content, path.read_bytes())
            # the file is inside the cwd, so its cwd-relative path is sent along
            expected_relative_path = os.path.relpath(str(path), start=os.getcwd()).replace(os.sep, '/')
            self.assertEqual(fields['relative_path'].content.decode(), expected_relative_path)

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_upload_raw_files_relative_path_from_scan(self):
        uploads = []

        def callback(request):
            body = request.body
            if hasattr(body, 'read'):
                body = body.read()
            uploads.append(self.multipart_fields(request.headers['Content-Type'], body))
            return 200, {}, ''

        responses.add_callback(
            responses.POST,
            f"{get_base_url()}/intake/organizations/{self.organization}/workspaces/{self.workspace}"
            f"/builds/{self.build_name}/test_sessions/{self.session_id}/test_result_file",
            callback=callback)

        result = self.cli('record', 'tests', 'maven', '--session', self.session,
                          str(self.report_files_dir.joinpath('reports')) + "/")

        self.assert_success(result)
        self.assertNotIn("Error uploading raw test result file", result.output)
        self.assertTrue(len(uploads) > 0)
        for fields in uploads:
            # files directly under the scanned base directory, so relative_path is just the filename
            self.assertEqual(fields['relative_path'].content.decode(), fields['file'].filename)

    def test_compute_relative_path_within_base(self):
        base = str(Path(__file__).parent.joinpath('../../data/bazel/bazel-testlogs').resolve())
        f = str(Path(base).joinpath('src/test/java/com/ninjinkun/mylib_test1/test.xml'))
        self.assertEqual(
            RecordTests._compute_relative_path(f, base),
            'src/test/java/com/ninjinkun/mylib_test1/test.xml')

    def test_compute_relative_path_outside_base_is_none(self):
        base = str(Path(__file__).parent.joinpath('../../data/bazel/bazel-testlogs').resolve())
        outside = str(Path(__file__).parent.joinpath('../../data/maven/reports/TEST-1.xml').resolve())
        self.assertIsNone(RecordTests._compute_relative_path(outside, base))

    def test_compute_relative_path_without_base_uses_cwd(self):
        f = os.path.join(os.getcwd(), 'some', 'nested', 'test.xml')
        self.assertEqual(RecordTests._compute_relative_path(f, None), 'some/nested/test.xml')

    def test_compute_relative_path_without_base_outside_cwd_is_none(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            outside = os.path.join(tmpdir, 'test.xml')
            self.assertIsNone(RecordTests._compute_relative_path(outside, None))

    def test_parse_launchable_timeformat(self):
        t1 = "2021-04-01T09:35:47.934+00:00"  # 1617269747.934
        t2 = "2021-05-24T18:29:04.285+00:00"  # 1621880944.285
        t3 = "2021-05-32T26:29:04.285+00:00"  # invalid time format

        parse_launchable_time1 = parse_launchable_timeformat(t1)
        parse_launchable_time2 = parse_launchable_timeformat(t2)

        self.assertEqual(parse_launchable_time1.timestamp(), 1617269747.934)
        self.assertEqual(parse_launchable_time2.timestamp(), 1621880944.285)

        self.assertEqual(INVALID_TIMESTAMP, parse_launchable_timeformat(t3))

    def _case_event(self, test_path, status, duration=0.0):
        return {"type": "case", "testPath": test_path, "status": status, "duration": duration,
                "stdout": "", "stderr": "", "data": None}

    def test_summarize_case_events_single_event_per_test(self):
        """One event per test (the common case, unaffected by flaky/rerun expansion)."""
        passing_path = [{"type": "class", "name": "AppTest"}, {"type": "testcase", "name": "shouldWork"}]
        failing_path = [{"type": "class", "name": "BrokenTest"}, {"type": "testcase", "name": "neverWorks"}]
        events = [
            self._case_event(passing_path, status=1, duration=0.01),
            self._case_event(failing_path, status=0, duration=0.02),
        ]

        test_count, success_count, fail_count, duration = summarize_case_events(events)

        self.assertEqual((test_count, success_count, fail_count), (2, 1, 1))
        self.assertAlmostEqual(duration, (0.01 + 0.02) / 60)

    def test_summarize_case_events_rerun_counts_as_one_test(self):
        """A flaky test (4 FAILED attempts + 1 final PASSED, same testPath) must count as ONE
        test, not five -- this is exactly the bug the raw per-event counting had."""
        flaky_path = [{"type": "class", "name": "FlakyTest"}, {"type": "testcase", "name": "passesEventually"}]
        events = [self._case_event(flaky_path, status=0, duration=0.0) for _ in range(4)]
        events.append(self._case_event(flaky_path, status=1, duration=0.045))

        test_count, success_count, fail_count, duration = summarize_case_events(events)

        self.assertEqual((test_count, success_count, fail_count), (1, 1, 0))
        self.assertAlmostEqual(duration, 0.045 / 60)

    def test_summarize_case_events_normal_and_rerun_mixed(self):
        """A normal test (1 event, PASSED) plus a rerun-fail test (5 events, all FAILED, same
        testPath) should report 2 tests found / 1 passed / 1 failed -- not 6 / 1 / 5."""
        normal_path = [{"type": "class", "name": "AppTest"}, {"type": "testcase", "name": "shouldWork"}]
        rerun_fail_path = [{"type": "class", "name": "AlwaysFailingTest"}, {"type": "testcase", "name": "neverPasses"}]
        events = [self._case_event(normal_path, status=1, duration=0.002)]
        events.append(self._case_event(rerun_fail_path, status=0, duration=0.001))
        events.extend(self._case_event(rerun_fail_path, status=0, duration=0.0) for _ in range(4))

        test_count, success_count, fail_count, duration = summarize_case_events(events)

        self.assertEqual((test_count, success_count, fail_count), (2, 1, 1))
        self.assertAlmostEqual(duration, (0.002 + 0.001) / 60)

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token})
    def test_when_total_test_duration_zero(self):
        zero_duration_xml1 = str(Path(__file__).parent.joinpath('../../data/googletest/output_a.xml').resolve())
        zero_duration_xml2 = str(Path(__file__).parent.joinpath('../../data/googletest/output_b.xml').resolve())
        result = self.cli(
            'record', 'tests', 'googletest',
            '--session', self.session,
            zero_duration_xml1,
            zero_duration_xml2)

        self.assert_success(result)
        self.assertIn("Total test duration is 0.", result.output)


class RecordTestsFromGithubActionsTest(CliTestCase):
    report = str(Path(__file__).parent.joinpath('../../data/pytest/report.xml').resolve())

    # Environment presented by a GitHub Actions job, as in the subset --from-github-actions tests.
    github_actions_env = {
        "SMART_TESTS_TOKEN": CliTestCase.smart_tests_token,
        "GITHUB_ACTIONS": "true",
        "GITHUB_RUN_ID": "12345678",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REPOSITORY": "cloudbees-oss/smart-tests-cli",
        "GITHUB_JOB": "unit-tests",
        "RUNNER_NAME": "GitHub Actions 1",
    }

    # The githubActions object every request sends instead of a session ID
    job = {
        "githubActionsJobName": "unit-tests",
        "githubActionsRunAttempt": "1",
        "githubActionsRunId": "12345678",
        "githubActionsRunnerName": "GitHub Actions 1",
        "repositoryName": "smart-tests-cli",
        "repositoryOwner": "cloudbees-oss",
    }

    def github_actions_url(self, name):
        # The session's own path, with placeholder IDs: there is no session ID
        return f"{get_base_url()}/intake/organizations/{self.organization}/workspaces/{self.workspace}" \
            f"/builds/-/test_sessions/0/{name}"

    def answer_github_actions(self, status=200):
        responses.add(
            responses.POST,
            self.github_actions_url("events"),
            json={"build": {"id": 456, "build": self.build_name, "createdAt": "2999-01-01T00:00:00.000+00:00"},
                  "testSession": {"id": self.session_id, "buildId": 456, "buildNumber": self.build_name,
                                  "isObservation": False}} if status == 200 else {"reason": "no"},
            status=status)
        responses.add(responses.POST, self.github_actions_url("test_result_file"), status=200)

    def events_payload(self):
        return json.loads(gzip.decompress(self.find_request('/builds/-/test_sessions/0/events').request.body).decode())

    @responses.activate
    @mock.patch.dict(os.environ, github_actions_env, clear=True)
    def test_records_into_the_jobs_session(self):
        self.answer_github_actions()

        result = self.cli('record', 'tests', 'pytest', '--from-github-actions', self.report, mix_stderr=False)

        self.assert_success(result)
        payload = self.events_payload()
        self.assertEqual(payload["githubActions"], self.job)
        self.assertTrue(payload["events"])
        upload = self.find_request('/builds/-/test_sessions/0/test_result_file').request
        body = upload.body if isinstance(upload.body, bytes) else upload.body.read()
        self.assertIn(b'name="githubActions"', body)
        self.assertIn(json.dumps(self.job).encode(), body)
        # No session or build to look up: the session's build may be created by the events request itself, so the
        # report is recorded whatever its age.
        self.assertFalse([c for c in responses.calls if c.request.method == "GET" and "/builds/" in c.request.url])
        self.assertIn(f"{self.build_name}(test session {self.session_id})", result.stdout)

    @responses.activate
    @mock.patch.dict(os.environ, {**github_actions_env, "SMART_TEST_GITHUB_ACTIONS_MATRIX": '{"os": "linux"}'},
                     clear=True)
    def test_sends_the_matrix_as_flavors(self):
        self.answer_github_actions()

        result = self.cli('record', 'tests', 'pytest', '--from-github-actions', self.report, mix_stderr=False)

        self.assert_success(result)
        self.assertEqual(self.events_payload()["githubActions"]["flavors"], {"os": "linux"})

    @responses.activate
    @mock.patch.dict(os.environ, github_actions_env, clear=True)
    def test_an_api_error_records_nothing_and_exits_0(self):
        for status in (422, 500):
            with self.subTest(status=status):
                responses.reset()
                self.answer_github_actions(status)

                result = self.cli('record', 'tests', 'pytest', '--from-github-actions', self.report, mix_stderr=False)

                self.assert_success(result)
                self.assertNotIn("recorded tests for build", result.stdout)

    @responses.activate
    @mock.patch.dict(os.environ, github_actions_env, clear=True)
    def test_with_session_is_an_error(self):
        result = self.cli('record', 'tests', 'pytest', '--from-github-actions', '--session', self.session, self.report,
                          mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("--from-github-actions cannot be used with --session", result.stderr)

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token}, clear=True)
    def test_outside_github_actions_is_an_error(self):
        result = self.cli('record', 'tests', 'pytest', '--from-github-actions', self.report, mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("--from-github-actions requires running inside GitHub Actions", result.stderr)

    @responses.activate
    @mock.patch.dict(os.environ, {k: v for k, v in github_actions_env.items() if k != "GITHUB_JOB"}, clear=True)
    def test_a_missing_variable_is_an_error(self):
        result = self.cli('record', 'tests', 'pytest', '--from-github-actions', self.report, mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("required environment variable(s) not set: GITHUB_JOB", result.stderr)

    @responses.activate
    @mock.patch.dict(os.environ, {"SMART_TESTS_TOKEN": CliTestCase.smart_tests_token}, clear=True)
    def test_neither_session_nor_from_github_actions_is_an_error(self):
        result = self.cli('record', 'tests', 'pytest', self.report, mix_stderr=False)

        self.assert_exit_code(result, 1)
        self.assertIn("Missing option '--session'", result.stderr)
