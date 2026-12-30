"""PDF QBR export (v0.20.11 Phase B).

One-click branded PDF from an approved qbr-builder draft. The
approval gate is the state machine, enforced here, not in the UI:
export is allowed only from status "approved". Pending, edited
(edited still needs a final approve), and rejected drafts refuse
with a named reason, and a refusal writes nothing and audits
nothing. A successful export appends an audit entry
(decision "qbr_exported", identifiers only, same log as approval
decisions): who exported which approved draft, when. Audit failure
fails the export: an unaudited export is exactly what the gate
exists to prevent, so the PDF is not handed back without its
audit line.

Contents, harness-assembled:
- Belay-branded header (dark band, steel-blue rule), account,
  export date, draft id and approval provenance.
- KPI block auto-pulled at export time from the registry (account
  record, opportunities, open cases). A KPI whose source cannot be
  gathered reads "unknown", never a guessed number.
- The cited insight summary: the approved draft text itself, with
  its [Sn] citations intact, followed by the citation map (source
  name and deep link per [Sn]) so a reader can check every claim.
- Unknowns the draft carried, stated plainly.

The PDF writer is stdlib-only (no new dependency): Helvetica,
wrapped text, paginated, uncompressed content streams so tests can
read the text back. Honest limits: plain typography, no charts,
no images; non-Latin-1 characters are transliterated to "?" by the
encoding, named in the README.
"""

from __future__ import annotations

import re
import textwrap
from datetime import date

EXPORTABLE_STATUS = "approved"
QBR_AGENT = "qbr-builder"


class QBRExportRefused(Exception):
    """The draft is not in an exportable state. Carries the reason."""


def _account_of(item) -> str:
    job = getattr(item, "job", {}) or {}
    account = str(job.get("account", "") or "").strip()
    if account:
        return account
    text = str(job.get("text", "") or "")
    idx = text.lower().rfind(" for ")
    return text[idx + 5:].strip().rstrip(".,!?") if idx != -1 else ""


def pull_kpis(registry, account: str) -> tuple[list[tuple[str, str]], list[str]]:
    """KPI rows auto-pulled from the registry, plus named gaps.

    Every value comes from a gathered record; a failed or missing
    source makes that KPI "unknown" and adds a gap line.
    """
    gaps: list[str] = []

    def call(name, **kwargs):
        if registry is None:
            return {"error": "no registry"}
        try:
            tool = registry.get(name)
        except KeyError:
            return {"error": "unknown tool %s" % name}
        try:
            raw = tool.handler(**kwargs) if tool.handler else registry.call(name, **kwargs)
        except Exception as exc:  # noqa: BLE001 - named as a gap
            return {"error": str(exc)}
        return raw if isinstance(raw, dict) else {"value": raw}

    def money(value):
        try:
            return "$%s" % format(float(value), ",.0f")
        except (TypeError, ValueError):
            return None

    rows: list[tuple[str, str]] = []
    record = call("salesforce_get_account", account=account)
    if "error" in record:
        gaps.append("Account record unavailable: %s" % record["error"])
        rows.append(("Account", account or "unknown"))
        rows.append(("ARR", "unknown"))
        rows.append(("Health", "unknown"))
        rows.append(("Renewal date", "unknown"))
    else:
        rows.append(("Account", str(record.get("name") or account or "unknown")))
        rows.append(("ARR", money(record.get("arr")) or "unknown"))
        rows.append(("Health", str(record.get("health") or "unknown")))
        rows.append(("Renewal date", str(record.get("renewal_date") or "unknown")))
    opps = call("salesforce_list_opportunities", account=account)
    if "error" in opps:
        gaps.append("Opportunities unavailable: %s" % opps["error"])
        rows.append(("Open opportunities", "unknown"))
        rows.append(("Pipeline value", "unknown"))
    else:
        items = [o for o in (opps.get("opportunities") or []) if isinstance(o, dict)]
        open_items = [
            o for o in items
            if str(o.get("stage", "")).lower() not in ("closed won", "closed lost")
        ]
        amounts = []
        for opp in open_items:
            try:
                amounts.append(float(opp.get("amount")))
            except (TypeError, ValueError):
                pass
        rows.append(("Open opportunities", str(len(open_items))))
        rows.append((
            "Pipeline value",
            money(sum(amounts)) if amounts else "unknown",
        ))
    cases = call("salesforce_list_cases", account=account)
    if "error" in cases:
        gaps.append("Open cases unavailable: %s" % cases["error"])
        rows.append(("Open cases", "unknown"))
    else:
        items = [c for c in (cases.get("cases") or []) if isinstance(c, dict)]
        open_cases = [
            c for c in items if str(c.get("status", "")).lower() != "closed"
        ]
        high = [
            c for c in open_cases
            if str(c.get("priority", "")).lower() == "high"
        ]
        rows.append((
            "Open cases",
            "%d (%d high priority)" % (len(open_cases), len(high)),
        ))
    return rows, gaps


def _escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    )


def _latin1(text: str) -> str:
    return str(text).encode("latin-1", "replace").decode("latin-1")


class _Pdf:
    """Minimal paginated PDF: branded header, wrapped text lines."""

    PAGE_W, PAGE_H = 612, 792  # US Letter
    MARGIN = 54
    TOP = 700
    BOTTOM = 54

    def __init__(self, title: str) -> None:
        self.title = title
        self.pages: list[list[str]] = []
        self._ops: list[str] = []
        self._y = self.TOP
        self._new_page(first=True)

    def _new_page(self, first: bool = False) -> None:
        if not first:
            self.pages.append(self._ops)
        self._ops = []
        # Branded header band on every page.
        self._ops.append("0.043 0.047 0.055 rg")
        self._ops.append("0 %d %d 64 re f" % (self.PAGE_H - 64, self.PAGE_W))
        self._ops.append("0.357 0.616 1 rg")
        self._ops.append("0 %d %d 3 re f" % (self.PAGE_H - 67, self.PAGE_W))
        self._text(self.MARGIN, self.PAGE_H - 40, 16, "Belay", bold=True, rgb=(1, 1, 1))
        self._text(
            self.MARGIN + 62, self.PAGE_H - 40, 11,
            "Quarterly Business Review", rgb=(0.62, 0.66, 0.72),
        )
        self._y = self.TOP

    def _text(self, x, y, size, text, bold=False, rgb=(0.1, 0.1, 0.12)):
        font = "F2" if bold else "F1"
        self._ops.append(
            "BT /%s %d Tf %.3f %.3f %.3f rg %d %d Td (%s) Tj ET"
            % (font, size, rgb[0], rgb[1], rgb[2], x, y,
               _escape(_latin1(text)))
        )

    def line(self, text: str = "", size: int = 11, bold: bool = False,
             gap: int = 4, rgb=(0.1, 0.1, 0.12)) -> None:
        width = 92 if size <= 11 else 64
        wrapped = textwrap.wrap(str(text), width=width) or [""]
        for part in wrapped:
            if self._y < self.BOTTOM:
                self._new_page()
            self._text(self.MARGIN, self._y, size, part, bold=bold, rgb=rgb)
            self._y -= size + gap

    def rule(self) -> None:
        if self._y < self.BOTTOM:
            self._new_page()
        self._ops.append("0.85 0.86 0.88 RG 1 w")
        self._ops.append(
            "%d %d m %d %d l S"
            % (self.MARGIN, self._y + 6, self.PAGE_W - self.MARGIN, self._y + 6)
        )
        self._y -= 10

    def render(self) -> bytes:
        self.pages.append(self._ops)
        objects: list[bytes] = []

        def add(body: bytes) -> int:
            objects.append(body)
            return len(objects)

        font_regular = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        font_bold = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        page_ids = []
        content_ids = []
        for ops in self.pages:
            stream = "\n".join(ops).encode("latin-1", "replace")
            content_ids.append(add(
                b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
            ))
        pages_id = len(objects) + len(self.pages) + 1
        for content_id in content_ids:
            page_ids.append(add(
                ("<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %d %d] "
                 "/Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> "
                 "/Contents %d 0 R >>"
                 % (pages_id, self.PAGE_W, self.PAGE_H,
                    font_regular, font_bold, content_id)).encode("ascii")
            ))
        kids = " ".join("%d 0 R" % pid for pid in page_ids)
        add(("<< /Type /Pages /Kids [%s] /Count %d >>"
             % (kids, len(page_ids))).encode("ascii"))
        catalog_id = add(
            ("<< /Type /Catalog /Pages %d 0 R >>" % pages_id).encode("ascii")
        )
        info_id = add(
            ("<< /Title (%s) /Producer (Belay) >>"
             % _escape(_latin1(self.title))).encode("latin-1", "replace")
        )
        out = bytearray(b"%PDF-1.4\n")
        offsets = []
        for index, body in enumerate(objects, start=1):
            offsets.append(len(out))
            out += b"%d 0 obj\n" % index + body + b"\nendobj\n"
        xref_at = len(out)
        out += b"xref\n0 %d\n" % (len(objects) + 1)
        out += b"0000000000 65535 f \n"
        for offset in offsets:
            out += b"%010d 00000 n \n" % offset
        out += (
            b"trailer\n<< /Size %d /Root %d 0 R /Info %d 0 R >>\n"
            b"startxref\n%d\n%%%%EOF\n"
            % (len(objects) + 1, catalog_id, info_id, xref_at)
        )
        return bytes(out)


def build_qbr_pdf(item, kpis, gaps, today: date | None = None) -> bytes:
    """The branded PDF bytes for an approved QBR draft."""
    today = today or date.today()
    account = _account_of(item) or "Account"
    pdf = _Pdf("QBR - %s" % account)
    pdf.line(account, size=20, bold=True, gap=6)
    pdf.line(
        "Exported %s from approved draft %s (decided %s). "
        "Nothing in this document was sent without approval."
        % (today.isoformat(), item.id, item.decided_at or "unknown date"),
        size=10, rgb=(0.4, 0.43, 0.48),
    )
    pdf.rule()
    pdf.line("Key figures (pulled at export time)", size=13, bold=True, gap=6)
    for label, value in kpis:
        pdf.line("%s: %s" % (label, value))
    for gap in gaps:
        pdf.line("Gap: %s" % gap, size=10, rgb=(0.62, 0.25, 0.25))
    pdf.rule()
    pdf.line("Insight summary (approved draft, citations intact)",
             size=13, bold=True, gap=6)
    for paragraph in str(item.draft or "").split("\n"):
        pdf.line(paragraph)
    citations = getattr(item, "citations", None) or []
    if citations:
        pdf.rule()
        pdf.line("Sources", size=13, bold=True, gap=6)
        for entry in citations:
            label = entry.get("label") or entry.get("source") or ""
            url = entry.get("url") or ""
            pdf.line("[%s] %s%s" % (
                entry.get("id", "?"), label,
                (" - " + url) if url else "",
            ), size=10)
    unknowns = getattr(item, "unknowns", None) or []
    if unknowns:
        pdf.rule()
        pdf.line("Open questions (unknowns, not filled in)",
                 size=13, bold=True, gap=6)
        for unknown in unknowns:
            pdf.line("- %s: %s" % (
                unknown.get("label", "Unknown"),
                unknown.get("question", ""),
            ))
    return pdf.render()


def export_qbr_pdf(item, registry, audit, actor: str = "dashboard",
                   today: date | None = None) -> bytes:
    """Approval-gated export: PDF bytes, or QBRExportRefused.

    Gate order matters: state check first (nothing written, nothing
    audited on refusal), KPI pull, PDF build, audit append, then
    hand back the bytes. If the audit append fails, the export
    fails with it.
    """
    if item is None:
        raise QBRExportRefused("No such draft.")
    if item.agent != QBR_AGENT:
        raise QBRExportRefused(
            "Draft %s is from %s, not qbr-builder; only QBR drafts "
            "export as QBR PDFs." % (item.id, item.agent)
        )
    if item.status != EXPORTABLE_STATUS:
        raise QBRExportRefused(
            "Draft %s is %s. QBR export requires an approved draft; "
            "approve it in the queue first." % (item.id, item.status)
        )
    account = _account_of(item)
    kpis, gaps = pull_kpis(registry, account)
    pdf_bytes = build_qbr_pdf(item, kpis, gaps, today=today)
    if audit is not None:
        audit.record_export(item, actor=actor)
    return pdf_bytes


_FILENAME_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def qbr_filename(item, today: date | None = None) -> str:
    today = today or date.today()
    account = _FILENAME_SAFE.sub("-", _account_of(item) or "account").strip("-")
    return "qbr-%s-%s.pdf" % (account.lower(), today.isoformat())
