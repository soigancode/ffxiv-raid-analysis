"""Public FF Logs v2 transport. Only report content selected by the operator is requested."""

import base64
import json
import math
import re
import time
from collections.abc import Mapping
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

Record = dict[str, Any]
_HOST = "www.fflogs.com"
_REPORT_CODE = re.compile(r"[A-Za-z0-9]+")
_QUOTA = "rateLimitData { limitPerHour pointsSpentThisHour pointsResetIn }"
_FIELDS = """
  code visibility revision segments startTime endTime zone { id }
  masterData {
    gameVersion logVersion abilities { gameID name }
    actors(type: "Player") { id subType name }
    npcs: actors(type: "NPC") { id name petOwner }
  }
  fights {
    id name encounterID difficulty startTime endTime kill inProgress hasEcho size
    standardComposition friendlyPlayers enemyPlayers enemyNPCs { id petOwner }
    friendlyNPCs { id } friendlyPets { id } enemyPets { id } wipeCalledTime
  }
"""
_REPORT = "query($code: String!) {" + _QUOTA + """
  reportData { report(code: $code, allowUnlisted: false) { """ + _FIELDS + """ } }
}"""
_EVENTS = "query($code: String!, $fight: Int!, $start: Float!, $end: Float!) {" + _QUOTA + """
  reportData { report(code: $code, allowUnlisted: false) {
    code visibility revision segments endTime
    events(fightIDs: [$fight], startTime: $start, endTime: $end, limit: 10000,
           dataType: All, useAbilityIDs: true, includeResources: true) {
      data nextPageTimestamp
    }
  } }
}"""
_LIST = "query($zone: Int!, $limit: Int!) {" + _QUOTA + """
  reportData { reports(zoneID: $zone, limit: $limit, page: 1) { data { code visibility } } }
}"""
_RANKINGS = "query($encounter: Int!, $difficulty: Int!, $partition: Int!) {" + _QUOTA + """
  worldData { encounter(id: $encounter) {
    fightRankings(difficulty: $difficulty, partition: $partition, page: 1)
  } }
}"""


class FFLogsError(RuntimeError):
    """A public API request could not be completed safely."""


class ReportUnavailable(FFLogsError):
    """The requested report is missing or its visibility excludes public analysis."""


def report_reference(value: str) -> tuple[str, int | None]:
    """Extract the public report code and optional numeric fight from a pasted link."""
    value = value.strip()
    if _REPORT_CODE.fullmatch(value):
        return value, None
    url = urlsplit(value)
    path = url.path.rstrip("/").split("/")
    if (url.scheme not in {"https", "http"}
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)*fflogs\.com", url.netloc.lower())
            or len(path) != 3 or path[:2] != ["", "reports"] or not _REPORT_CODE.fullmatch(path[2])):
        raise ValueError("Supply a public report code or an FF Logs report URL.")
    fights = set(parse_qs(url.query, keep_blank_values=True).get("fight", []))
    fights.update(parse_qs(url.fragment, keep_blank_values=True).get("fight", []))
    if not fights:
        return path[2], None
    if len(fights) != 1:
        raise ValueError("The FF Logs link selects more than one fight. Supply one pull number.")
    fight = fights.pop()
    if not re.fullmatch(r"[0-9]+", fight) or int(fight) < 1:
        raise ValueError("The FF Logs link needs a positive numeric fight. You can also use a report code with --pull.")
    return path[2], int(fight)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _whole(value: Any, label: str) -> int:
    if type(value) not in (float, int) or not math.isfinite(value) or int(value) != value:
        raise FFLogsError(f"Expected a whole number for {label}.")
    return int(value)


def _generation(report: Record) -> tuple[int, ...]:
    return tuple(_whole(report.get(key), key) for key in ("revision", "segments", "endTime"))


def _public(data: Record, code: str) -> Record:
    container = data.get("reportData")
    if not isinstance(container, dict) or "report" not in container:
        raise FFLogsError("Missing reportData.report in GraphQL response.")
    report = container["report"]
    if report is None:
        raise ReportUnavailable(f"Public report {code} is unavailable.")
    if not isinstance(report, dict) or report.get("code") != code:
        raise FFLogsError("Received an unexpected report identity.")
    if report.get("visibility") in ("private", "unlisted"):
        raise ReportUnavailable(f"Report {code} is outside the public report scope.")
    if report.get("visibility") != "public":
        raise FFLogsError("Missing or unrecognised report visibility.")
    return report


class FFLogsClient:
    def __init__(self, client_id: str, client_secret: str):
        self._basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode("ascii")
        self._opener = build_opener(_NoRedirect())
        self._token = ""
        self._token_deadline = 0.0
        self._generations: dict[str, tuple[int, ...]] = {}
        self.response_headers: dict[str, str] = {}
        self.request_started_at = 0.0
        self.rate_limit: Record = {}
        self._quota_reset = 0.0

    @property
    def cache_control(self) -> str:
        return self.response_headers.get("cache-control", "")

    def _post(self, path: str, data: bytes, headers: Mapping[str, str]) -> Record:
        request = Request("https://" + _HOST + path, data=data,
                          headers={"User-Agent": "ffxiv-raid-analysis/0.1", **headers})
        self.request_started_at = time.time()
        try:
            with self._opener.open(request, timeout=45) as response:
                self.response_headers = {k.lower(): v for k, v in response.headers.items()
                                         if k.lower() in {"cache-control", "age", "expires", "date"}}
                cache_headers = response.headers.get_all("Cache-Control") if hasattr(response.headers, "get_all") else None
                if cache_headers:
                    self.response_headers["cache-control"] = ", ".join(cache_headers)
                body = json.load(response)
        except HTTPError:
            raise
        except (HTTPException, OSError) as exc:
            raise FFLogsError(f"FF Logs connection failed ({type(exc).__name__}). Retry the command.") from None
        except (UnicodeError, ValueError):
            raise FFLogsError("FF Logs returned invalid JSON.") from None
        if not isinstance(body, dict):
            raise FFLogsError("FF Logs returned an unexpected response envelope.")
        return body

    def _authorise(self) -> None:
        try:
            result = self._post("/oauth/token", b"grant_type=client_credentials", {
                "Authorization": "Basic " + self._basic,
                "Content-Type": "application/x-www-form-urlencoded",
            })
        except HTTPError as exc:
            exc.close()
            raise FFLogsError(f"FF Logs authentication failed (HTTP {exc.code}). Check client credentials.") from None
        token = result.get("access_token")
        kind = result.get("token_type")
        if not isinstance(token, str) or not token or not isinstance(kind, str) or kind.lower() != "bearer":
            raise FFLogsError("FF Logs did not return a bearer access token.")
        self._token = token
        self._token_deadline = time.monotonic() + max(0, _whole(result.get("expires_in"), "token expiry") - 30)

    def _query(self, query: str, variables: Record) -> Record:
        if (self.rate_limit and self.rate_limit["pointsSpentThisHour"] >= self.rate_limit["limitPerHour"]
                and time.monotonic() < self._quota_reset):
            raise FFLogsError(f"FF Logs quota exhausted. Retry in {math.ceil(self._quota_reset-time.monotonic())}s.")
        payload = json.dumps({"query": query, "variables": variables}).encode()
        can_refresh_token = True
        while True:
            if not self._token or time.monotonic() >= self._token_deadline:
                self._authorise()
            try:
                body = self._post("/api/v2/client", payload, {
                    "Authorization": "Bearer " + self._token, "Content-Type": "application/json",
                })
                break
            except HTTPError as exc:
                exc.close()
                if exc.code == 401 and can_refresh_token:
                    self._token = ""
                    can_refresh_token = False
                    continue
                if exc.code == 429:
                    delay = exc.headers.get("Retry-After") if exc.headers else None
                    hint = f" after {delay}s" if delay and delay.isdecimal() else " after the quota resets"
                    raise FFLogsError(f"FF Logs rate limit reached. Retry{hint}.") from None
                raise FFLogsError(f"FF Logs request failed (HTTP {exc.code}).") from None
        if body.get("errors"):
            # Never emit response bodies, credentials or arbitrary event fields.
            messages = [e["message"] for e in body["errors"] if isinstance(e, dict)
                        and isinstance(e.get("message"), str)]
            safe = next((m for m in messages if re.fullmatch(
                r'Cannot query field "[\w]+" on type "[\w]+".', m)), None)
            raise FFLogsError(safe or "FF Logs rejected the GraphQL query. Check report access, quota and schema.")
        data = body.get("data")
        if not isinstance(data, dict):
            raise FFLogsError("Missing GraphQL data envelope.")
        quota = data.get("rateLimitData")
        keys = ("pointsSpentThisHour", "limitPerHour", "pointsResetIn")
        if not isinstance(quota, dict) or any(type(quota.get(k)) not in (int, float)
                                              or not math.isfinite(quota[k]) for k in keys):
            raise FFLogsError("Invalid rateLimitData in GraphQL response.")
        self.rate_limit = quota
        self._quota_reset = time.monotonic() + quota["pointsResetIn"]
        return data

    def report(self, code: str) -> Record:
        if not _REPORT_CODE.fullmatch(code):
            raise ValueError("Supply the public alphanumeric report code.")
        report = _public(self._query(_REPORT, {"code": code}), code)
        master = report.get("masterData")
        fields = {"id", "name", "encounterID", "difficulty", "startTime", "endTime", "kill",
                  "inProgress", "hasEcho", "size", "friendlyPlayers", "enemyPlayers", "enemyNPCs",
                  "friendlyNPCs", "friendlyPets", "enemyPets", "wipeCalledTime"}
        if not isinstance(report.get("fights"), list) or not isinstance(master, dict):
            raise FFLogsError("Fight or master data is unavailable for this report.")
        if "gameVersion" not in master or not isinstance(master.get("abilities"), list):
            raise FFLogsError("Missing report master data fields.")
        if any(not isinstance(f, dict) or not fields.issubset(f) for f in report["fights"]):
            raise FFLogsError("A fight is missing requested metadata.")
        _whole(report.get("startTime"), "report start time")
        self._generations[code] = _generation(report)
        return report

    def event_page(self, code: str, fight_id: int, start: int | float,
                   end: int | float) -> tuple[list[Record], int | None]:
        if code not in self._generations:
            raise FFLogsError("Fetch public report metadata before its events.")
        report = _public(self._query(_EVENTS, {"code": code, "fight": fight_id,
                                               "start": start, "end": end}), code)
        if _generation(report) != self._generations[code]:
            raise FFLogsError("Report changed during download. Retry to use the current revision.")
        page = report.get("events")
        if not isinstance(page, dict) or "nextPageTimestamp" not in page or not isinstance(page.get("data"), list):
            raise FFLogsError("Missing events or pagination cursor. The download is incomplete.")
        if any(not isinstance(event, dict) or "type" not in event or "timestamp" not in event
               for event in page["data"]):
            raise FFLogsError("Received a malformed event in the events page.")
        cursor = page["nextPageTimestamp"]
        if cursor is not None:
            cursor = _whole(cursor, "event continuation")
            if not start < cursor <= end:
                raise FFLogsError("Invalid event continuation. The download is incomplete.")
        return page["data"], cursor

    def list_public_reports(self, zone_id: int, limit: int) -> list[str]:
        if not 1 <= limit <= 100:
            raise ValueError("Select a report listing limit between 1 and 100.")
        data = self._query(_LIST, {"zone": zone_id, "limit": limit})
        try:
            reports = data["reportData"]["reports"]["data"]
            if not isinstance(reports, list):
                raise TypeError
            return [r["code"] for r in reports if r["visibility"] == "public"]
        except (KeyError, TypeError):
            raise FFLogsError("Missing report listing or visibility fields.") from None

    def list_ranked_reports(self, encounter_id: int, difficulty: int, partition: int, limit: int) -> list[str]:
        """Select distinct report links in rank order from one requested partition."""
        if not 1 <= limit <= 100:
            raise ValueError("Select a ranked report limit between 1 and 100.")
        data = self._query(_RANKINGS, {"encounter": encounter_id, "difficulty": difficulty,
                                     "partition": partition})
        try:
            rows = data["worldData"]["encounter"]["fightRankings"]["rankings"]
        except (KeyError, TypeError):
            raise FFLogsError("Missing encounter fight rankings. Check the encounter and partition.") from None
        if not isinstance(rows, list):
            raise FFLogsError("Expected a list of fight rankings.")
        codes = []
        for row in rows:
            if not isinstance(row, dict) or "report" not in row:
                raise FFLogsError("A fight ranking is missing its report field.")
            report = row["report"]
            if report is None:
                continue
            code = report.get("code") if isinstance(report, dict) else report
            if not isinstance(code, str) or not _REPORT_CODE.fullmatch(code):
                raise FFLogsError("Invalid report code in a fight ranking.")
            if code not in codes:
                codes.append(code)
                if len(codes) == limit:
                    break
        return codes
