"""Risk notifications and engagement alerts (v0.20.11 Phase B).

One local store (notifications.json) for things the seller should
see without opening the queue: risk signals from the book sweep,
and engagement-alert items from free per-account feeds (Google
Alerts / Talkwalker / any RSS or Atom URL, configured per account,
no paid keys). Nothing here sends anything anywhere; a
notification is a row on the dashboard and in the CLI until the
seller acknowledges it.

Alert-fatigue rules, enforced in the store, not left to callers:
- Dedupe: every notification carries a dedupe key (account + kind +
  signal identity). Re-running the sweep or re-checking a feed
  refreshes last_seen and bumps seen_count instead of stacking a
  second copy. An acknowledged notification stays acknowledged
  when the same signal re-fires inside the cooldown window; after
  the cooldown it reopens, because a risk still firing a week
  later is news again.
- Thresholds: sweep rows below the severity threshold (default
  high) never notify. Medium is opt-in.
- Batch: digest() groups unacknowledged notifications by account
  into one summary, so the surface shows "3 accounts need
  attention" instead of a storm of rows.

Engagement feeds are fetched only when asked (CLI `alerts check`,
dashboard button): no background polling, no keys, plain RSS/Atom
over HTTPS with a timeout. A feed that fails is a named gap, never
a crash and never a silent empty.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

SEVERITY_RANK = {"high": 0, "medium": 1, "low": 2, "none": 3}
DEFAULT_COOLDOWN_DAYS = 7
MAX_NOTIFICATIONS = 500


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def _parse_iso(value) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class NotificationStore:
    """File-backed notifications with dedupe and cooldown."""

    def __init__(self, path: str = "notifications.json") -> None:
        self.path = path
        self._items: list[dict] = []
        self._load()

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return
        if isinstance(data, list):
            self._items = [i for i in data if isinstance(i, dict) and i.get("id")]

    def _save(self) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._items, f, indent=2)
        os.replace(tmp, self.path)

    def notify(
        self,
        kind: str,
        account: str,
        title: str,
        detail: str = "",
        severity: str = "medium",
        dedupe_key: str | None = None,
        link: str | None = None,
        now: datetime | None = None,
        cooldown_days: int = DEFAULT_COOLDOWN_DAYS,
    ) -> tuple[dict, bool]:
        """Add or refresh one notification. Returns (item, created).

        created is False when an existing notification absorbed the
        repeat (dedupe). An acknowledged item reopens only after
        the cooldown, so a daily sweep cannot nag daily.
        """
        now = now or _now()
        key = dedupe_key or "%s|%s|%s" % (kind, account, title)
        for item in self._items:
            if item.get("dedupe_key") != key:
                continue
            item["last_seen"] = _iso(now)
            item["seen_count"] = int(item.get("seen_count", 1)) + 1
            item["detail"] = detail or item.get("detail", "")
            if item.get("status") == "acknowledged":
                acked = _parse_iso(item.get("acknowledged_at"))
                if acked is None or now - acked >= timedelta(days=cooldown_days):
                    item["status"] = "open"
                    item["acknowledged_at"] = None
                    item["reopened_at"] = _iso(now)
            self._save()
            return item, False
        item = {
            "id": "ntf-" + uuid.uuid4().hex[:8],
            "kind": kind,
            "account": account,
            "title": title,
            "detail": detail,
            "severity": severity if severity in SEVERITY_RANK else "medium",
            "link": link,
            "dedupe_key": key,
            "status": "open",
            "created_at": _iso(now),
            "last_seen": _iso(now),
            "seen_count": 1,
            "acknowledged_at": None,
        }
        self._items.append(item)
        # Cap the store: acknowledged history goes first, then the
        # oldest open rows. The cap is named in the README limits.
        if len(self._items) > MAX_NOTIFICATIONS:
            acked = [i for i in self._items if i["status"] == "acknowledged"]
            drop = {id(i) for i in acked[: len(self._items) - MAX_NOTIFICATIONS]}
            self._items = [i for i in self._items if id(i) not in drop]
            self._items = self._items[-MAX_NOTIFICATIONS:]
        self._save()
        return item, True

    def list_all(self) -> list[dict]:
        """Newest activity first."""
        return sorted(
            self._items, key=lambda i: i.get("last_seen", ""), reverse=True
        )

    def list_open(self) -> list[dict]:
        return [i for i in self.list_all() if i.get("status") == "open"]

    def acknowledge(self, item_id: str, now: datetime | None = None) -> dict | None:
        for item in self._items:
            if item["id"] == item_id:
                item["status"] = "acknowledged"
                item["acknowledged_at"] = _iso(now or _now())
                self._save()
                return item
        return None

    def acknowledge_all(self, now: datetime | None = None) -> int:
        count = 0
        for item in self._items:
            if item.get("status") == "open":
                item["status"] = "acknowledged"
                item["acknowledged_at"] = _iso(now or _now())
                count += 1
        if count:
            self._save()
        return count

    def digest(self) -> dict:
        """Open notifications batched by account: the anti-storm view."""
        by_account: dict[str, list[dict]] = {}
        for item in self.list_open():
            by_account.setdefault(item.get("account") or "(no account)", []).append(item)
        accounts = []
        for account, items in by_account.items():
            worst = min(items, key=lambda i: SEVERITY_RANK.get(i["severity"], 1))
            accounts.append({
                "account": account,
                "count": len(items),
                "worst_severity": worst["severity"],
                "titles": [i["title"] for i in items[:3]],
            })
        accounts.sort(key=lambda a: (SEVERITY_RANK.get(a["worst_severity"], 1), -a["count"]))
        return {
            "open_count": sum(a["count"] for a in accounts),
            "account_count": len(accounts),
            "accounts": accounts,
        }


def notify_from_sweep(
    store: NotificationStore,
    sweep_result: dict,
    min_severity: str = "high",
    now: datetime | None = None,
) -> dict:
    """Turn sweep rows at/above the threshold into notifications.

    One notification per account (the top signal), not one per
    signal: the sweep row is already the ranked summary, and the
    drill-down is running risk-watcher on the account.
    """
    threshold = SEVERITY_RANK.get(min_severity, 0)
    created = refreshed = skipped = 0
    for row in (sweep_result or {}).get("results", []) or []:
        severity = str(row.get("severity", "none"))
        if SEVERITY_RANK.get(severity, 3) > threshold:
            skipped += 1
            continue
        account = str(row.get("account") or "")
        top = str(row.get("top_signal") or "")
        _item, was_created = store.notify(
            kind="risk",
            account=account,
            title="%s risk: %s" % (severity, account),
            detail=top,
            severity=severity,
            dedupe_key="risk|%s|%s" % (account.lower(), top.lower()),
            now=now,
        )
        if was_created:
            created += 1
        else:
            refreshed += 1
    return {"created": created, "refreshed": refreshed, "skipped": skipped}


class AlertFeedStore:
    """Per-account free engagement-alert feed config (alerts.json).

    One entry per feed: account, url, kind (google-alerts,
    talkwalker, rss). The URL is the whole credential: Google
    Alerts and Talkwalker both hand out a public RSS URL per alert,
    so no API key exists to store or leak.
    """

    KINDS = ("google-alerts", "talkwalker", "rss")

    def __init__(self, path: str = "alerts.json") -> None:
        self.path = path
        self._feeds: list[dict] = []
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                self._feeds = [i for i in data if isinstance(i, dict) and i.get("url")]
        except (OSError, json.JSONDecodeError):
            pass

    def _save(self) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(directory, exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self._feeds, f, indent=2)
        os.replace(tmp, self.path)

    def list(self) -> list[dict]:
        return list(self._feeds)

    def add(self, account: str, url: str, kind: str = "rss") -> dict:
        account = str(account or "").strip()
        url = str(url or "").strip()
        if not account or not url:
            raise ValueError("alert feed needs an account and a feed URL")
        if not url.startswith(("https://", "http://")):
            raise ValueError("feed URL must start with http:// or https://")
        if kind not in self.KINDS:
            kind = "rss"
        for feed in self._feeds:
            if feed["account"].lower() == account.lower() and feed["url"] == url:
                return feed
        feed = {
            "id": "feed-" + uuid.uuid4().hex[:8],
            "account": account,
            "url": url,
            "kind": kind,
            "created_at": _iso(_now()),
            "last_checked": None,
            "last_error": None,
        }
        self._feeds.append(feed)
        self._save()
        return feed

    def remove(self, feed_id: str) -> bool:
        kept = [f for f in self._feeds if f["id"] != feed_id]
        if len(kept) == len(self._feeds):
            return False
        self._feeds = kept
        self._save()
        return True

    def mark_checked(self, feed_id: str, error: str | None = None) -> None:
        for feed in self._feeds:
            if feed["id"] == feed_id:
                feed["last_checked"] = _iso(_now())
                feed["last_error"] = error
        self._save()


def parse_feed(xml_text: str) -> list[dict]:
    """RSS 2.0 or Atom items as {title, link, guid, published}.

    Namespace-agnostic: tags are matched by local name, so Google
    Alerts (Atom) and Talkwalker (RSS) both parse. Malformed XML
    raises ValueError for the caller to name as a gap.
    """
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError("feed is not valid XML: %s" % exc) from exc
    items = []
    for element in root.iter():
        local = element.tag.rsplit("}", 1)[-1]
        if local not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        for child in element:
            name = child.tag.rsplit("}", 1)[-1]
            if name == "link":
                href = child.get("href")
                fields["link"] = href or (child.text or "").strip()
            elif name in ("title", "guid", "id", "pubDate", "published", "updated"):
                fields[name] = (child.text or "").strip()
        title = fields.get("title", "")
        link = fields.get("link", "")
        if not title and not link:
            continue
        items.append({
            "title": title or link,
            "link": link,
            "guid": fields.get("guid") or fields.get("id") or link,
            "published": fields.get("pubDate") or fields.get("published")
            or fields.get("updated") or "",
        })
    return items


def check_alert_feeds(
    feeds: AlertFeedStore,
    notifications: NotificationStore,
    fetch=None,
    now: datetime | None = None,
) -> dict:
    """Fetch every configured feed once; new items notify, deduped.

    `fetch(url) -> xml_text` is injectable for tests; the default
    is an httpx GET with a timeout. Returns {feeds_checked,
    created, refreshed, gaps}. A failing feed is a gap and its
    last_error is recorded; other feeds still check.
    """
    if fetch is None:
        def fetch(url: str) -> str:
            import httpx

            response = httpx.get(
                url, timeout=15.0, follow_redirects=True,
                headers={"User-Agent": "Belay alerts (local)"},
            )
            response.raise_for_status()
            return response.text

    created = refreshed = 0
    gaps: list[str] = []
    feed_list = feeds.list()
    for feed in feed_list:
        try:
            items = parse_feed(fetch(feed["url"]))
        except Exception as exc:  # noqa: BLE001 - named as a gap
            gaps.append(
                "Feed for %s failed: %s" % (feed["account"], exc)
            )
            feeds.mark_checked(feed["id"], error=str(exc))
            continue
        feeds.mark_checked(feed["id"], error=None)
        for entry in items:
            identity = entry["guid"] or entry["link"] or entry["title"]
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
            _item, was_created = notifications.notify(
                kind="engagement",
                account=feed["account"],
                title=entry["title"],
                detail="Via %s feed%s" % (
                    feed["kind"],
                    (" (%s)" % entry["published"]) if entry["published"] else "",
                ),
                severity="low",
                dedupe_key="engagement|%s|%s" % (feed["account"].lower(), digest),
                link=entry["link"] or None,
                now=now,
            )
            if was_created:
                created += 1
            else:
                refreshed += 1
    return {
        "feeds_checked": len(feed_list),
        "created": created,
        "refreshed": refreshed,
        "gaps": gaps,
    }
