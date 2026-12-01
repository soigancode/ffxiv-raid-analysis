import io
import json
import unittest
from copy import deepcopy
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.response import addinfo

from raid_analysis.fflogs import FFLogsClient, FFLogsError, ReportUnavailable, report_reference


REPORT = {
    "code": "AbCd0123456789ef",
    "visibility": "public",
    "revision": 3,
    "segments": 1,
    "startTime": 100_000,
    "endTime": 110_000,
    "zone": {"id": 1},
    "masterData": {"logVersion": 1, "gameVersion": 1, "abilities": []},
    "fights": [{
        "id": 1, "encounterID": 2, "name": "Encounter", "difficulty": 3,
        "kill": False, "inProgress": False, "hasEcho": None, "size": 8,
        "startTime": 50, "endTime": 150, "friendlyPlayers": [1, 2],
        "enemyPlayers": [], "friendlyNPCs": [], "friendlyPets": [], "enemyPets": [],
        "enemyNPCs": [{"id": 4, "gameID": 45}], "wipeCalledTime": None,
    }],
}


def json_response(body, cache_control=None):
    headers = Message()
    if cache_control is not None:
        headers["Cache-Control"] = cache_control
    return addinfo(io.BytesIO(json.dumps(body).encode()), headers)


def token_response():
    return json_response({"access_token": "test-token", "token_type": "Bearer", "expires_in": 300})


class PublicClientTests(unittest.TestCase):
    def test_pasted_code_and_links_preserve_the_report_code_and_selected_fight(self):
        examples = (
            ("  Sample9  ", None),
            ("https://www.fflogs.com/reports/Sample9/?type=damage-done", None),
            ("https://de.fflogs.com/reports/Sample9?fight=14&type=deaths", 14),
            ("https://fflogs.com/reports/Sample9#type=summary&fight=2", 2),
        )
        for value, fight in examples:
            with self.subTest(value=value):
                self.assertEqual(report_reference(value), ("Sample9", fight))

    def test_invalid_report_links_fail_before_import(self):
        for value in ("../Sample9", "https://fflogs.com.invalid/reports/Sample9",
                      "https://www.fflogs.com/reports/Sample9/extra",
                      "https://fflogs.com/reports/Sample9?fight=1#fight=2",
                      "https://fflogs.com/reports/Sample9?fight=0",
                      "https://fflogs.com/reports/Sample9#fight=last"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                report_reference(value)

    def setUp(self):
        self.client = FFLogsClient("test-id", "test-secret")

    def loaded_page(self, events, **report_changes):
        report = deepcopy(REPORT)
        with patch.object(self.client, "_query", return_value={"reportData": {"report": report}}):
            self.client.report(REPORT["code"])
        response = {**report, **report_changes, "events": events}
        with patch.object(self.client, "_query", return_value={"reportData": {"report": response}}):
            return self.client.event_page(REPORT["code"], 1, 50, 150)

    def test_report_requests_player_and_npc_names_in_separate_actor_lists(self):
        with patch.object(self.client, "_query", return_value={"reportData": {"report": REPORT}}) as query:
            self.client.report(REPORT["code"])
        self.assertRegex(query.call_args.args[0], r'actors\(type: "Player"\)\s*\{[^}]*\bname\b')
        self.assertRegex(query.call_args.args[0], r'npcs:\s*actors\(type: "NPC"\)\s*\{\s*id\s+name\s+petOwner\s*\}')
        for field in ("friendlyNPCs", "friendlyPets", "enemyPets"):
            self.assertRegex(query.call_args.args[0], rf'\b{field}\s*\{{\s*id\s*\}}')

    def test_empty_page_can_have_a_continuation_but_stalled_cursor_is_invalid(self):
        self.assertEqual(self.loaded_page({"data": [], "nextPageTimestamp": 75}), ([], 75))
        self.assertEqual(self.loaded_page({"data": [], "nextPageTimestamp": None}), ([], None))
        with self.assertRaises(FFLogsError):
            self.loaded_page({"data": [], "nextPageTimestamp": 50})

    def test_re_export_between_metadata_and_events_rejects_entire_page(self):
        with self.assertRaises(FFLogsError) as error:
            self.loaded_page({"data": [], "nextPageTimestamp": None}, revision=4)
        self.assertNotIsInstance(error.exception, ReportUnavailable)

    def test_unlisted_report_cannot_be_imported_or_resumed(self):
        unlisted = {**REPORT, "visibility": "unlisted"}
        with patch.object(self.client, "_query", return_value={"reportData": {"report": unlisted}}):
            with self.assertRaises(ReportUnavailable):
                self.client.report(REPORT["code"])
        with self.assertRaises(ReportUnavailable):
            self.loaded_page({"data": [], "nextPageTimestamp": None}, visibility="unlisted")

    def test_graphql_error_with_partial_data_is_an_error_not_a_revocation(self):
        partial = json_response({
            "data": {"reportData": {"report": None}},
            "errors": [{"message": "Temporary upstream failure", "path": ["reportData", "report"]}],
        })
        with patch.object(self.client._opener, "open", side_effect=[token_response(), partial]) as transport:
            with self.assertRaises(FFLogsError) as error:
                self.client.report(REPORT["code"])
        self.assertNotIsInstance(error.exception, ReportUnavailable)
        self.assertEqual(transport.call_count, 2)

    def test_unauthorised_query_refreshes_the_token_only_once(self):
        quota = {"pointsSpentThisHour": 1, "limitPerHour": 100, "pointsResetIn": 300}
        data = {"rateLimitData": quota, "reportData": {"report": REPORT}}
        for rejected_again in (False, True):
            with self.subTest(rejected_again=rejected_again):
                client = FFLogsClient("test-id", "test-secret")
                rejected = HTTPError("https://www.fflogs.com/api/v2/client", 401, "Unauthorized", Message(), None)
                final = (HTTPError(rejected.url, 401, "Unauthorized", Message(), None) if rejected_again
                         else json_response({"data": data}))
                refreshed = json_response({"access_token": "renewed", "token_type": "Bearer", "expires_in": 300})
                responses = [token_response(), rejected, refreshed, final]
                with patch.object(client._opener, "open", side_effect=responses) as transport:
                    if rejected_again:
                        with self.assertRaisesRegex(FFLogsError, "HTTP 401"):
                            client.report(REPORT["code"])
                    else:
                        self.assertEqual(client.report(REPORT["code"]), REPORT)
                self.assertEqual(transport.call_count, 4)
                self.assertEqual(transport.call_args.args[0].get_header("Authorization"), "Bearer renewed")

    def test_page_request_stops_locally_when_metadata_has_exhausted_quota(self):
        quota = {"pointsSpentThisHour": 100, "limitPerHour": 100, "pointsResetIn": 300}
        data = {"rateLimitData": quota, "reportData": {"report": REPORT}}
        report = json_response({"data": data}, "private, no-store")
        with patch.object(self.client._opener, "open", side_effect=[token_response(), report]) as transport:
            self.client.report(REPORT["code"])
            self.assertEqual(self.client.cache_control, "private, no-store")
            with self.assertRaisesRegex(FFLogsError, "quota"):
                self.client.event_page(REPORT["code"], 1, 50, 150)
        self.assertEqual(transport.call_count, 2)

    def test_ranked_collection_keeps_distinct_report_order_within_request_limit(self):
        rows = [{"report": {"code": "Alpha"}}, {"report": None}, {"report": {"code": "Alpha"}},
                {"report": "Beta"}, {"report": {"code": "Gamma"}}]
        data = {"worldData": {"encounter": {"fightRankings": {"rankings": rows}}}}
        with patch.object(self.client, "_query", return_value=data) as query:
            self.assertEqual(self.client.list_ranked_reports(31, 4, 23, 2), ["Alpha", "Beta"])
        self.assertEqual(query.call_args.args[1], {"encounter": 31, "difficulty": 4, "partition": 23})

    def test_malformed_rankings_are_distinct_from_empty_results(self):
        empty = {"worldData": {"encounter": {"fightRankings": {"rankings": []}}}}
        with patch.object(self.client, "_query", return_value=empty):
            self.assertEqual(self.client.list_ranked_reports(31, 4, 23, 2), [])
        for rankings in (None, {"rankings": [{}]}, {"rankings": [{"report": {"code": 42}}]}):
            with self.subTest(rankings=rankings):
                data = {"worldData": {"encounter": {"fightRankings": rankings}}}
                with patch.object(self.client, "_query", return_value=data):
                    with self.assertRaises(FFLogsError):
                        self.client.list_ranked_reports(31, 4, 23, 2)


if __name__ == "__main__":
    unittest.main()
