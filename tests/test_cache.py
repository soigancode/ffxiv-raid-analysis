import unittest
from email.utils import formatdate

from raid_analysis.cache import response_expiry


class PrivateCacheTests(unittest.TestCase):
    def test_age_in_transit_and_at_origin_both_limit_max_age(self):
        headers = {"cache-control": 'private, max-age="60"', "age": "40",
                   "date": formatdate(990, usegmt=True), "expires": "0"}
        # At receipt, Age is 40 + 3 seconds and Date is 10 seconds old.
        self.assertEqual(response_expiry(headers, request_started_at=997, now=1_000), 1_017)
        headers["date"] = formatdate(930, usegmt=True)
        self.assertEqual(response_expiry(headers, request_started_at=997, now=1_000), 990)

    def test_expires_uses_the_origin_clock_and_invalid_dates_expire_immediately(self):
        headers = {"date": formatdate(1_020, usegmt=True), "expires": formatdate(1_080, usegmt=True)}
        self.assertEqual(response_expiry(headers, request_started_at=1_000, now=1_000), 1_060)
        headers["expires"] = "0"
        self.assertEqual(response_expiry(headers, request_started_at=1_000, now=1_000), 1_000)

    def test_private_cache_distinguishes_revalidation_from_prohibited_storage(self):
        for directives, expected in [("private, no-cache, s-maxage=0", None),
                                     ("private, NO-STORE, max-age=120", 1_000)]:
            with self.subTest(directives=directives):
                self.assertEqual(response_expiry({"cache-control": directives},
                                                 request_started_at=1_000, now=1_000), expected)
