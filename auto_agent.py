#!/usr/bin/env python3
"""Automated daily local-business email hunter, preview site generator, Gmail draft creator, and ntfy notifier."""

import argparse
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
from urllib.parse import quote_plus, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from ddgs import DDGS
from google import genai

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PLACE_DETAILS_URL = "https://places.googleapis.com/v1/places/{place_id}"
PLACE_MEDIA_URL = "https://places.googleapis.com/v1/{photo_name}/media?maxWidthPx=1200"
DEFAULT_BASE_URL = "https://ritcheychase388-creator.github.io/site-previews"
GEMINI_MODEL = "gemini-4-hydrogen"
TARGET_CITY = "Topeka, KS"
MAX_QUALIFIED_LEADS = 3
MAX_CANDIDATES_TO_SCAN = 35

WEAK_WEBSITE_HOSTS = (
    "godaddysites.com",
    "wixsite.com",
    "weebly.com",
    "sites.google.com",
    "facebook.com",
)

EMAIL_REGEX = re.compile(r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b")
IGNORED_EMAIL_DOMAINS = (
    "example.com",
    "wixpress.com",
    "sentry.io",
    "facebook.com",
    "google.com",
    "godaddy.com",
    "squarespace.com",
    "fb.com",
    "fbcdn.net",
    "duckduckgo.com",
    "googleapis.com",
    "schema.org",
    "w3.org",
    "secureserver.net",
)
IGNORED_EMAIL_PREFIXES = ("noreply", "no-reply", "donotreply", "mailer-daemon", "postmaster")
IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")

SKIP_SCRAPE_HOSTS = (
    "facebook.com",
    "instagram.com",
    "twitter.com",
    "x.com",
    "youtube.com",
    "linkedin.com",
    "tiktok.com",
)

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

DESIGN_ARCHETYPES: List[Dict[str, Any]] = [
    {
        "id": "workshop-industrial",
        "name": "Workshop Industrial",
        "preferred_niches": ["auto repair", "concrete contractor", "towing", "garage door repair"],
        "palette": {
            "bg": "#fafaf9",
            "surface": "#ffffff",
            "ink": "#18181b",
            "muted": "#52525b",
            "accent": "#d97706",
            "accent_ink": "#ffffff",
            "hero_bg": "#18181b",
            "border": "#e4e4e7",
        },
        "fonts_url": "https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Inter:wght@400;500;600;700&display=swap",
        "heading_font": "'Bebas Neue', sans-serif",
        "body_font": "'Inter', sans-serif",
        "hero_structure": "Split-screen hero: bold left headline + live Open/Closed pill + tap-to-call CTA alongside a framed right-column photo card.",
        "section_order": "Hero -> Interactive Quick Estimate Selector -> Photo Gallery & Real Reviews -> Hours, Address & Map -> FAQ Accordion",
    },
    {
        "id": "clean-editorial",
        "name": "Clean Editorial",
        "preferred_niches": ["HVAC", "plumber", "electrician"],
        "palette": {
            "bg": "#f8fafc",
            "surface": "#ffffff",
            "ink": "#0f172a",
            "muted": "#475569",
            "accent": "#0284c7",
            "accent_ink": "#ffffff",
            "hero_bg": "#0f172a",
            "border": "#e2e8f0",
        },
        "fonts_url": "https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@600;700;800&family=DM+Sans:wght@400;500;700&display=swap",
        "heading_font": "'Plus Jakarta Sans', sans-serif",
        "body_font": "'DM Sans', sans-serif",
        "hero_structure": "Full-bleed background photo hero with dark navy gradient overlay, centered trust badge, and side-by-side Call + Directions buttons.",
        "section_order": "Hero -> Trust Snapshot & Customer Reviews -> Interactive Quick Estimate Widget -> Hours & Embedded Map -> Photo Strip & FAQ",
    },
    {
        "id": "heritage-craft",
        "name": "Heritage Craft",
        "preferred_niches": ["tree service", "landscaping", "fencing", "deck builder"],
        "palette": {
            "bg": "#fcfbf7",
            "surface": "#ffffff",
            "ink": "#1c1917",
            "muted": "#57534e",
            "accent": "#15803d",
            "accent_ink": "#ffffff",
            "hero_bg": "#14532d",
            "border": "#e7e5e4",
        },
        "fonts_url": "https://fonts.googleapis.com/css2?family=Fraunces:wght@600;700&family=Source+Sans+3:wght@400;600;700&display=swap",
        "heading_font": "'Fraunces', serif",
        "body_font": "'Source Sans 3', sans-serif",
        "hero_structure": "Asymmetric overlapping grid hero: deep forest left panel paired with an offset rounded photo collage.",
        "section_order": "Hero -> Live Hours & Neighborhood Coverage -> Quick Estimate Builder -> Reviews & Photo Showcase -> Embedded Map & FAQ",
    },
    {
        "id": "bold-utility",
        "name": "Bold Utility",
        "preferred_niches": ["roofing", "plumber", "pest control", "pressure washing"],
        "palette": {
            "bg": "#f1f5f9",
            "surface": "#ffffff",
            "ink": "#0f172a",
            "muted": "#334155",
            "accent": "#dc2626",
            "accent_ink": "#ffffff",
            "hero_bg": "#1e293b",
            "border": "#cbd5e1",
        },
        "fonts_url": "https://fonts.googleapis.com/css2?family=Oswald:wght@500;600;700&family=Work+Sans:wght@400;500;600;700&display=swap",
        "heading_font": "'Oswald', sans-serif",
        "body_font": "'Work Sans', sans-serif",
        "hero_structure": "Top live Open/Closed status strip above a compact high-contrast action hero with instant phone & estimate anchor buttons.",
        "section_order": "Status Bar + Hero -> Quick Estimate Selector -> Customer Reviews -> Photo Gallery -> Hours, Embedded Map & FAQ",
    },
    {
        "id": "modern-nordic",
        "name": "Modern Nordic",
        "preferred_niches": ["HVAC", "auto detailing", "painting"],
        "palette": {
            "bg": "#f4f7f5",
            "surface": "#ffffff",
            "ink": "#111827",
            "muted": "#4b5563",
            "accent": "#059669",
            "accent_ink": "#ffffff",
            "hero_bg": "#1e1b4b",
            "border": "#d1d5db",
        },
        "fonts_url": "https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@600;700&family=Inter:wght@400;500;600&display=swap",
        "heading_font": "'Space Grotesk', sans-serif",
        "body_font": "'Inter', sans-serif",
        "hero_structure": "Editorial hero with clean typography above a responsive bento-style photo & map showcase.",
        "section_order": "Hero -> Bento Photo & Map Grid -> Interactive Service Estimate -> Real Google Reviews -> Hours & FAQ Accordion",
    },
    {
        "id": "neighborhood-warm",
        "name": "Neighborhood Warm",
        "preferred_niches": ["handyman", "landscaping", "roofing", "concrete contractor"],
        "palette": {
            "bg": "#fffbeb",
            "surface": "#ffffff",
            "ink": "#292524",
            "muted": "#57534e",
            "accent": "#b45309",
            "accent_ink": "#ffffff",
            "hero_bg": "#292524",
            "border": "#fde68a",
        },
        "fonts_url": "https://fonts.googleapis.com/css2?family=Merriweather:wght@700&family=Nunito+Sans:wght@400;600;700&display=swap",
        "heading_font": "'Merriweather', serif",
        "body_font": "'Nunito Sans', sans-serif",
        "hero_structure": "Left-aligned warm espresso banner paired with a side live Hours & Open/Closed card right inside the top section.",
        "section_order": "Hero + Live Hours Card -> Interactive Estimate Selector -> Photo Gallery & Google Reviews -> FAQ -> Embedded Map",
    },
]

TRADE_SERVICES: Dict[str, List[str]] = {
    "auto repair": ["Brake Inspection", "Oil & Filter Change", "Check Engine Diagnostics", "A/C & Heating Repair", "Suspension & Alignment"],
    "hvac": ["AC Tune-Up", "Furnace Repair", "No-Cool / No-Heat Emergency", "Thermostat Replacement", "Full System Quote"],
    "roofing": ["Storm Damage Inspection", "Roof Leak Repair", "Shingle Replacement", "Gutter & Flashing Check", "Full Roof Replacement"],
    "plumber": ["Drain Cleaning", "Water Heater Repair", "Leak Detection", "Pipe & Faucet Repair", "Sewer Line Inspection"],
    "tree service": ["Tree Trimming & Pruning", "Tree Removal", "Stump Grinding", "Storm Cleanup", "Lot Clearing"],
    "concrete contractor": ["Driveway Pour / Repair", "Patio or Walkway", "Garage Slab", "Foundation Repair", "Concrete Resurfacing"],
    "landscaping": ["Lawn Maintenance", "Mulch & Bed Cleanup", "Sod & Seeding", "Retaining Wall / Pavers", "Seasonal Yard Cleanup"],
    "electrician": ["Panel Upgrade", "Outlet & Switch Repair", "Lighting Installation", "Troubleshooting", "EV Charger Install"],
    "fencing": ["Wood Privacy Fence", "Chain Link Fence", "Vinyl / Aluminum Fence", "Gate Repair", "Storm Fence Repair"],
    "painting": ["Interior Painting", "Exterior Painting", "Cabinet Refinishing", "Drywall Patch & Paint", "Deck Staining"],
    "pressure washing": ["Driveway & Sidewalk Wash", "House Soft Wash", "Deck & Fence Cleaning", "Gutter Brightening", "Commercial Flatwork"],
    "towing": ["Local Emergency Tow", "Jump Start / Battery", "Lockout Service", "Tire Change", "Winch-Out"],
    "auto detailing": ["Full Interior & Exterior Detail", "Interior Deep Clean", "Paint Correction", "Ceramic Coating", "Headlight Restoration"],
    "handyman": ["Drywall & Trim Repair", "Door & Window Fix", "Fixture Mounting", "Minor Plumbing / Electrical", "Honey-Do List"],
    "deck builder": ["New Wood Deck", "Composite Deck Build", "Deck Repair & Boards", "Railing & Stairs", "Covered Porch"],
    "pest control": ["General Pest Barrier", "Termite Inspection", "Rodent Exclusion", "Ant / Spider Treatment", "Wasp & Hornet Removal"],
    "garage door repair": ["Broken Spring Replacement", "Opener Repair / Install", "Off-Track Door Fix", "New Garage Door Quote", "Panel & Seal Repair"],
}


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


def load_json_list(path: Path) -> List[Any]:
    """Load a JSON list from disk."""
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {path}")
    return data


def save_json(path: Path, data: Any) -> None:
    """Write JSON cleanly with indentation."""
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def is_qualifying_website(website_url: str) -> bool:
    """Return True if website is missing or uses a weak/outdated/non-HTTPS URL."""
    url = (website_url or "").strip()
    if not url:
        return True
    lower = url.lower()
    if lower.startswith("http://"):
        return True
    parsed = urlparse(lower)
    host = parsed.netloc or lower
    return any(weak in host for weak in WEAK_WEBSITE_HOSTS)


def find_candidates(
    niches: List[str],
    excluded_ids: Set[str],
    api_key: str,
    max_candidates: int = MAX_CANDIDATES_TO_SCAN,
) -> List[Dict[str, str]]:
    """Collect up to `max_candidates` unseen businesses with missing or weak websites."""
    candidates: List[Dict[str, str]] = []
    queued_ids: Set[str] = set()

    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": (
            "places.id,places.displayName,places.formattedAddress,"
            "places.nationalPhoneNumber,places.websiteUri"
        ),
    }

    for niche in niches:
        if len(candidates) >= max_candidates:
            break

        payload = {"textQuery": f"{niche} in {TARGET_CITY}", "pageSize": 20}
        try:
            resp = requests.post(PLACES_SEARCH_URL, headers=headers, json=payload, timeout=20)
        except requests.RequestException as exc:
            print(f"Warning: Places search error for '{niche}': {exc}")
            continue

        if resp.status_code != 200:
            print(f"Warning: Places search failed for '{niche}' ({resp.status_code}): {resp.text[:200]}")
            continue

        for place in resp.json().get("places") or []:
            place_id = (place.get("id") or "").strip()
            if not place_id or place_id in excluded_ids or place_id in queued_ids:
                continue

            website_url = (place.get("websiteUri") or "").strip()
            if not is_qualifying_website(website_url):
                continue

            queued_ids.add(place_id)
            candidates.append({
                "place_id": place_id,
                "niche": niche,
                "name": ((place.get("displayName") or {}).get("text") or "Local Business").strip(),
                "address": (place.get("formattedAddress") or TARGET_CITY).strip(),
                "phone": (place.get("nationalPhoneNumber") or "").strip(),
                "website_url": website_url,
            })
            if len(candidates) >= max_candidates:
                break

    return candidates


def fetch_full_place_details(place_id: str, api_key: str) -> Dict[str, Any]:
    """Fetch complete Google Places (New) details including photos for a Place ID."""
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
        "photos",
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
    address = data.get("formattedAddress") or TARGET_CITY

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

    photo_names = [
        p["name"]
        for p in (data.get("photos") or [])[:3]
        if isinstance(p, dict) and p.get("name")
    ]

    map_embed_url = (
        f"https://maps.google.com/maps?q={quote_plus(address)}"
        "&t=&z=15&ie=UTF8&iwloc=&output=embed"
    )

    return {
        "place_id": place_id,
        "name": name,
        "address": address,
        "phone": phone,
        "tel_href": f"tel:{tel_digits}" if tel_digits else "",
        "hours": hours,
        "rating": data.get("rating"),
        "review_count": int(data.get("userRatingCount") or 0),
        "reviews": parsed_reviews[:4],
        "category": category,
        "maps_url": data.get("googleMapsUri") or "",
        "map_embed_url": map_embed_url,
        "photo_names": photo_names,
    }


def download_place_photos(photo_names: List[str], preview_dir: Path, api_key: str) -> List[str]:
    """Download up to 3 Google Places photos locally so no API key appears in public HTML."""
    preview_dir.mkdir(parents=True, exist_ok=True)
    saved_files: List[str] = []

    for idx, photo_name in enumerate(photo_names[:3], start=1):
        media_url = PLACE_MEDIA_URL.format(photo_name=photo_name.lstrip("/"))
        try:
            resp = requests.get(
                media_url,
                headers={"X-Goog-Api-Key": api_key},
                allow_redirects=True,
                timeout=20,
            )
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if resp.status_code == 200 and len(resp.content) > 1000 and (
                "image/" in content_type or not content_type
            ):
                filename = f"photo{idx}.jpg"
                (preview_dir / filename).write_bytes(resp.content)
                saved_files.append(filename)
        except requests.RequestException as exc:
            print(f"    Photo download skipped ({photo_name}): {exc}")

    return saved_files


def _extract_valid_emails(text: str) -> List[str]:
    """Extract plausible public business email addresses while filtering system/fake ones."""
    found: List[str] = []
    for candidate in EMAIL_REGEX.findall(text or ""):
        email = candidate.strip().lower()
        if email.endswith(IGNORED_EMAIL_EXTENSIONS):
            continue
        local_part, _, domain = email.partition("@")
        if any(local_part.startswith(prefix) for prefix in IGNORED_EMAIL_PREFIXES):
            continue
        if any(bad in domain for bad in IGNORED_EMAIL_DOMAINS):
            continue
        if email not in found:
            found.append(email)
    return found


def _is_facebook_business_url(url: str) -> bool:
    """Filter out generic Facebook utility paths in favor of business pages."""
    parsed = urlparse((url or "").lower())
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


def _extract_emails_and_fb_from_html(html_text: str) -> Tuple[Optional[str], Optional[str]]:
    """Extract first valid email (mailto: or visible text) and Facebook URL from HTML."""
    soup = BeautifulSoup(html_text, "html.parser")
    found_email: Optional[str] = None
    facebook_url: Optional[str] = None

    for anchor in soup.select("a[href]"):
        href = (anchor.get("href") or "").strip()
        lower_href = href.lower()
        if lower_href.startswith("mailto:") and not found_email:
            raw_addr = href.split(":", 1)[1].split("?", 1)[0].strip()
            valid = _extract_valid_emails(raw_addr)
            if valid:
                found_email = valid[0]
        elif _is_facebook_business_url(href) and not facebook_url:
            facebook_url = href.split("?")[0] if "/p/" not in href else href

    if not found_email:
        visible_emails = _extract_valid_emails(soup.get_text(" ", strip=True))
        if visible_emails:
            found_email = visible_emails[0]

    if not found_email:
        raw_emails = _extract_valid_emails(html_text)
        if raw_emails:
            found_email = raw_emails[0]

    return found_email, facebook_url


def _scrape_url_for_email(url: str) -> Tuple[Optional[str], Optional[str]]:
    """Fetch a single URL safely and extract any valid email or Facebook link."""
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            timeout=10,
            allow_redirects=True,
        )
        if resp.status_code == 200 and resp.text:
            return _extract_emails_and_fb_from_html(resp.text)
    except requests.RequestException:
        pass
    return None, None


def find_business_email(
    business_name: str,
    website_url: str = "",
    city: str = TARGET_CITY,
) -> Tuple[Optional[str], Optional[str]]:
    """Find a valid email (and optional Facebook URL) via weak website scraping + DDGS search."""
    found_email: Optional[str] = None
    facebook_url: Optional[str] = None

    clean_site = (website_url or "").strip()
    if clean_site and "facebook.com" in clean_site.lower():
        facebook_url = clean_site

    # Step 1: Scrape weak website homepage + /contact + /about (if not Facebook)
    if clean_site and "facebook.com" not in clean_site.lower():
        parsed = urlparse(clean_site)
        root_url = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else clean_site
        pages_to_check = [clean_site]
        for path in ("/contact", "/contact-us", "/about"):
            candidate_url = urljoin(root_url + "/", path.lstrip("/"))
            if candidate_url not in pages_to_check:
                pages_to_check.append(candidate_url)

        for page_url in pages_to_check:
            email, fb = _scrape_url_for_email(page_url)
            if fb and not facebook_url:
                facebook_url = fb
            if email:
                found_email = email
                return found_email, facebook_url

    # Step 2: Run up to 2 targeted DDGS queries with a 2-second pause between them
    queries = [
        f'"{business_name}" "Topeka" "@gmail.com" OR "@yahoo.com" OR "email"',
        f'"{business_name}" "{city}" contact',
    ]
    directory_urls: List[str] = []

    for idx, query in enumerate(queries):
        if idx > 0:
            time.sleep(2)
        try:
            results = DDGS().text(query, backend="auto", max_results=6) or []
        except Exception as exc:
            print(f"    DDGS search error for {business_name}: {exc}")
            continue

        for item in results:
            title = str(item.get("title") or "")
            body = str(item.get("body") or "")
            href = str(item.get("href") or "").strip()

            if _is_facebook_business_url(href) and not facebook_url:
                facebook_url = href.split("?")[0] if "/p/" not in href else href

            snippet_emails = _extract_valid_emails(f"{title} {body} {href}")
            if snippet_emails:
                found_email = snippet_emails[0]
                return found_email, facebook_url

            if href:
                host = urlparse(href.lower()).netloc
                if host and not any(skip in host for skip in SKIP_SCRAPE_HOSTS):
                    if href not in directory_urls:
                        directory_urls.append(href)

    # Step 3: Check up to 2 non-Facebook directory/profile URLs returned by DDGS
    for url in directory_urls[:2]:
        email, fb = _scrape_url_for_email(url)
        if fb and not facebook_url:
            facebook_url = fb
        if email:
            found_email = email
            return found_email, facebook_url

    return None, facebook_url


def choose_archetype(niche: str, used_archetypes: Set[str]) -> Dict[str, Any]:
    """Pick a niche-appropriate design archetype while rotating so consecutive sites differ."""
    niche_lower = (niche or "").strip().lower()
    available = [a for a in DESIGN_ARCHETYPES if a["id"] not in used_archetypes]
    if not available:
        used_archetypes.clear()
        available = list(DESIGN_ARCHETYPES)

    for archetype in available:
        if any(pref.lower() == niche_lower for pref in archetype["preferred_niches"]):
            used_archetypes.add(archetype["id"])
            return archetype

    chosen = available[0]
    used_archetypes.add(chosen["id"])
    return chosen


def get_trade_services(niche: str) -> List[str]:
    """Return trade-specific quick-estimate service options for the niche."""
    key = (niche or "").strip().lower()
    if key in TRADE_SERVICES:
        return TRADE_SERVICES[key]
    return [
        f"{niche.title()} Inspection",
        f"Standard {niche.title()} Service",
        "Repair / Troubleshooting",
        "Free Estimate / Quote",
    ]


def _strip_code_fences(raw_text: str) -> str:
    """Remove optional ```html ... ``` wrappers from model output."""
    cleaned = (raw_text or "").strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:html)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _is_valid_generated_html(html_doc: str, photo_files: List[str]) -> bool:
    """Verify the generated output is a complete HTML document referencing saved local assets."""
    lower = html_doc.lower()
    if "<!doctype html" not in lower or "</html>" not in lower or len(html_doc) < 1800:
        return False
    if photo_files and photo_files[0] not in html_doc:
        return False
    return True


def generate_site_with_gemini(
    details: Dict[str, Any],
    niche: str,
    facebook_url: Optional[str],
    email: Optional[str],
    photo_files: List[str],
    archetype: Dict[str, Any],
    gemini_api_key: str,
) -> Optional[str]:
    """Use google-genai SDK with gemini-4-hydrogen to craft a bespoke single-file website."""
    if not gemini_api_key:
        return None

    business_payload = {
        "name": details["name"],
        "niche": niche,
        "category": details["category"],
        "address": details["address"],
        "phone": details["phone"],
        "tel_href": details["tel_href"],
        "rating": details["rating"],
        "review_count": details["review_count"],
        "hours": details["hours"],
        "reviews": details["reviews"],
        "facebook_url": facebook_url,
        "email": email,
        "photo_files": photo_files,
        "map_embed_url": details["map_embed_url"],
        "google_maps_url": details["maps_url"],
        "suggested_trade_services": get_trade_services(niche),
    }

    photo_instructions = (
        f"Use these exact relative image filenames in <img> tags inside the hero and photo gallery: "
        f"{json.dumps(photo_files)}. Use object-fit: cover and responsive sizing so images never distort or overflow."
        if photo_files
        else "No Google photos were available for this business. Do NOT emit any <img> tags; use clean styled CSS cards and inline SVG accents instead."
    )

    prompt = f"""You are a senior front-end web designer building a realistic, local-business preview website.
Output ONLY a complete, self-contained HTML5 document (starting with <!DOCTYPE html> and ending with </html>), with no markdown fences and no explanation.

BUSINESS FACTS (use ONLY these verified facts; do NOT invent fake testimonials, fake prices, fake certifications, or fake addresses):
{json.dumps(business_payload, indent=2)}

CHOSEN DESIGN ARCHETYPE (follow this visual identity strictly so this site looks distinct):
- Archetype: {archetype["name"]}
- Color Palette: {json.dumps(archetype["palette"])}
- Google Fonts stylesheet: {archetype["fonts_url"]}
- Heading font: {archetype["heading_font"]} | Body font: {archetype["body_font"]}
- Hero structure: {archetype["hero_structure"]}
- Section flow: {archetype["section_order"]}

MANDATORY REQUIREMENTS:
1. Natural, plain-spoken local-business copy grounded strictly in their name, Topeka KS location, niche, hours, and real Google reviews. NEVER use AI buzzwords such as "elevate", "unleash", "premier solutions", "cutting-edge", "synergy", "bespoke", or "world-class".
2. {photo_instructions}
3. Include a responsive Google Maps <iframe> using the exact `map_embed_url` provided above (with loading="lazy" and title="Business Location Map").
4. Build a working vanilla JavaScript **Quick Estimate / Service Selector** widget tailored to `{niche}` using `suggested_trade_services`: let the visitor toggle 1 or more services, pick urgency/timing (e.g. Today / This Week / Flexible) and enter a short note, then dynamically display a clean summary with a pre-filled `tel:` call button (and pre-filled `mailto:` link if `email` is non-null, or copy-to-clipboard button).
5. Build a live vanilla JavaScript **Open / Closed** status indicator that parses the real `hours` array (`weekdayDescriptions`) in `America/Chicago` time (handling "Open 24 hours", "Closed", and "HH:MM AM – HH:MM PM" ranges accurately).
6. Include a clickable **FAQ accordion** (3–4 practical questions specific to `{niche}` customers in Topeka, KS) powered by vanilla JavaScript.
7. Include a sticky mobile `tel:` call bar fixed to the bottom on mobile screens (< 740px), and ensure zero horizontal overflow on a 390px mobile viewport (`box-sizing: border-box`, `max-width: 100%`, `overflow-x: hidden`).
"""

    client = genai.Client(api_key=gemini_api_key)
    for attempt in range(1, 4):
        try:
            response = client.models.generate_content(
                model=GEMINI_MODEL,
                contents=prompt,
            )
            raw_html = _strip_code_fences(response.text or "")
            if _is_valid_generated_html(raw_html, photo_files):
                return raw_html
            print(f"    Warning: Gemini output failed HTML validation for {details['name']}; using fallback template.")
            return None
        except Exception as exc:
            err_msg = str(exc)
            is_transient = any(code in err_msg for code in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED"))
            if is_transient and attempt < 3:
                wait_s = attempt * 6
                print(f"    Gemini temporary busy (attempt {attempt}/3); retrying in {wait_s}s...")
                time.sleep(wait_s)
                continue
            print(f"    Warning: Gemini generation failed for {details['name']} ({exc}); using fallback template.")
            return None
    return None


def generate_fallback_preview_html(
    details: Dict[str, Any],
    niche: str,
    facebook_url: Optional[str],
    email: Optional[str],
    photo_files: List[str],
    archetype: Dict[str, Any],
) -> str:
    """Resilient archetype-aware fallback HTML generator if Gemini API fails."""
    p = archetype["palette"]
    name = html.escape(details["name"])
    category = html.escape(details["category"])
    niche_title = html.escape(niche.title())
    address = html.escape(details["address"])
    phone = html.escape(details["phone"] or "Call for availability")
    tel_href = html.escape(details["tel_href"])
    maps_url = html.escape(details["maps_url"])
    map_embed_url = html.escape(details["map_embed_url"])
    email_safe = html.escape(email or "")

    rating = details["rating"]
    review_count = details["review_count"]
    if rating is not None:
        rating_badge = f"{rating:.1f} ★ · {review_count} Google Reviews"
    elif review_count > 0:
        rating_badge = f"{review_count} Google Reviews"
    else:
        rating_badge = "Local Service in Topeka, KS"

    services = get_trade_services(niche)
    service_buttons = "\n".join(
        f'<button type="button" class="svc-chip" data-service="{html.escape(svc)}">{html.escape(svc)}</button>'
        for svc in services
    )

    if photo_files:
        hero_media = (
            f'<div class="hero-photo"><img src="{html.escape(photo_files[0])}" '
            f'alt="{name} in Topeka, KS" /></div>'
        )
        gallery_cards = "\n".join(
            f'<figure class="gallery-item"><img src="{html.escape(fname)}" alt="{name} photo {idx}" /></figure>'
            for idx, fname in enumerate(photo_files, start=1)
        )
        gallery_section = f'<section class="card"><h2>Photos</h2><div class="gallery-grid">{gallery_cards}</div></section>'
    else:
        hero_media = ""
        gallery_section = ""

    if details["hours"]:
        hours_items = "\n".join(
            f'<li><span>{html.escape(line.split(":", 1)[0])}</span>'
            f'<strong>{html.escape(line.split(":", 1)[1].strip() if ":" in line else line)}</strong></li>'
            for line in details["hours"]
        )
    else:
        hours_items = "<li><span>Hours</span><strong>Call to confirm today's hours</strong></li>"

    if details["reviews"]:
        review_cards = "\n".join(
            '<article class="review-card">'
            f'<div class="review-head"><strong>{html.escape(rev["author"])}</strong>'
            f'<span class="stars">{"★" * int(round(rev["rating"] or 5))}</span></div>'
            f'<p class="review-text">"{html.escape(rev["text"])}"</p>'
            + (f'<div class="review-date">{html.escape(rev["relative_time"])}</div>' if rev["relative_time"] else "")
            + "</article>"
            for rev in details["reviews"]
        )
    else:
        review_cards = (
            '<article class="review-card"><p class="review-text">'
            f"Call {name} directly for local {niche_title.lower()} availability in Topeka, KS.</p></article>"
        )

    faqs = [
        (f"How fast can I schedule {niche.lower()} service in Topeka?", f"Call {details['phone'] or 'our team'} directly for current same-day or next-day openings in Topeka and surrounding Shawnee County."),
        ("Do you provide upfront estimates before starting work?", "Yes — select the service you need in our Quick Estimate tool above and call us so we can walk through pricing options with you."),
        ("Where are you located and what are your hours?", f"We are located at {details['address']}. See our live Open/Closed status and full weekly hours on this page."),
    ]
    faq_html = "\n".join(
        '<div class="faq-item">'
        f'<button type="button" class="faq-q" aria-expanded="false"><span>{html.escape(q)}</span><span>+</span></button>'
        f'<div class="faq-a">{html.escape(a)}</div>'
        "</div>"
        for q, a in faqs
    )

    hours_json = json.dumps(details["hours"])
    fb_line = (
        f'<p class="meta"><strong>Facebook:</strong> <a href="{html.escape(facebook_url)}" target="_blank" rel="noopener">Visit Page</a></p>'
        if facebook_url
        else ""
    )

    arch_id = archetype["id"]
    is_fullbleed = arch_id in ("clean-editorial", "bold-utility") and bool(photo_files)
    is_centered = arch_id == "modern-nordic"
    hero_bg_css = (
        f"linear-gradient(rgba(15,23,42,0.72), rgba(15,23,42,0.82)), url('{html.escape(photo_files[0])}') center/cover no-repeat"
        if is_fullbleed
        else "var(--hero-bg)"
    )

    estimate_section = f"""    <section class="card" id="estimate">
      <h2>Quick Estimate &amp; Service Selector</h2>
      <div class="chip-wrap" id="serviceChips">{service_buttons}</div>
      <div class="est-controls">
        <select id="timingSelect" aria-label="Preferred timing">
          <option value="Today / Urgent">Timing: Today / Urgent</option>
          <option value="This Week">Timing: This Week</option>
          <option value="Flexible / Just Checking Price">Timing: Flexible / Quote Only</option>
        </select>
        <input id="noteInput" type="text" placeholder="Optional note (e.g. vehicle, issue, or neighborhood)" />
      </div>
      <div class="est-summary" id="estimateSummary">Select a service above to build a quick request summary.</div>
      <div class="cta-row">
        {f'<a class="btn btn-primary" href="{tel_href}">Call with Request: {phone}</a>' if tel_href else ''}
        {f'<a class="btn btn-secondary" style="color:var(--ink);border-color:var(--border);" id="emailSummaryLink" href="mailto:{email_safe}">Email Summary</a>' if email_safe else '<button type="button" class="btn btn-secondary" style="color:var(--ink);border-color:var(--border);" id="copySummaryBtn">Copy Summary</button>'}
      </div>
    </section>"""

    hours_map_section = f"""    <div class="two-col">
      <section class="card">
        <h2>Hours &amp; Contact</h2>
        <ul class="hours-list">{hours_items}</ul>
        <p class="meta"><strong>Address:</strong> {address}</p>
        <p class="meta"><strong>Phone:</strong> {f'<a href="{tel_href}">{phone}</a>' if tel_href else phone}</p>
        {fb_line}
      </section>
      <section class="card map-wrap">
        <h2>Find Us in Topeka</h2>
        <iframe src="{map_embed_url}" loading="lazy" title="Business Location Map"></iframe>
      </section>
    </div>"""

    reviews_section = f"""    <section class="card">
      <h2>Customer Reviews</h2>
      <div class="reviews-grid">{review_cards}</div>
    </section>"""

    faq_section = f"""    <section class="card">
      <h2>Common Questions</h2>
      {faq_html}
    </section>"""

    if arch_id in ("clean-editorial", "heritage-craft"):
        main_sections = "\n".join([reviews_section, estimate_section, gallery_section, hours_map_section, faq_section])
    elif arch_id in ("modern-nordic", "neighborhood-warm"):
        main_sections = "\n".join([hours_map_section, gallery_section, estimate_section, reviews_section, faq_section])
    else:
        main_sections = "\n".join([estimate_section, gallery_section, reviews_section, hours_map_section, faq_section])

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{name} | {niche_title} in Topeka, KS</title>
  <link rel="preconnect" href="https://fonts.googleapis.com" />
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin />
  <link href="{html.escape(archetype["fonts_url"])}" rel="stylesheet" />
  <style>
    :root {{
      --bg: {p["bg"]};
      --surface: {p["surface"]};
      --ink: {p["ink"]};
      --muted: {p["muted"]};
      --accent: {p["accent"]};
      --accent-ink: {p["accent_ink"]};
      --hero-bg: {p["hero_bg"]};
      --border: {p["border"]};
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    html, body {{ overflow-x: hidden; }}
    body {{
      font-family: {archetype["body_font"]};
      background: var(--bg);
      color: var(--ink);
      line-height: 1.55;
      padding-bottom: 78px;
    }}
    h1, h2, h3 {{ font-family: {archetype["heading_font"]}; line-height: 1.15; }}
    .container {{ width: 100%; max-width: 980px; margin: 0 auto; padding: 0 18px; }}
    .hero {{ background: {hero_bg_css}; color: #ffffff; padding: {"54px 0" if is_fullbleed else "36px 0"}; text-align: {"center" if is_centered else "left"}; }}
    .hero-grid {{ display: grid; grid-template-columns: 1fr; gap: 22px; align-items: center; }}
    @media (min-width: 740px) {{
      .hero-grid {{ grid-template-columns: {"1.15fr 0.85fr" if (photo_files and not is_fullbleed and not is_centered) else "1fr"}; }}
    }}
    .badges {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; justify-content: {"center" if is_centered else "flex-start"}; }}
    .pill {{
      display: inline-flex; align-items: center; gap: 6px;
      padding: 5px 12px; border-radius: 999px; font-size: 13px; font-weight: 600;
      background: rgba(255,255,255,0.14); border: 1px solid rgba(255,255,255,0.24);
    }}
    .status-dot {{ width: 8px; height: 8px; border-radius: 50%; background: #94a3b8; }}
    .status-dot.open {{ background: #22c55e; }}
    .status-dot.closed {{ background: #ef4444; }}
    h1 {{ font-size: clamp(1.9rem, 4.5vw, 2.8rem); margin-bottom: 10px; }}
    .sub {{ color: #e2e8f0; margin-bottom: 20px; font-size: 1rem; }}
    .cta-row {{ display: flex; flex-wrap: wrap; gap: 10px; justify-content: {"center" if is_centered else "flex-start"}; }}
    .btn {{
      display: inline-flex; align-items: center; justify-content: center;
      padding: 12px 18px; border-radius: 10px; font-weight: 700; text-decoration: none;
      border: none; cursor: pointer; font-size: 15px;
    }}
    .btn-primary {{ background: var(--accent); color: var(--accent-ink); }}
    .btn-secondary {{ background: rgba(255,255,255,0.14); color: #ffffff; border: 1px solid rgba(255,255,255,0.3); }}
    .hero-photo img {{
      width: 100%; height: 240px; object-fit: cover; border-radius: 14px; display: block;
      border: 2px solid rgba(255,255,255,0.2);
    }}
    main {{ padding: 26px 0; display: grid; gap: 20px; }}
    .two-col {{ display: grid; grid-template-columns: 1fr; gap: 20px; }}
    @media (min-width: 740px) {{ .two-col {{ grid-template-columns: 1fr 1fr; }} }}
    .card {{
      background: var(--surface); border: 1px solid var(--border);
      border-radius: 14px; padding: 20px;
    }}
    .card h2 {{ font-size: 1.35rem; margin-bottom: 12px; }}
    .chip-wrap {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }}
    .svc-chip {{
      padding: 8px 12px; border-radius: 999px; border: 1px solid var(--border);
      background: var(--bg); color: var(--ink); font-weight: 600; font-size: 13.5px; cursor: pointer;
    }}
    .svc-chip.active {{ background: var(--accent); color: var(--accent-ink); border-color: var(--accent); }}
    .est-controls {{ display: grid; gap: 10px; margin-bottom: 12px; }}
    .est-controls select, .est-controls input {{
      width: 100%; padding: 10px 12px; border-radius: 8px; border: 1px solid var(--border);
      font-family: inherit; font-size: 14px;
    }}
    .est-summary {{
      background: var(--bg); border: 1px solid var(--border); border-radius: 10px;
      padding: 12px; font-size: 14px; color: var(--muted); margin-bottom: 12px;
    }}
    .gallery-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }}
    .gallery-item img {{ width: 100%; height: 170px; object-fit: cover; border-radius: 10px; display: block; }}
    .hours-list {{ list-style: none; display: grid; gap: 7px; font-size: 14px; margin-bottom: 12px; }}
    .hours-list li {{ display: flex; justify-content: space-between; gap: 12px; border-bottom: 1px solid #f1f5f9; padding-bottom: 5px; }}
    .meta {{ font-size: 14px; color: var(--muted); margin-top: 6px; }}
    .meta a {{ color: var(--accent); font-weight: 600; text-decoration: none; }}
    .map-wrap iframe {{ width: 100%; height: 240px; border: 0; border-radius: 10px; display: block; }}
    .reviews-grid {{ display: grid; gap: 12px; }}
    .review-card {{ background: var(--bg); border: 1px solid var(--border); border-radius: 10px; padding: 14px; }}
    .review-head {{ display: flex; justify-content: space-between; margin-bottom: 6px; font-size: 14px; }}
    .stars {{ color: #f59e0b; }}
    .review-text {{ font-size: 14px; color: var(--muted); }}
    .review-date {{ font-size: 12px; color: var(--muted); margin-top: 6px; }}
    .faq-item {{ border-bottom: 1px solid var(--border); }}
    .faq-item:last-child {{ border-bottom: none; }}
    .faq-q {{
      width: 100%; text-align: left; background: none; border: none; padding: 12px 0;
      display: flex; justify-content: space-between; gap: 10px; font-weight: 700;
      font-size: 15px; color: var(--ink); cursor: pointer; font-family: inherit;
    }}
    .faq-a {{ display: none; padding-bottom: 12px; font-size: 14px; color: var(--muted); }}
    .faq-item.open .faq-a {{ display: block; }}
    footer {{ text-align: center; padding: 18px; color: var(--muted); font-size: 13px; }}
    .sticky-bar {{
      position: fixed; left: 0; right: 0; bottom: 0; background: var(--hero-bg);
      padding: 10px 16px; display: flex; justify-content: center; z-index: 50;
    }}
    .sticky-bar a {{
      width: 100%; max-width: 460px; text-align: center; background: var(--accent);
      color: var(--accent-ink); padding: 12px; border-radius: 10px; font-weight: 800; text-decoration: none;
    }}
    @media (min-width: 740px) {{ .sticky-bar {{ display: none; }} body {{ padding-bottom: 16px; }} }}
  </style>
</head>
<body>
  <header class="hero">
    <div class="container hero-grid">
      <div>
        <div class="badges">
          <span class="pill">{html.escape(rating_badge)}</span>
          <span class="pill"><span class="status-dot" id="statusDot"></span><span id="statusText">Checking hours...</span></span>
        </div>
        <h1>{name}</h1>
        <p class="sub">{category} in Topeka, KS. Straightforward local service when you need help fast.</p>
        <div class="cta-row">
          {f'<a class="btn btn-primary" href="{tel_href}">Call {phone}</a>' if tel_href else ''}
          {f'<a class="btn btn-secondary" href="{maps_url}" target="_blank" rel="noopener">Get Directions</a>' if maps_url else ''}
        </div>
      </div>
      {"" if is_fullbleed else hero_media}
    </div>
  </header>

  <main class="container">
    {main_sections}
  </main>

  <footer>Preview site prepared for {name} · Topeka, KS</footer>
  {f'<div class="sticky-bar"><a href="{tel_href}">Tap to Call {phone}</a></div>' if tel_href else ''}

  <script>
    (function() {{
      const hoursData = {hours_json};
      const dot = document.getElementById('statusDot');
      const txt = document.getElementById('statusText');
      function toMins(t) {{
        const m = t.trim().match(/(\\d{{1,2}}):(\\d{{2}})\\s*(AM|PM)/i);
        if (!m) return null;
        let h = parseInt(m[1], 10) % 12;
        if (m[3].toUpperCase() === 'PM') h += 12;
        return h * 60 + parseInt(m[2], 10);
      }}
      function checkOpen() {{
        if (!hoursData || !hoursData.length) {{ txt.textContent = 'Call for hours'; return; }}
        const now = new Date(new Date().toLocaleString('en-US', {{ timeZone: 'America/Chicago' }}));
        const dayName = ['Sunday','Monday','Tuesday','Wednesday','Thursday','Friday','Saturday'][now.getDay()];
        const line = hoursData.find(l => l.startsWith(dayName));
        if (!line) {{ txt.textContent = 'Call for hours'; return; }}
        const val = line.split(':').slice(1).join(':').trim();
        if (/open 24 hours/i.test(val)) {{ dot.classList.add('open'); txt.textContent = 'Open 24 hours'; return; }}
        if (/closed/i.test(val)) {{ dot.classList.add('closed'); txt.textContent = 'Closed now'; return; }}
        const parts = val.split(/[–-]/);
        if (parts.length === 2) {{
          const s = toMins(parts[0]), e = toMins(parts[1]), cur = now.getHours() * 60 + now.getMinutes();
          if (s !== null && e !== null) {{
            const isOpen = e >= s ? (cur >= s && cur <= e) : (cur >= s || cur <= e);
            dot.classList.add(isOpen ? 'open' : 'closed');
            txt.textContent = isOpen ? ('Open now · ' + val) : ('Closed now · ' + val);
            return;
          }}
        }}
        txt.textContent = val;
      }}
      checkOpen();

      const selected = new Set();
      const chips = document.querySelectorAll('.svc-chip');
      const timing = document.getElementById('timingSelect');
      const note = document.getElementById('noteInput');
      const summary = document.getElementById('estimateSummary');
      const emailLink = document.getElementById('emailSummaryLink');
      const copyBtn = document.getElementById('copySummaryBtn');

      function updateSummary() {{
        const list = selected.size ? Array.from(selected).join(', ') : 'General inquiry';
        const msg = 'Services: ' + list + ' | ' + timing.value + (note.value ? ' | Note: ' + note.value : '');
        summary.textContent = msg;
        if (emailLink) {{
          emailLink.href = 'mailto:{email_safe}?subject=' + encodeURIComponent('Estimate request for {name}') + '&body=' + encodeURIComponent(msg);
        }}
      }}
      chips.forEach(c => c.addEventListener('click', () => {{
        const s = c.dataset.service;
        if (selected.has(s)) {{ selected.delete(s); c.classList.remove('active'); }}
        else {{ selected.add(s); c.classList.add('active'); }}
        updateSummary();
      }}));
      timing.addEventListener('change', updateSummary);
      note.addEventListener('input', updateSummary);
      if (copyBtn) {{
        copyBtn.addEventListener('click', () => {{
          if (navigator.clipboard) navigator.clipboard.writeText(summary.textContent);
          copyBtn.textContent = 'Copied!';
          setTimeout(() => copyBtn.textContent = 'Copy Summary', 1500);
        }});
      }}

      document.querySelectorAll('.faq-q').forEach(btn => {{
        btn.addEventListener('click', () => {{
          const item = btn.parentElement;
          const open = item.classList.toggle('open');
          btn.setAttribute('aria-expanded', open ? 'true' : 'false');
          btn.lastElementChild.textContent = open ? '−' : '+';
        }});
      }});
    }})();
  </script>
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
    existing_website_url: str = "",
) -> bool:
    """Save a ready-to-send draft directly into [Gmail]/Drafts via IMAP."""
    msg = EmailMessage()
    msg["From"] = gmail_address
    msg["To"] = to_email
    msg["Subject"] = f"[EDIT SUBJECT] Quick website preview for {business_name}"

    if details.get("rating") is not None:
        rating_line = (
            f"I noticed your {details['rating']:.1f}-star reputation on Google "
            f"({details['review_count']} reviews) in Topeka, KS, "
        )
    else:
        rating_line = f"I came across {business_name} on Google Maps in Topeka, KS, "

    site_note = (
        "and saw that your Google listing could use a modern, mobile-friendly site update."
        if existing_website_url
        else "and saw that your listing doesn't have a website linked yet."
    )

    body = (
        f"Hi {business_name} team,\n\n"
        f"{rating_line}{site_note}\n\n"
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


def send_ntfy_notification(
    ntfy_topic: str,
    results: List[Dict[str, Any]],
    candidates_scanned: int,
) -> None:
    """Send a push notification summary via ntfy.sh."""
    if not ntfy_topic:
        print("Skipping ntfy notification (NTFY_TOPIC not set).")
        return

    if not results:
        title = f"Daily Lead Agent: 0 email matches ({candidates_scanned} scanned)"
        body = (
            f"Scanned {candidates_scanned} qualifying Topeka businesses across niches.json, "
            "but none had a verifiable public email address. Saved them to no_email_leads.json for manual calls."
        )
    else:
        title = f"Daily Lead Agent: {len(results)} Ready ({candidates_scanned} scanned)"
        lines: List[str] = [f"Candidates scanned today: {candidates_scanned}"]
        for idx, item in enumerate(results, start=1):
            draft_note = (
                "Waiting in Gmail Drafts — review subject & send"
                if item.get("draft_saved")
                else "Gmail credentials missing/failed (draft not saved)"
            )
            lines.append(
                f"{idx}. {item['name']} ({item['niche']} · {item['archetype']})\n"
                f"   Email: {item['email']}\n"
                f"   Preview: {item['preview_url']}\n"
                f"   Draft: {draft_note}\n"
                f"   Phone: {item['phone'] or 'N/A'}"
                + (f"\n   Facebook: {item['facebook_url']}" if item.get("facebook_url") else "")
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
    parser = argparse.ArgumentParser(description="Email-first daily local SEO preview + outreach agent.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Search and generate previews locally without creating Gmail drafts, sending ntfy, or updating JSON trackers.",
    )
    parser.add_argument(
        "--niches",
        default="",
        help="Optional comma-separated niche override for testing (e.g. 'auto repair,HVAC').",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=MAX_QUALIFIED_LEADS,
        help="Maximum qualified email matches to build in this run (default: 3).",
    )
    parser.add_argument(
        "--max-scan",
        type=int,
        default=MAX_CANDIDATES_TO_SCAN,
        help="Hard safety cap on candidates checked per run (default: 35).",
    )
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    load_env_fallback(base_dir)

    api_key = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    gmail_address = os.getenv("GMAIL_ADDRESS", "").strip()
    gmail_app_password = os.getenv("GMAIL_APP_PASSWORD", "").strip()
    ntfy_topic = os.getenv("NTFY_TOPIC", "").strip()
    base_url = os.getenv("GITHUB_PAGES_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/")

    if not api_key:
        raise RuntimeError("GOOGLE_MAPS_API_KEY is required.")

    if args.niches.strip():
        niches = [n.strip() for n in args.niches.split(",") if n.strip()]
    else:
        niches = [str(n) for n in load_json_list(base_dir / "niches.json")]

    seen_path = base_dir / "seen_leads.json"
    seen_list = [str(x) for x in load_json_list(seen_path)]
    seen_set = set(seen_list)

    no_email_path = base_dir / "no_email_leads.json"
    no_email_list: List[Dict[str, str]] = [
        item for item in load_json_list(no_email_path) if isinstance(item, dict)
    ]
    no_email_ids = {str(item.get("place_id", "")).strip() for item in no_email_list if item.get("place_id")}

    excluded_ids = seen_set | no_email_ids
    max_scan = max(1, min(args.max_scan, MAX_CANDIDATES_TO_SCAN))
    target_matches = max(1, args.limit)

    print(f"Scanning up to {max_scan} qualifying candidates across {len(niches)} niches (target: {target_matches} with valid emails)...")
    candidates = find_candidates(niches, excluded_ids, api_key, max_candidates=max_scan)
    print(f"Found {len(candidates)} unseen candidates (missing or weak websites).")

    processed_results: List[Dict[str, Any]] = []
    previews_root = base_dir / "previews"
    used_archetypes: Set[str] = set()
    candidates_scanned = 0

    for cand in candidates:
        if len(processed_results) >= target_matches:
            break

        candidates_scanned += 1
        place_id = cand["place_id"]
        name = cand["name"]
        niche = cand["niche"]
        weak_site = cand["website_url"]

        print(f"\n[{candidates_scanned}/{len(candidates)}] Checking email for: {name} ({niche})")
        if weak_site:
            print(f"  Qualifying weak site: {weak_site}")
        else:
            print("  Qualifying reason: Missing website")

        email, facebook_url = find_business_email(name, website_url=weak_site, city=TARGET_CITY)
        if not email:
            print("  No valid email found — saving to no_email_leads.json and skipping build.")
            if not args.dry_run and place_id not in no_email_ids:
                no_email_ids.add(place_id)
                no_email_list.append({
                    "place_id": place_id,
                    "name": name,
                    "phone": cand["phone"],
                    "address": cand["address"],
                })
            continue

        print(f"  Verified email found: {email}" + (f" | Facebook: {facebook_url}" if facebook_url else ""))
        details = fetch_full_place_details(place_id, api_key)
        archetype = choose_archetype(niche, used_archetypes)
        print(f"  Archetype: {archetype['name']}")

        slug = slugify(details["name"])
        preview_dir = previews_root / slug
        if preview_dir.exists() and (preview_dir / "index.html").exists():
            slug = f"{slug}-{place_id[-6:].lower()}"
            preview_dir = previews_root / slug

        photo_files = download_place_photos(details["photo_names"], preview_dir, api_key)
        print(f"  Downloaded {len(photo_files)} local photo(s): {photo_files}")

        html_content = generate_site_with_gemini(
            details=details,
            niche=niche,
            facebook_url=facebook_url,
            email=email,
            photo_files=photo_files,
            archetype=archetype,
            gemini_api_key=gemini_api_key,
        )
        used_gemini = html_content is not None
        if not html_content:
            html_content = generate_fallback_preview_html(
                details=details,
                niche=niche,
                facebook_url=facebook_url,
                email=email,
                photo_files=photo_files,
                archetype=archetype,
            )

        preview_dir.mkdir(parents=True, exist_ok=True)
        (preview_dir / "index.html").write_text(html_content, encoding="utf-8")

        preview_url = f"{base_url}/previews/{slug}/"
        print(f"  Generator: {'gemini-4-hydrogen' if used_gemini else 'fallback'}")
        print(f"  Preview saved: {preview_dir / 'index.html'}")
        print(f"  Live URL: {preview_url}")

        draft_saved = False
        if not args.dry_run and gmail_address and gmail_app_password:
            draft_saved = save_gmail_draft(
                gmail_address=gmail_address,
                gmail_app_password=gmail_app_password,
                to_email=email,
                business_name=details["name"],
                preview_url=preview_url,
                details=details,
                existing_website_url=weak_site,
            )
            print(f"  Gmail Draft saved: {draft_saved}")
        elif args.dry_run:
            print(f"  [dry-run] Would create Gmail Draft for {email}")

        if not args.dry_run and place_id not in seen_set:
            seen_set.add(place_id)
            seen_list.append(place_id)

        processed_results.append({
            "place_id": place_id,
            "name": details["name"],
            "niche": niche,
            "archetype": archetype["name"],
            "phone": details["phone"],
            "facebook_url": facebook_url,
            "email": email,
            "preview_url": preview_url,
            "draft_saved": draft_saved,
        })

    if not args.dry_run:
        save_json(seen_path, seen_list)
        save_json(no_email_path, no_email_list)
        send_ntfy_notification(ntfy_topic, processed_results, candidates_scanned)
    else:
        print(
            f"\n[dry-run] Scanned {candidates_scanned} candidates, matched {len(processed_results)} with emails. "
            "Skipped updating seen_leads.json, no_email_leads.json, and ntfy."
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
