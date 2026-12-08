#!/usr/bin/env python3
"""Lead Finder using Google Places API (New) Text Search."""

import argparse
import csv
import sys
from pathlib import Path
from typing import Any, Dict, List

import requests

from audit import PLACES_SEARCH_URL, load_api_key

LEADS_FIELD_MASK = ",".join([
    "places.displayName",
    "places.formattedAddress",
    "places.nationalPhoneNumber",
    "places.rating",
    "places.userRatingCount",
    "places.websiteUri",
    "places.regularOpeningHours",
])


def find_places(category: str, city: str, api_key: str, limit: int = 20) -> List[Dict[str, Any]]:
    """Search Google Places API (New) for up to `limit` (max 20) businesses."""
    query = f"{category} in {city}".strip()
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": LEADS_FIELD_MASK,
    }
    payload = {
        "textQuery": query,
        "pageSize": min(max(limit, 1), 20),
    }

    resp = requests.post(PLACES_SEARCH_URL, headers=headers, json=payload, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(
            f"Google Places API error ({resp.status_code}): {resp.text[:300]}"
        )

    return resp.json().get("places") or []


def build_lead_row(place: Dict[str, Any]) -> Dict[str, Any]:
    """Extract CSV fields and flag local SEO weaknesses for a place."""
    name = (place.get("displayName") or {}).get("text") or "Unknown"
    address = place.get("formattedAddress") or ""
    phone = place.get("nationalPhoneNumber") or ""
    rating = place.get("rating")
    review_count = int(place.get("userRatingCount") or 0)
    website_url = place.get("websiteUri") or ""
    opening_hours = place.get("regularOpeningHours") or {}
    has_hours = len(opening_hours.get("weekdayDescriptions") or []) > 0

    weaknesses: List[str] = []
    if not website_url:
        weaknesses.append("Missing website")
    if review_count < 25:
        weaknesses.append(f"Under 25 reviews ({review_count})")
    if rating is None:
        weaknesses.append("Rating under 4.3 (none)")
    elif rating < 4.3:
        weaknesses.append(f"Rating under 4.3 ({rating:.1f})")
    if not has_hours:
        weaknesses.append("Missing opening hours")

    return {
        "Business Name": name,
        "Address": address,
        "Phone": phone,
        "Rating": f"{rating:.1f}" if rating is not None else "",
        "Review Count": review_count,
        "Website URL": website_url,
        "Weaknesses": "; ".join(weaknesses) if weaknesses else "None",
    }


def save_leads_csv(rows: List[Dict[str, Any]], csv_path: Path) -> None:
    """Write extracted leads to a UTF-8 CSV file."""
    fieldnames = [
        "Business Name",
        "Address",
        "Phone",
        "Rating",
        "Review Count",
        "Website URL",
        "Weaknesses",
    ]
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find up to 20 local business leads and flag GBP weaknesses in leads.csv."
    )
    parser.add_argument("category", help='Business category, e.g. "auto repair"')
    parser.add_argument("city", help='City and state, e.g. "Topeka, KS"')
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    csv_path = base_dir / "leads.csv"
    api_key = load_api_key(base_dir)

    print(f'Searching up to 20 businesses for "{args.category}" in "{args.city}"...')
    places = find_places(args.category, args.city, api_key, limit=20)
    rows = [build_lead_row(place) for place in places]
    save_leads_csv(rows, csv_path)

    flagged_count = sum(1 for r in rows if r["Weaknesses"] != "None")
    print(f"Saved {len(rows)} businesses to {csv_path} ({flagged_count} with flagged weaknesses).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
