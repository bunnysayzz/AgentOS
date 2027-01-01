"""Firestore quota exhaustion: one clear 429 instead of a generic 500.

The live incident (Dec 9 01:33 IST): the Dashboard's ``dashboardStats``
query hit ``google.api_core.exceptions.ResourceExhausted: 429 Quota
exceeded`` from a Firestore ``run_query``, unhandled, and surfaced as a
generic 500 "Internal server error". The project runs on the free Spark
plan, whose daily Firestore quota resets at 13:30 IST, so a quota hit is
not a bug in the query and not data loss: every read fails the same way
until the reset, while ``/health`` stays 200 (it never touches the
store). The fix is to name the failure: REST answers 429 with the reset
time, GraphQL carries the same message with ``extensions.code``
``QUOTA_EXHAUSTED``, and the frontend shows a toast plus a clean quota
card instead of a raw error dump.

Nothing here suggests upgrading the plan: the owner declined the Blaze
upgrade on Dec 7, so the quota stays and the app has to fail clearly.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

# Daily Firestore quota on the free Spark plan resets at 13:30 IST.
QUOTA_RESET_TIME = "13:30 IST"

QUOTA_EXHAUSTED_CODE = "QUOTA_EXHAUSTED"

QUOTA_EXHAUSTED_MESSAGE = (
    "Daily quota exhausted. Your data is safe and will be back at "
    f"{QUOTA_RESET_TIME}."
)

_IST = ZoneInfo("Asia/Kolkata")


def quota_exhausted_message(now: datetime | None = None) -> str:
    """Quota message naming the actual next reset date (#553).

    "back at 13:30 IST" reads as today even after 13:30 has passed,
    when the real reset is tomorrow. Name the day and date.
    """
    now_ist = (now or datetime.now(_IST)).astimezone(_IST)
    reset = datetime.combine(now_ist.date(), time(13, 30), _IST)
    if reset <= now_ist:
        reset += timedelta(days=1)
    day = "today" if reset.date() == now_ist.date() else "tomorrow"
    return (
        "Daily quota exhausted. Your data is safe and will be back "
        f"{day}, {reset:%d %b %Y} at {QUOTA_RESET_TIME}."
    )

try:  # google-cloud-firestore is a hard backend dep, but stay importable without it.
    from google.api_core.exceptions import ResourceExhausted
except ImportError:  # pragma: no cover - firestore is installed in prod and tests
    ResourceExhausted = None  # type: ignore[assignment,misc]


def is_quota_error(exc: BaseException) -> bool:
    """True when an exception is a Firestore quota exhaustion.

    The real class when the client raises it, the class name when the
    raise crosses an import boundary (a second copy of google-api-core,
    a wrapped error), and the HTTP 429 + "quota" shape for fakes and
    duck-typed stand-ins in tests. A plain 429 with no quota wording
    is not one: it can also be the per-IP rate limiter.
    """
    if ResourceExhausted is not None and isinstance(exc, ResourceExhausted):
        return True
    if type(exc).__name__ == "ResourceExhausted":
        return True
    code = getattr(exc, "code", None)
    # google.api_core sets .code to HTTPStatus.TOO_MANY_REQUESTS (429);
    # grpc-mapped errors expose the enum instead, so compare loosely.
    if str(code) in ("429", "HTTPStatus.TOO_MANY_REQUESTS", "StatusCode.RESOURCE_EXHAUSTED"):
        return "quota" in str(exc).lower()
    return False
