"""Generic risk model and book helpers (v0.20.5, portfolio views).

Pure functions, no network. The risk model judges an account from
standard signals only (activity recency, close-date movement, stage
movement, open high-priority cases, next call booked) and never
invents a risk: unknown inputs produce status "none", not a guess.
An org that maps a health or risk field in config shows that field's
value alongside this signal-based status, not instead of it.

Calendar decline signals (v0.20.5): the gcal connector's
`_event_from_api` preserves `status`, `recurring_event_id`, and
per-attendee `response_status` / `self` in `attendee_responses`,
so `filter_booked_calls` below can drop declined instances of
recurring series from live connector output, not only from raw
Calendar API payloads.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

# Stages where an opportunity is still early: a close date inside
# the next 14 days while the stage is one of these means the deal
# is stalled, not merely young.
EARLY_STAGES = {"Qualification", "Educate"}

# No recorded activity this long ago counts as "no activity".
_INACTIVITY_DAYS = 30
# A close date this near while the stage is still early is a stall.
_CLOSE_WINDOW_DAYS = 14
# No stage movement this long is a stall.
_STAGE_STALL_DAYS = 45


def _parse_date(value) -> date | None:
    """Parse a date, datetime, or ISO date/datetime string.

    Unparseable or missing values are None, never an exception:
    an unknown date is a missing signal, not a crash.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            pass
        try:
            return datetime.fromisoformat(text).date()
        except ValueError:
            return None
    return None


def _as_int(value) -> int | None:
    """An int signal, or None when it is missing or not a number."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_bool(value) -> bool | None:
    """A bool signal, or None when it is missing or not a bool."""
    if isinstance(value, bool):
        return value
    return None


def assess_risk(signals: dict) -> dict:
    """Risk status for one account, from standard signals only.

    signals keys (every one may be None when unknown):
        last_activity_days (int|None): days since the last activity
            (Gong call, calendar event, or Salesforce Task/Event).
        close_date_slipped (bool): the close date moved out, or is
            past due with the stage not closed.
        stage_stalled (bool): no stage movement in the window.
        open_high_priority_cases (int): open cases at high priority.
        next_call_booked (bool): a next call is on the calendar.

    Returns {"status": "bad"|"warn"|"good"|"none", "reasons": [...]}.
    Every status carries at least one plain-language reason citing
    the signal that produced it. "No activity in 30 days" means the
    last activity was more than 30 days ago, or no activity is on
    record at all; only a fully unknown signal set produces "none"
    with reason "no signal data".
    """
    signals = signals or {}
    last_activity_days = _as_int(signals.get("last_activity_days"))
    close_date_slipped = _as_bool(signals.get("close_date_slipped"))
    stage_stalled = _as_bool(signals.get("stage_stalled"))
    open_cases = _as_int(signals.get("open_high_priority_cases"))
    next_call_booked = _as_bool(signals.get("next_call_booked"))

    if (
        last_activity_days is None
        and close_date_slipped is None
        and stage_stalled is None
        and open_cases is None
        and next_call_booked is None
    ):
        return {"status": "none", "reasons": ["no signal data"]}

    # "No activity in 30 days": last activity more than 30 days ago,
    # or no activity on record. (Same rule as assess_opportunity_stall:
    # an unknown last-activity date is no activity, not a guess that
    # one happened.)
    inactive = (
        last_activity_days is None or last_activity_days > _INACTIVITY_DAYS
    )
    has_cases = open_cases is not None and open_cases >= 1

    reasons: list[str] = []
    bad = False
    if close_date_slipped is True:
        bad = True
        reasons.append(
            "Close date slipped (or is past due) with the opportunity "
            "still open."
        )
    if has_cases and inactive:
        bad = True
        if last_activity_days is None:
            reasons.append(
                "%d open high-priority case(s) with no activity on "
                "record in the last 30 days." % open_cases
            )
        else:
            reasons.append(
                "%d open high-priority case(s) with no activity in "
                "30 days (last activity %d days ago)."
                % (open_cases, last_activity_days)
            )
    if bad:
        return {"status": "bad", "reasons": reasons}

    if inactive:
        if last_activity_days is None:
            reasons.append("No activity recorded in the last 30 days.")
        else:
            reasons.append(
                "No activity in 30 days (last activity %d days ago)."
                % last_activity_days
            )
    if stage_stalled is True:
        reasons.append("Stage stalled (no stage movement in the window).")
    if has_cases:
        reasons.append(
            "%d open high-priority case(s)." % open_cases
        )
    if next_call_booked is False:
        reasons.append("No next call booked.")
    if reasons:
        return {"status": "warn", "reasons": reasons}

    # No warning fired, so the last activity must be known and
    # recent (an unknown last activity would have fired the
    # inactivity warning above).
    return {
        "status": "good",
        "reasons": [
            "Last activity %d days ago; no warning signals."
            % last_activity_days
        ],
    }


def assess_opportunity_stall(
    opp: dict,
    today,
    last_activity=None,
    days_in_stage=None,
) -> dict:
    """Whether one opportunity is stalled, and why.

    opp keys are the lowercase record shape from
    salesforce_list_my_opportunities: close_date (ISO date str),
    stage, type. `today` is a datetime.date (an ISO string is also
    accepted). `last_activity` is the date of the last activity
    (date, datetime, or ISO string; an int is read as days ago).
    `days_in_stage` is how long the opp has sat in its stage.

    Stalled when ANY of:
    - the close date is past and the opp is still open;
    - the close date is within 14 days (today <= close_date <=
      today+14) while the stage is in EARLY_STAGES;
    - no activity in 30 days (last_activity None, or more than 30
      days before today);
    - days_in_stage is not None and > 45.
    Each reason names the rule and the value. An unparseable date
    is treated as unknown (that rule simply does not fire), never
    a crash.
    """
    opp = opp or {}
    today_date = _parse_date(today)
    if today_date is None:
        today_date = date.today()
    close_date = _parse_date(opp.get("close_date"))
    stage = opp.get("stage")

    reasons: list[str] = []

    if close_date is not None and close_date < today_date:
        reasons.append(
            "Close date %s is past and the opportunity is still open."
            % close_date.isoformat()
        )
    elif (
        close_date is not None
        and stage in EARLY_STAGES
        and today_date <= close_date <= today_date + timedelta(days=_CLOSE_WINDOW_DAYS)
    ):
        reasons.append(
            "Close date %s is within %d days and the stage is still %s."
            % (close_date.isoformat(), _CLOSE_WINDOW_DAYS, stage)
        )

    if last_activity is None:
        reasons.append(
            "No activity on record in the last %d days." % _INACTIVITY_DAYS
        )
    else:
        if isinstance(last_activity, (int, float)) and not isinstance(
            last_activity, bool
        ):
            days_ago = int(last_activity)
            if days_ago > _INACTIVITY_DAYS:
                reasons.append(
                    "No activity in %d days (last activity %d days ago)."
                    % (_INACTIVITY_DAYS, days_ago)
                )
        else:
            last_date = _parse_date(last_activity)
            if last_date is not None:
                if (today_date - last_date).days > _INACTIVITY_DAYS:
                    reasons.append(
                        "No activity in %d days (last activity %s)."
                        % (_INACTIVITY_DAYS, last_date.isoformat())
                    )
            # An unparseable last-activity value is unknown: the rule
            # does not fire, and nothing is invented about it.

    days_in_stage_int = _as_int(days_in_stage)
    if days_in_stage_int is not None and days_in_stage_int > _STAGE_STALL_DAYS:
        reasons.append(
            "Stage %s unchanged for %d days (over %d)."
            % (stage, days_in_stage_int, _STAGE_STALL_DAYS)
        )

    return {"stalled": bool(reasons), "reasons": reasons}


def filter_booked_calls(events: list[dict]) -> list[dict]:
    """Drop declined instances of recurring series (and declined
    single events) from calendar events.

    Two shapes are honored: the raw Google Calendar API shape
    (top-level `status` / `responseStatus`, `recurringEventId`,
    attendee dicts with `self` / `responseStatus`) and the gcal
    connector's reduced shape (top-level `status`, `recurring_event_id`,
    `attendee_responses` entries with `self` / `response_status`):
    - an event whose top-level `status` is "cancelled" is dropped
      (a cancelled instance, recurring or single);
    - an event whose top-level `status` or `responseStatus` is
      "declined" is dropped;
    - an event whose own attendee entry (`self: true`) has
      `responseStatus` / `response_status` "declined" is dropped:
      that is the declined instance of a recurring series
      (`recurringEventId` present). A decline by any other attendee
      does not drop the event.
    A `recurringEventId` on its own drops nothing: a confirmed
    recurring instance still counts. Events with no decline signal
    at all pass through unchanged.
    """
    kept: list[dict] = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        status = str(event.get("status", "") or "").lower()
        if status in ("cancelled", "declined"):
            continue
        response = str(event.get("responseStatus", "") or "").lower()
        if response == "declined":
            continue
        attendees = event.get("attendees") or []
        responses = event.get("attendee_responses") or []
        self_declined = False
        for attendee in attendees:
            if not isinstance(attendee, dict):
                continue
            if attendee.get("self") is True and str(
                attendee.get("responseStatus", "") or ""
            ).lower() == "declined":
                self_declined = True
                break
        if not self_declined:
            for attendee in responses:
                if not isinstance(attendee, dict):
                    continue
                if attendee.get("self") is True and str(
                    attendee.get("response_status", "") or ""
                ).lower() == "declined":
                    self_declined = True
                    break
        if self_declined:
            continue
        kept.append(event)
    return kept
