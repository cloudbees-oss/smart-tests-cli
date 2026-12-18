import unittest
from typing import Optional
from unittest.mock import patch

from launchable.utils.launchable_client import CbpWorkspace, LaunchableClient

ORG_ID = "11111111-1111-1111-1111-111111111111"
WS_ID = "22222222-2222-2222-2222-222222222222"


def make_client() -> LaunchableClient:
    # Skip __init__, which needs org/workspace environment variables; get_cbp_url only needs
    # get_cbp_workspace, which each test replaces.
    return LaunchableClient.__new__(LaunchableClient)


class GetCbpUrlTest(unittest.TestCase):
    def get_url(self, cbp: Optional[CbpWorkspace], path: str = "/smart-tests/data/builds/7"):
        client = make_client()
        with patch.object(LaunchableClient, "get_cbp_workspace", return_value=cbp):
            return client.get_cbp_url(path)

    def test_default_workspace_has_no_workspace_segment(self):
        url = self.get_url(CbpWorkspace(ORG_ID, ORG_ID, "acme"))
        self.assertEqual(url, "https://cloudbees.io/acme/smart-tests/data/builds/7")

    def test_non_default_workspace_adds_workspace_segment(self):
        url = self.get_url(CbpWorkspace(ORG_ID, WS_ID, "acme"))
        self.assertEqual(url, f"https://cloudbees.io/acme/{WS_ID}/smart-tests/data/builds/7")

    def test_ids_are_compared_ignoring_case(self):
        url = self.get_url(CbpWorkspace(ORG_ID, ORG_ID.upper(), "acme"))
        self.assertEqual(url, "https://cloudbees.io/acme/smart-tests/data/builds/7")

    def test_no_domain_gives_no_link(self):
        self.assertIsNone(self.get_url(CbpWorkspace(ORG_ID, WS_ID, None)))
        self.assertIsNone(self.get_url(CbpWorkspace(ORG_ID, WS_ID, "")))

    def test_not_a_cbp_workspace_gives_no_link(self):
        self.assertIsNone(self.get_url(None))

    def test_domain_is_percent_encoded(self):
        url = self.get_url(CbpWorkspace(ORG_ID, ORG_ID, "a b/c"))
        self.assertEqual(url, "https://cloudbees.io/a%20b%2Fc/smart-tests/data/builds/7")


class GetCbpWorkspaceTest(unittest.TestCase):
    def test_parses_domain_and_tolerates_a_missing_one(self):
        class Response:
            def __init__(self, data):
                self._data = data

            def raise_for_status(self):
                pass

            def json(self):
                return self._data

        for body, expected_domain in [
            ({"organizationCbpId": ORG_ID, "workspaceCbpId": WS_ID, "organizationCbpDomain": "acme"}, "acme"),
            ({"organizationCbpId": ORG_ID, "workspaceCbpId": WS_ID, "organizationCbpDomain": None}, None),
            # an older server that doesn't send the field yet
            ({"organizationCbpId": ORG_ID, "workspaceCbpId": WS_ID}, None),
        ]:
            client = make_client()
            client._cbp_workspace_cache = None
            with patch.object(LaunchableClient, "_get_workspace_state", return_value={"is_cbp_workspace": True}), \
                    patch.object(LaunchableClient, "request", return_value=Response(body)):
                cbp = client.get_cbp_workspace()
            self.assertEqual(cbp, CbpWorkspace(ORG_ID, WS_ID, expected_domain))
