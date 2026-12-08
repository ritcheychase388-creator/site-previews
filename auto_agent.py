#!/usr/bin/env python3
"""Automated daily local-business preview generator, Gmail draft creator, and ntfy notifier."""

import argparse
import base64
import html
import imaplib
import json
import os
import re
import sys
import time
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qs, unquote, urlparse

import requests
from bs4 import BeautifulSoup

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACE_DETAILS_URL = "https://places.googleapis.com/v1/places/{place_id}"
DEFAULT_BASE_URL = "https://ritcheychase388-creator.github.io/site-previews"
TARGET_CITY = "Topeka, KS"
MAX_NEW_LEADS = 3

EMAIL_REGEX = re.compile(r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b")
IGNORED_EMAIL_DOMAINS = {
    "facebook.com",
    "fb.com",
    "fbcdn.net",
    "example.com",
    "sentry.io",
    "wixpress.com",
    "duckduckgo.com",
    "google.com",
    "googleapis.com",
    "schema.org",
    "w3.org",
}
IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


def load_env_fallback(base_dir: Path) -> None:
    """Populate missing env vars from local .env file (for local testing)."""
    env_path = base_dir / ".env"
    if not env_path.exists():
        return

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip().strip("\"'")
            if key and not os.getenv(key):
                os.environ[key] = val
        elif not os.getenv("GOOGLE_MAPS_API_KEY"):
            os.environ["GOOGLE_MAPS_API_KEY"] = line.strip("\"'")


def slugify(text: str) -> str:
    """Create a URL-friendly hyphenated slug."""
    cleaned = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return cleaned or "business"


def load_json_list(path: Path) -> List[str]:
    """Load a JSON list of strings from disk."""
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {path}")
    return [str(item) for item in data]


def save_json_list(path: Path, items: List[str]) -> None:
    """Write a JSON list cleanly with indentation."""
    path.write_text(json.dumps(items, indent=2) + "\n", encoding="utf-8")


def find_new_leads_without_websites(
    niches: List[str],
    seen_ids: Set[str],
    api_key: str,
    limit: int = MAX_NEW_LEADS,
) -> List[Tuple[str, str]]:
    """Search niches in Topeka, KS until `limit` unseen businesses without websites are found."""
    selected: List[Tuple[str, str]] = []
    queued_ids: Set[str] = set()

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": "places.id,places.displayName,places.websiteUri",
    }

    for niche in niches:
        if len(selected) >= limit:
            break

        payload = {"textQuery": f"{niche} in {TARGET_CITY}", "pageSize": 20}
        resp = requests.post(PLACES_SEARCH_URL, headers=headers, json=payload, timeout=20)
        if resp.status_code != 200:
            print(f"Warning: Places search failed for '{niche}' ({resp.status_code}): {resp.text[:200]}")
            continue

        places = resp.json().get("places") or []
        for place in places:
            place_id = (place.get("id") or "").strip()
            website = (place.get("websiteUri") or "").strip()
            if not place_id or website:
                continue
            if place_id in seen_ids or place_id in queued_ids:
                continue

            queued_ids.add(place_id)
            selected.append((place_id, niche))
            if len(selected) >= limit:
                break

    return selected


def fetch_full_place_details(place_id: str, api_key: str) -> Dict[str, Any]:
    """Fetch complete Google Places (New) details for a Place ID."""
    field_mask = ",".join([
        "id",
        "displayName",
        "formattedAddress",
        "nationalPhoneNumber",
        "internationalPhoneNumber",
        "regularOpeningHours",
        "rating",
        "userRatingCount",
        "reviews",
        "primaryTypeDisplayName",
        "googleMapsUri",
    ])
    headers = {
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": field_mask,
    }
    url = PLACE_DETAILS_URL.format(place_id=place_id)
    resp = requests.get(url, headers=headers, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(f"Place details error for {place_id} ({resp.status_code}): {resp.text[:250]}")

    data = resp.json()
    name = (data.get("displayName") or {}).get("text") or "Local Business"
    phone = data.get("nationalPhoneNumber") or data.get("internationalPhoneNumber") or ""
    tel_digits = re.sub(r"[^\d+]", "", phone)
    hours = (data.get("regularOpeningHours") or {}).get("weekdayDescriptions") or []
    category = (data.get("primaryTypeDisplayName") or {}).get("text") or "Local Service Provider"

    raw_reviews = data.get("reviews") or []
    parsed_reviews: List[Dict[str, Any]] = []
    for rev in raw_reviews:
        text = ((rev.get("text") or {}).get("text") or "").strip()
        author = ((rev.get("authorAttribution") or {}).get("displayName") or "Google Reviewer").strip()
        rel_time = (rev.get("relativePublishTimeDescription") or "").strip()
        rev_rating = rev.get("rating")
        if text:
            parsed_reviews.append({
                "author": author,
                "rating": rev_rating,
                "relative_time": rel_time,
                "text": text,
            })

    positive_reviews = [r for r in parsed_reviews if (r.get("rating") or 0) >= 4]
    if positive_reviews:
        parsed_reviews = sorted(positive_reviews, key=lambda r: r.get("rating") or 0, reverse=True)

    return {
        "place_id": place_id,
        "name": name,
        "address": data.get("formattedAddress") or TARGET_CITY,
        "phone": phone,
        "tel_href": f"tel:{tel_digits}" if tel_digits else "",
        "hours": hours,
        "rating": data.get("rating"),
        "review_count": int(data.get("userRatingCount") or 0),
        "reviews": parsed_reviews[:4],
        "category": category,
        "maps_url": data.get("googleMapsUri") or "",
    }


def _extract_valid_emails(text: str) -> List[str]:
    """Extract plausible public business email addresses from text."""
    found: List[str] = []
    for candidate in EMAIL_REGEX.findall(text or ""):
        email = candidate.strip().lower()
        if email.endswith(IGNORED_EMAIL_EXTENSIONS):
            continue
        domain = email.split("@", 1)[-1]
        if any(domain == bad or domain.endswith(f".{bad}") for bad in IGNORED_EMAIL_DOMAINS):
            continue
        if email not in found:
            found.append(email)
    return found


def _unwrap_ddg_url(href: str) -> str:
    """Resolve DuckDuckGo redirect URLs to their target URL."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        uddg = parse_qs(parsed.query).get("uddg")
        if uddg:
            return unquote(uddg[0])
    return href


def _is_facebook_business_url(url: str) -> bool:
    """Filter out generic Facebook utility paths in favor of business pages."""
    parsed = urlparse(url.lower())
    if "facebook.com" not in parsed.netloc:
        return False
    blocked_prefixes = (
        "/sharer",
        "/share",
        "/login",
        "/policies",
        "/privacy",
        "/help",
        "/settings",
        "/watch",
        "/marketplace",
        "/events",
        "/groups",
        "/gaming",
    )
    return not parsed.path.startswith(blocked_prefixes) and parsed.path not in ("", "/")


def _decode_bing_url(href: str) -> str:
    """Decode Bing redirect URLs (`u=a1<base64>`) to their target URL."""
    qs = parse_qs(urlparse(href).query)
    u = (qs.get("u") or [""])[0]
    if u.startswith("a1"):
        b64 = u[2:]
        b64 += "=" * (-len(b64) % 4)
        try:
            return base64.urlsafe_b64decode(b64).decode("utf-8", errors="ignore")
        except Exception:
            return href
    return href


def search_facebook_and_email(business_name: str, city: str = TARGET_CITY) -> Tuple[Optional[str], Optional[str]]:
    """Search the web for a business's Facebook page URL and any public email address."""
    query = f'"{business_name}" "{city}" facebook'
    facebook_url: Optional[str] = None
    found_email: Optional[str] = None

    # 1. Try DuckDuckGo HTML search
    try:
        resp = requests.post(
            "https://html.duckduckgo.com/html/",
            data={"q": query},
            headers={"User-Agent": USER_AGENT},
            timeout=15,
        )
        if resp.status_code == 200 and resp.text:
            soup = BeautifulSoup(resp.text, "html.parser")
            snippet_emails = _extract_valid_emails(soup.get_text(" ", strip=True))
            if snippet_emails:
                found_email = snippet_emails[0]

            for link in soup.select("a.result__a, a[href]"):
                resolved = _unwrap_ddg_url(link.get("href", ""))
                if _is_facebook_business_url(resolved):
                    facebook_url = resolved.split("?")[0] if "/p/" not in resolved else resolved
                    break
    except requests.RequestException as exc:
        print(f"    DuckDuckGo search failed for {business_name}: {exc}")

    # 2. Fallback to Bing organic search if Facebook URL still not found
    if not facebook_url:
        try:
            bing_resp = requests.get(
                "https://www.bing.com/search",
                params={"q": query},
                headers={"User-Agent": USER_AGENT},
                timeout=15,
            )
            if bing_resp.status_code == 200 and bing_resp.text:
                bing_soup = BeautifulSoup(bing_resp.text, "html.parser")
                if not found_email:
                    bing_emails = _extract_valid_emails(bing_soup.get_text(" ", strip=True))
                    if bing_emails:
                        found_email = bing_emails[0]
                for li in bing_soup.select("li.b_algo"):
                    anchor = li.select_one("h2 a")
                    if not anchor:
                        continue
                    resolved = _decode_bing_url(anchor.get("href", ""))
                    if _is_facebook_business_url(resolved):
                        facebook_url = resolved.split("?")[0] if "/p/" not in resolved else resolved
                        break
        except requests.RequestException as exc:
            print(f"    Bing search failed for {business_name}: {exc}")

    # 3. If a Facebook page was found and we still have no email, inspect its HTML briefly
    if facebook_url and not found_email:
        try:
            fb_resp = requests.get(
                facebook_url,
                headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
                timeout=12,
            )
            if fb_resp.status_code == 200:
                fb_emails = _extract_valid_emails(fb_resp.text)
                if fb_emails:
                    found_email = fb_emails[0]
        except requests.RequestException:
            pass

    return facebook_url, found_email


def generate_preview_html(
    details: Dict[str, Any],
    niche: str,
    facebook_url: Optional[str],
) -> str:
    """Render a clean, mobile-first single-page HTML preview site for the business."""
    name = html.escape(details["name"])
    category = html.escape(details["category"])
    niche_title = html.escape(niche.title())
    address = html.escape(details["address"])
    phone = html.escape(details["phone"] or "Call for availability")
    tel_href = html.escape(details["tel_href"])
    maps_url = html.escape(details["maps_url"])

    rating = details["rating"]
    review_count = details["review_count"]
    if rating is not None:
        rating_badge = f"{rating:.1f} ★ &middot; {review_count} Google Reviews"
    elif review_count > 0:
        rating_badge = f"{review_count} Google Reviews"
    else:
        rating_badge = "Trusted Local Service in Topeka, KS"

    if details["tel_href"]:
        primary_cta = f'<a class="btn btn-primary" href="{tel_href}">Call Now: {phone}</a>'
        sticky_cta = f'<a class="sticky-call" href="{tel_href}">Tap to Call {phone}</a>'
    else:
        primary_cta = '<a class="btn btn-primary" href="#contact">View Hours &amp; Location</a>'
        sticky_cta = ""

    secondary_cta = (
        f'<a class="btn btn-secondary" href="{maps_url}" target="_blank" rel="noopener">Get Directions</a>'
        if maps_url
        else ""
    )

    if details["hours"]:
        hours_items = "\n".join(
            f'<li><span>{html.escape(line.split(":", 1)[0])}</span>'
            f'<strong>{html.escape(line.split(":", 1)[1].strip() if ":" in line else line)}</strong></li>'
            for line in details["hours"]
        )
    else:
        hours_items = "<li><span>Hours</span><strong>Call to confirm today's availability</strong></li>"

    if details["reviews"]:
        review_cards = "\n".join(
            '<article class="review-card">'
            '<div class="review-head">'
            f'<strong>{html.escape(rev["author"])}</strong>'
            f'<span class="stars">{"★" * int(round(rev["rating"] or 5))}</span>'
            "</div>"
            f'<p class="review-text">&ldquo;{html.escape(rev["text"])}&rdquo;</p>'
            + (
                f'<div class="review-date">{html.escape(rev["relative_time"])}</div>'
                if rev["relative_time"]
                else ""
            )
            + "</article>"
            for rev in details["reviews"]
        )
    else:
        review_cards = (
            '<article class="review-card">'
            '<p class="review-text">Customer reviews will appear here as local Topeka '
            "homeowners and drivers share their feedback on Google.</p>"
            "</article>"
        )

    fb_link_html = (
        f'<p class="meta-line"><strong>Facebook:</strong> '
        f'<a href="{html.escape(facebook_url)}" target="_blank" rel="noopener">Visit Facebook Page</a></p>'
        if facebook_url
        else ""
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{name} | {niche_title} in Topeka, KS</title>
  <style>
    :root {{
      --bg: #f8fafc;
      --surface: #ffffff;
      --ink: #0f172a;
      --muted: #475569;
      --accent: #1d4ed8;
      --accent-dark: #1e3a8a;
      --border: #e2e8f0;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      color: var(--ink);
      background: var(--bg);
      line-height: 1.55;
      padding-bottom: 72px;
    }}
    .container {{
      width: 100%;
      max-width: 920px;
      margin: 0 auto;
      padding: 0 18px;
    }}
    .hero {{
      background: linear-gradient(135deg, #0f172a 0%, #1e3a8a 100%);
      color: #ffffff;
      padding: 44px 0 40px;
    }}
    .pill {{
      display: inline-block;
      background: rgba(255, 255, 255, 0.14);
      border: 1px solid rgba(255, 255, 255, 0.25);
      border-radius: 999px;
      padding: 5px 12px;
      font-size: 13px;
      font-weight: 600;
      margin-bottom: 14px;
    }}
    h1 {{
      font-size: clamp(1.75rem, 4vw, 2.5rem);
      font-weight: 800;
      line-height: 1.15;
      margin-bottom: 10px;
    }}
    .subtitle {{
      color: #cbd5e1;
      font-size: 1rem;
      max-width: 600px;
      margin-bottom: 22px;
    }}
    .cta-row {{
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
    }}
    .btn {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      padding: 13px 20px;
      border-radius: 10px;
      font-weight: 700;
      font-size: 15px;
      text-decoration: none;
      transition: opacity 0.15s ease;
    }}
    .btn:hover {{ opacity: 0.92; }}
    .btn-primary {{
      background: #22c55e;
      color: #052e16;
    }}
    .btn-secondary {{
      background: rgba(255, 255, 255, 0.12);
      color: #ffffff;
      border: 1px solid rgba(255, 255, 255, 0.3);
    }}
    main {{ padding: 28px 0; }}
    .grid {{
      display: grid;
      grid-template-columns: 1fr;
      gap: 20px;
    }}
    @media (min-width: 740px) {{
      .grid {{ grid-template-columns: 1.15fr 0.85fr; }}
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 20px;
      box-shadow: 0 2px 10px rgba(15, 23, 42, 0.04);
    }}
    h2 {{
      font-size: 1.15rem;
      font-weight: 800;
      margin-bottom: 12px;
      color: var(--ink);
    }}
    .highlights {{
      list-style: none;
      display: grid;
      gap: 10px;
      color: var(--muted);
      font-size: 15px;
    }}
    .highlights li::before {{
      content: "✓ ";
      color: #16a34a;
      font-weight: 800;
    }}
    .hours-list {{
      list-style: none;
      display: grid;
      gap: 8px;
      font-size: 14px;
    }}
    .hours-list li {{
      display: flex;
      justify-content: space-between;
      gap: 12px;
      padding-bottom: 6px;
      border-bottom: 1px solid #f1f5f9;
      color: var(--muted);
    }}
    .hours-list li:last-child {{ border-bottom: none; padding-bottom: 0; }}
    .hours-list strong {{ color: var(--ink); font-weight: 600; text-align: right; }}
    .meta-line {{
      margin-top: 12px;
      font-size: 14px;
      color: var(--muted);
    }}
    .meta-line a {{ color: var(--accent); font-weight: 600; text-decoration: none; }}
    .reviews-grid {{
      margin-top: 20px;
      display: grid;
      gap: 14px;
    }}
    .review-card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px;
    }}
    .review-head {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      margin-bottom: 6px;
      font-size: 14px;
    }}
    .stars {{ color: #f59e0b; letter-spacing: 1px; }}
    .review-text {{ color: #334155; font-size: 14.5px; }}
    .review-date {{ margin-top: 8px; font-size: 12px; color: #64748b; }}
    footer {{
      text-align: center;
      padding: 20px 18px;
      color: #64748b;
      font-size: 13px;
    }}
    .sticky-bar {{
      position: fixed;
      left: 0;
      right: 0;
      bottom: 0;
      background: #0f172a;
      padding: 10px 16px;
      display: flex;
      justify-content: center;
      box-shadow: 0 -4px 14px rgba(15, 23, 42, 0.2);
    }}
    .sticky-call {{
      display: block;
      width: 100%;
      max-width: 480px;
      text-align: center;
      background: #22c55e;
      color: #052e16;
      font-weight: 800;
      padding: 12px 16px;
      border-radius: 10px;
      text-decoration: none;
      font-size: 15px;
    }}
    @media (min-width: 740px) {{
      .sticky-bar {{ display: none; }}
      body {{ padding-bottom: 16px; }}
    }}
  </style>
</head>
<body>
  <header class="hero">
    <div class="container">
      <div class="pill">{rating_badge}</div>
      <h1>{name}</h1>
      <p class="subtitle">Reliable {category.lower()} serving customers in Topeka, KS and nearby neighborhoods.</p>
      <div class="cta-row">
        {primary_cta}
        {secondary_cta}
      </div>
    </div>
  </header>

  <main class="container">
    <div class="grid">
      <section class="card">
        <h2>Why Topeka Customers Choose Us</h2>
        <ul class="highlights">
          <li>Local {niche_title} specialists in Topeka, KS</li>
          <li>Fast tap-to-call scheduling and straightforward estimates</li>
          <li>Verified Google listing with local customer feedback</li>
        </ul>
      </section>

      <section class="card" id="contact">
        <h2>Hours &amp; Location</h2>
        <ul class="hours-list">
          {hours_items}
        </ul>
        <p class="meta-line"><strong>Address:</strong> {address}</p>
        <p class="meta-line"><strong>Phone:</strong> {f'<a href="{tel_href}">{phone}</a>' if details["tel_href"] else phone}</p>
        {fb_link_html}
      </section>
    </div>

    <section class="reviews-grid">
      <h2>Customer Reviews</h2>
      {review_cards}
    </section>
  </main>

  <footer>
    Website preview prepared for {name} &middot; Topeka, KS
  </footer>

  {f'<div class="sticky-bar">{sticky_cta}</div>' if sticky_cta else ''}
</body>
</html>
"""


def save_gmail_draft(
    gmail_address: str,
    gmail_app_password: str,
    to_email: str,
    business_name: str,
    preview_url: str,
    details: Dict[str, Any],
) -> bool:
    """Save a ready-to-send draft directly into [Gmail]/Drafts via IMAP."""
    msg = EmailMessage()
    msg["From"] = gmail_address
    msg["To"] = to_email
    msg["Subject"] = f"[EDIT SUBJECT] Quick website preview for {business_name}"

    rating_line = ""
    if details.get("rating") is not None:
        rating_line = (
            f"I noticed your {details['rating']:.1f}-star reputation on Google "
            f"({details['review_count']} reviews) in Topeka, KS, "
        )
    else:
        rating_line = f"I came across {business_name} on Google Maps in Topeka, KS, "

    body = (
        f"Hi {business_name} team,\n\n"
        f"{rating_line}and saw that your listing doesn't have a website linked yet.\n\n"
        f"I put together a quick, mobile-friendly preview site using your public business info "
        f"so you can see how it looks on a phone:\n"
        f"{preview_url}\n\n"
        f"If you'd like me to customize it or connect it to your domain, just reply to this email "
        f"or let me know a good time to chat.\n\n"
        f"Best regards,\n"
    )
    msg.set_content(body)

    try:
        with imaplib.IMAP4_SSL("imap.gmail.com", 993) as imap:
            imap.login(gmail_address, gmail_app_password)
            status, _ = imap.append(
                '"[Gmail]/Drafts"',
                "\\Draft",
                imaplib.Time2Internaldate(time.time()),
                msg.as_bytes(),
            )
            return status == "OK"
    except Exception as exc:
        print(f"    Gmail Draft error for {business_name}: {exc}")
        return False


def send_ntfy_notification(ntfy_topic: str, results: List[Dict[str, Any]]) -> None:
    """Send a push notification summary via ntfy.sh."""
    if not ntfy_topic:
        print("Skipping ntfy notification (NTFY_TOPIC not set).")
        return

    if not results:
        title = "Daily Lead Agent: 0 new leads found"
        body = "Checked all niches in niches.json; no unseen businesses without websites were found today."
    else:
        title = f"Daily Lead Agent: {len(results)} New Preview{'s' if len(results) != 1 else ''} Ready"
        lines: List[str] = []
        for idx, item in enumerate(results, start=1):
            draft_note = (
                f"Gmail Draft ready ({item['email']})"
                if item.get("draft_saved")
                else ("Email found, draft skipped/failed" if item.get("email") else "No public email found")
            )
            lines.append(
                f"{idx}. {item['name']} ({item['niche']})\n"
                f"   Preview: {item['preview_url']}\n"
                f"   Draft: {draft_note}\n"
                f"   Phone: {item['phone'] or 'N/A'}\n"
                f"   Facebook: {item['facebook_url'] or 'Not found'}"
            )
        body = "\n\n".join(lines)

    resp = requests.post(
        f"https://ntfy.sh/{ntfy_topic.strip()}",
        headers={"Title": title},
        data=body.encode("utf-8"),
        timeout=15,
    )
    if resp.status_code >= 400:
        print(f"Warning: ntfy notification returned HTTP {resp.status_code}: {resp.text[:200]}")
    else:
        print(f"Sent ntfy notification to topic '{ntfy_topic}'.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Run daily local SEO preview + lead outreach agent.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Search and generate previews locally without creating Gmail drafts, sending ntfy, or updating seen_leads.json.",
    )
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    load_env_fallback(base_dir)

    api_key = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    gmail_address = os.getenv("GMAIL_ADDRESS", "").strip()
    gmail_app_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    ntfy_topic = os.getenv("NTFY_TOPIC", "").strip()
    base_url = os.getenv("GITHUB_PAGES_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/")

    if not api_key:
        raise RuntimeError("GOOGLE_MAPS_API_KEY is required.")

    niches = load_json_list(base_dir / "niches.json")
    seen_path = base_dir / "seen_leads.json"
    seen_list = load_json_list(seen_path)
    seen_set = set(seen_list)

    print(f"Scanning {len(niches)} niches for up to {MAX_NEW_LEADS} unseen leads without websites...")
    targets = find_new_leads_without_websites(niches, seen_set, api_key, limit=MAX_NEW_LEADS)
    print(f"Found {len(targets)} qualifying new businesses.")

    processed_results: List[Dict[str, Any]] = []
    previews_root = base_dir / "previews"

    for place_id, niche in targets:
        details = fetch_full_place_details(place_id, api_key)
        name = details["name"]
        print(f"\nProcessing: {name} ({niche})")

        facebook_url, email = search_facebook_and_email(name, TARGET_CITY)
        print(f"  Facebook: {facebook_url or 'Not found'} | Email: {email or 'Not found'}")

        slug = slugify(name)
        preview_dir = previews_root / slug
        if preview_dir.exists() and (preview_dir / "index.html").exists():
            slug = f"{slug}-{place_id[-6:].lower()}"
            preview_dir = previews_root / slug

        preview_dir.mkdir(parents=True, exist_ok=True)
        html_content = generate_preview_html(details, niche, facebook_url)
        (preview_dir / "index.html").write_text(html_content, encoding="utf-8")

        preview_url = f"{base_url}/previews/{slug}/"
        print(f"  Preview saved: {preview_dir / 'index.html'}")
        print(f"  Live URL: {preview_url}")

        draft_saved = False
        if not args.dry_run and email and gmail_address and gmail_app_password:
            draft_saved = save_gmail_draft(
                gmail_address=gmail_address,
                gmail_app_password=gmail_app_password,
                to_email=email,
                business_name=name,
                preview_url=preview_url,
                details=details,
            )
            print(f"  Gmail Draft saved: {draft_saved}")
        elif email and args.dry_run:
            print(f"  [dry-run] Would create Gmail Draft for {email}")

        if not args.dry_run and place_id not in seen_set:
            seen_set.add(place_id)
            seen_list.append(place_id)

        processed_results.append({
            "place_id": place_id,
            "name": name,
            "niche": niche,
            "phone": details["phone"],
            "facebook_url": facebook_url,
            "email": email,
            "preview_url": preview_url,
            "draft_saved": draft_saved,
        })

    if not args.dry_run:
        save_json_list(seen_path, seen_list)
        send_ntfy_notification(ntfy_topic, processed_results)
    else:
        print("\n[dry-run] Skipped updating seen_leads.json and skipped ntfy notification.")

    return 0


if __name__ == "__main__":
    sys.exit(main())
