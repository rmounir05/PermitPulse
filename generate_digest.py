#!/usr/bin/env python3
"""
Orlando Morning Permit Digest Generator (Zero-Dependency Python 3)
------------------------------------------------------------------
Fetches live public building permit records from the City of Orlando
Socrata Open Data API (dataset ryhf-m453), categorizes them by trade
and estimated project value, and generates:
  1. sample-morning-digest.html  (mobile-friendly HTML email digest)
  2. sample-pro-permits.csv      (CRM-ready CSV export for Pro tier)
  3. latest-summary.json         (machine-readable run summary)

Usage:
  python3 generate_digest.py --days 5 --out-dir .
  python3 generate_digest.py --days 1 --trade "Roofing & Exterior" --min-cost 10000
"""

import argparse
import csv
import datetime as dt
import html
import json
import pathlib
import sys
import urllib.parse
import urllib.request

API_ENDPOINT = "https://data.cityoforlando.net/resource/ryhf-m453.json"
SOURCE_PORTAL_URL = "https://data.cityoforlando.net/Permitting/Permit-Applications/ryhf-m453"


def classify_trade(record: dict) -> str:
    """Map raw City of Orlando application_type + worktype into clean B2B trade buckets."""
    app = (record.get("application_type") or "").strip().lower()
    wt = (record.get("worktype") or "").strip().lower()
    proj = (record.get("project_name") or "").strip().lower()

    if "roof" in wt or "roof" in proj:
        return "Roofing & Exterior"
    if "electrical" in app or wt in {"lowvoltage", "evcs"}:
        return "Electrical & Low Voltage"
    if "mechanical" in app or "hvac" in proj or "chiller" in proj:
        return "Mechanical / HVAC"
    if "plumbing" in app or "gas" in app or wt in {"sewer", "natural", "propane"}:
        return "Plumbing & Gas"
    if "fire" in app or wt in {"firesupp", "fa"}:
        return "Fire Protection"
    if "engineering" in app or wt in {"fence", "sitewo", "asbuilt"}:
        return "Site Work, Fencing & Engineering"
    if "building" in app:
        return "General Building & Renovations"
    if "impact fee" in app or "benefit fee" in app:
        return "New Development / Impact Fees"
    return "Other Permits"


def parse_cost(raw_val) -> float:
    try:
        val = float(raw_val)
        return val if val >= 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def fmt_currency(amount: float) -> str:
    if amount <= 0:
        return "Not Listed"
    return "$" + format(amount, ",.0f")


def clean_str(val) -> str:
    if val is None:
        return ""
    return " ".join(str(val).strip().split())


def fetch_permits(days: int = 5, limit: int = 500) -> tuple[list[dict], str, str]:
    """Fetch recent City of Orlando permits ordered by processed_date DESC."""
    today = dt.date.today()
    start_date = today - dt.timedelta(days=days)
    start_iso = f"{start_date.isoformat()}T00:00:00"

    params = {
        "$where": f"processed_date >= '{start_iso}'",
        "$order": "processed_date DESC",
        "$limit": str(limit),
    }
    url = f"{API_ENDPOINT}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "OrlandoPermitDigest/1.0 (+https://data.cityoforlando.net)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        if resp.status != 200:
            raise RuntimeError(f"City of Orlando API returned HTTP {resp.status}")
        data = json.loads(resp.read().decode("utf-8"))

    if not isinstance(data, list):
        raise RuntimeError("Unexpected API response format (expected JSON array)")

    return data, start_date.isoformat(), today.isoformat()


def normalize_records(raw_records: list[dict], trade_filter: str | None = None, min_cost: float = 0.0) -> list[dict]:
    normalized = []
    for r in raw_records:
        cost = parse_cost(r.get("estimated_cost"))
        trade = classify_trade(r)
        if trade_filter and trade.lower() != trade_filter.lower():
            continue
        if cost < min_cost:
            continue

        proc_date = clean_str(r.get("processed_date"))[:10]
        issue_date = clean_str(r.get("issue_permit_date"))[:10]
        contractor_name = clean_str(r.get("contractor_name")) or clean_str(r.get("contractor")) or "Owner / Not Listed"
        phone = clean_str(r.get("contractor_phone_number"))
        contractor_addr = clean_str(r.get("contractor_address"))
        sqft = clean_str(r.get("square_footage"))
        if sqft == "0":
            sqft = ""

        normalized.append(
            {
                "permit_number": clean_str(r.get("permit_number")),
                "processed_date": proc_date,
                "issue_permit_date": issue_date,
                "trade_category": trade,
                "application_type": clean_str(r.get("application_type")),
                "worktype": clean_str(r.get("worktype")),
                "plan_review_type": clean_str(r.get("plan_review_type")),
                "application_status": clean_str(r.get("application_status")),
                "estimated_cost": cost,
                "estimated_cost_fmt": fmt_currency(cost),
                "permit_address": clean_str(r.get("permit_address")),
                "neighborhood": clean_str(r.get("neighborhood")) or "City of Orlando",
                "project_name": clean_str(r.get("project_name")),
                "contractor_name": contractor_name,
                "contractor_phone": phone,
                "contractor_address": contractor_addr,
                "property_owner_name": clean_str(r.get("property_owner_name")),
                "square_footage": sqft,
            }
        )

    normalized.sort(key=lambda x: (x["estimated_cost"], x["processed_date"]), reverse=True)
    return normalized


def write_csv(records: list[dict], out_path: pathlib.Path) -> None:
    fieldnames = [
        "permit_number",
        "processed_date",
        "issue_permit_date",
        "trade_category",
        "application_type",
        "worktype",
        "plan_review_type",
        "application_status",
        "estimated_cost",
        "permit_address",
        "neighborhood",
        "project_name",
        "contractor_name",
        "contractor_phone",
        "contractor_address",
        "property_owner_name",
        "square_footage",
    ]
    with out_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for r in records:
            writer.writerow({k: r[k] for k in fieldnames})


def render_html(records: list[dict], start_date: str, end_date: str, brand_name: str = "PermitPulse") -> str:
    total_permits = len(records)
    total_value = sum(r["estimated_cost"] for r in records)
    high_value = [r for r in records if r["estimated_cost"] >= 25000]
    with_phone = sum(1 for r in records if r["contractor_phone"])

    trade_counts: dict[str, int] = {}
    trade_values: dict[str, float] = {}
    for r in records:
        t = r["trade_category"]
        trade_counts[t] = trade_counts.get(t, 0) + 1
        trade_values[t] = trade_values.get(t, 0.0) + r["estimated_cost"]

    sorted_trades = sorted(trade_counts.items(), key=lambda kv: (-trade_values[kv[0]], -kv[1]))
    featured = records[:15]

    dates_present = sorted({r["processed_date"] for r in records if r["processed_date"]})
    date_window = f"{dates_present[0]} to {dates_present[-1]}" if dates_present else f"{start_date} to {end_date}"

    trade_rows_html = []
    for t_name, count in sorted_trades:
        val_str = fmt_currency(trade_values[t_name])
        trade_rows_html.append(
            "<tr>"
            f"<td style=\"padding:8px 12px;border-bottom:1px solid #e5e7eb;font-weight:600;color:#111827;\">{html.escape(t_name)}</td>"
            f"<td style=\"padding:8px 12px;border-bottom:1px solid #e5e7eb;text-align:right;color:#374151;\">{count}</td>"
            f"<td style=\"padding:8px 12px;border-bottom:1px solid #e5e7eb;text-align:right;font-weight:600;color:#065f46;\">{html.escape(val_str)}</td>"
            "</tr>"
        )

    permit_cards_html = []
    for r in featured:
        phone_badge = (
            f"<span style=\"display:inline-block;background:#ecfdf5;color:#065f46;border:1px solid #a7f3d0;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600;margin-left:6px;\">{html.escape(r['contractor_phone'])}</span>"
            if r["contractor_phone"]
            else ""
        )
        proj_line = (
            f"<div style=\"font-size:13px;color:#374151;margin-top:4px;\"><strong>Project:</strong> {html.escape(r['project_name'])}</div>"
            if r["project_name"]
            else ""
        )
        permit_cards_html.append(
            "<div style=\"border:1px solid #e5e7eb;border-radius:10px;padding:14px 16px;margin-bottom:12px;background:#ffffff;\">"
            "<div style=\"display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;\">"
            "<div>"
            f"<span style=\"font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:0.04em;color:#1d4ed8;background:#eff6ff;padding:3px 8px;border-radius:6px;\">{html.escape(r['trade_category'])}</span>"
            f"<span style=\"font-size:12px;color:#6b7280;margin-left:8px;\">{html.escape(r['permit_number'])} &bull; Filed {html.escape(r['processed_date'])}</span>"
            "</div>"
            f"<div style=\"font-size:17px;font-weight:800;color:#065f46;\">{html.escape(r['estimated_cost_fmt'])}</div>"
            "</div>"
            f"<div style=\"font-size:15px;font-weight:700;color:#111827;margin-top:8px;\">{html.escape(r['permit_address'])} <span style=\"font-weight:400;color:#6b7280;\">({html.escape(r['neighborhood'])})</span></div>"
            f"<div style=\"font-size:13px;color:#4b5563;margin-top:4px;\"><strong>Type:</strong> {html.escape(r['application_type'])} / {html.escape(r['worktype'] or 'General')} &bull; <strong>Status:</strong> {html.escape(r['application_status'] or 'Active')}</div>"
            f"{proj_line}"
            f"<div style=\"font-size:13px;color:#111827;margin-top:6px;\"><strong>Contractor:</strong> {html.escape(r['contractor_name'])} {phone_badge}</div>"
            "</div>"
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(brand_name)} — Morning Building Permit Digest ({html.escape(date_window)})</title>
</head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;color:#111827;">
  <div style="max-width:680px;margin:0 auto;padding:20px 12px;">
    <div style="background:#0f172a;color:#ffffff;border-radius:12px 12px 0 0;padding:24px 24px 20px;">
      <div style="font-size:12px;letter-spacing:0.08em;text-transform:uppercase;color:#93c5fd;font-weight:700;">{html.escape(brand_name)} &bull; 6:30 AM ET Brief</div>
      <h1 style="margin:8px 0 6px;font-size:24px;line-height:1.25;">City of Orlando Morning Permit Digest</h1>
      <div style="font-size:14px;color:#cbd5e1;">Verified public filings from <strong>{html.escape(date_window)}</strong> &bull; Delivered before your competitors wake up</div>
    </div>
    <div style="background:#ffffff;padding:18px 24px;border-left:1px solid #e5e7eb;border-right:1px solid #e5e7eb;">
      <table role="presentation" style="width:100%;border-collapse:collapse;">
        <tr>
          <td style="width:25%;padding:8px;text-align:center;background:#f8fafc;border-radius:8px;"><div style="font-size:22px;font-weight:800;color:#0f172a;">{total_permits}</div><div style="font-size:11px;text-transform:uppercase;color:#64748b;margin-top:2px;">Total Permits</div></td>
          <td style="width:25%;padding:8px;text-align:center;background:#f0fdf4;border-radius:8px;"><div style="font-size:22px;font-weight:800;color:#065f46;">{html.escape(fmt_currency(total_value))}</div><div style="font-size:11px;text-transform:uppercase;color:#64748b;margin-top:2px;">Est. Job Value</div></td>
          <td style="width:25%;padding:8px;text-align:center;background:#eff6ff;border-radius:8px;"><div style="font-size:22px;font-weight:800;color:#1d4ed8;">{len(high_value)}</div><div style="font-size:11px;text-transform:uppercase;color:#64748b;margin-top:2px;">Jobs &ge; $25K</div></td>
          <td style="width:25%;padding:8px;text-align:center;background:#fefce8;border-radius:8px;"><div style="font-size:22px;font-weight:800;color:#854d0e;">{with_phone}</div><div style="font-size:11px;text-transform:uppercase;color:#64748b;margin-top:2px;">With GC Phone</div></td>
        </tr>
      </table>
    </div>
    <div style="background:#f9fafb;padding:20px 24px;border-left:1px solid #e5e7eb;border-right:1px solid #e5e7eb;">
      <h2 style="margin:0 0 12px;font-size:17px;color:#0f172a;">Top {len(featured)} High-Value Jobsite Opportunities</h2>
      <p style="margin:0 0 14px;font-size:13px;color:#4b5563;">Sorted by estimated construction value. Pro subscribers also receive the full <strong>{total_permits}-row CSV</strong> attached for instant CRM upload.</p>
      {"".join(permit_cards_html)}
    </div>
    <div style="background:#ffffff;padding:20px 24px;border-left:1px solid #e5e7eb;border-right:1px solid #e5e7eb;border-top:1px solid #e5e7eb;">
      <h2 style="margin:0 0 10px;font-size:16px;color:#0f172a;">Breakdown by Trade Category</h2>
      <table role="presentation" style="width:100%;border-collapse:collapse;font-size:13px;">
        <thead><tr style="background:#f8fafc;"><th style="padding:8px 12px;text-align:left;border-bottom:2px solid #e5e7eb;color:#475569;">Trade</th><th style="padding:8px 12px;text-align:right;border-bottom:2px solid #e5e7eb;color:#475569;">Permits</th><th style="padding:8px 12px;text-align:right;border-bottom:2px solid #e5e7eb;color:#475569;">Est. Value</th></tr></thead>
        <tbody>{"".join(trade_rows_html)}</tbody>
      </table>
    </div>
    <div style="background:#f8fafc;padding:16px 24px;border:1px solid #e5e7eb;border-radius:0 0 12px 12px;font-size:12px;color:#64748b;line-height:1.5;">
      <div><strong>Data Source:</strong> Official City of Orlando Open Data Portal (<a href="{SOURCE_PORTAL_URL}" style="color:#1d4ed8;">Permit Applications Dataset ryhf-m453</a>). Covers City of Orlando municipal limits.</div>
      <div style="margin-top:6px;">You are receiving this digest because you subscribed to {html.escape(brand_name)}. &bull; Reply &quot;STOP&quot; to unsubscribe &bull; PermitPulse &bull; 2200 W Washington Street, Orlando, FL 32805</div>
    </div>
  </div>
</body>
</html>"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate Orlando Morning Building Permit Digest from live Socrata API.")
    parser.add_argument("--days", type=int, default=5, help="Lookback window in days (default: 5)")
    parser.add_argument("--limit", type=int, default=500, help="Max records to fetch (default: 500)")
    parser.add_argument("--trade", type=str, default=None, help="Optional single trade category filter")
    parser.add_argument("--min-cost", type=float, default=0.0, help="Minimum estimated_cost filter")
    parser.add_argument("--out-dir", type=str, default=".", help="Output directory")
    args = parser.parse_args()

    out_dir = pathlib.Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    raw_records, start_date, end_date = fetch_permits(days=args.days, limit=args.limit)
    records = normalize_records(raw_records, trade_filter=args.trade, min_cost=args.min_cost)

    if not records:
        print("WARNING: 0 permits returned for filter criteria.", file=sys.stderr)
        return 1

    html_path = out_dir / "sample-morning-digest.html"
    csv_path = out_dir / "sample-pro-permits.csv"
    summary_path = out_dir / "latest-summary.json"

    html_path.write_text(render_html(records, start_date, end_date), encoding="utf-8")
    write_csv(records, csv_path)

    dates_present = sorted({r["processed_date"] for r in records if r["processed_date"]})
    summary = {
        "generated_at_local": dt.datetime.now().isoformat(timespec="seconds"),
        "api_endpoint": API_ENDPOINT,
        "lookback_days": args.days,
        "total_permits": len(records),
        "total_estimated_value_usd": sum(r["estimated_cost"] for r in records),
        "permits_with_cost_gt_0": sum(1 for r in records if r["estimated_cost"] > 0),
        "permits_gte_25k": sum(1 for r in records if r["estimated_cost"] >= 25000),
        "permits_with_contractor_phone": sum(1 for r in records if r["contractor_phone"]),
        "date_range": {"min": dates_present[0] if dates_present else start_date, "max": dates_present[-1] if dates_present else end_date},
        "top_10_permits": records[:10],
    }
    summary_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print(f"SUCCESS: Fetched {len(records)} live City of Orlando permits ({summary['date_range']['min']} to {summary['date_range']['max']}).")
    print(f"Total Estimated Value: {fmt_currency(summary['total_estimated_value_usd'])}")
    print(f"Permits >= $25K: {summary['permits_gte_25k']} | With GC Phone: {summary['permits_with_contractor_phone']}")
    print(f"Wrote: {html_path}")
    print(f"Wrote: {csv_path}")
    print(f"Wrote: {summary_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
