#!/usr/bin/env python3
"""Local SEO & Google Business Profile Audit Generator."""

import argparse
import html
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from dotenv import load_dotenv
from playwright.sync_api import sync_playwright

PLACES_SEARCH_URL = "https://places.googleapis.com/v1/places:searchText"
PAGESPEED_URL = "https://www.googleapis.com/pagespeedonline/v5/runPagespeed"

PLACES_FIELD_MASK = ",".join([
    "places.id",
    "places.displayName",
    "places.formattedAddress",
    "places.nationalPhoneNumber",
    "places.websiteUri",
    "places.rating",
    "places.userRatingCount",
    "places.regularOpeningHours",
    "places.photos",
    "places.googleMapsUri",
])


def slugify(text: str) -> str:
    """Create a filesystem-safe slug from a business name."""
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip().lower()).strip("_")
    return cleaned or "business"


def load_api_key(base_dir: Path) -> str:
    """Load GOOGLE_MAPS_API_KEY from .env (supporting both KEY=VAL and bare-key .env)."""
    env_path = base_dir / ".env"
    load_dotenv(dotenv_path=env_path)

    api_key = os.getenv("GOOGLE_MAPS_API_KEY", "").strip()
    if api_key:
        return api_key

    # Fallback if .env contains only the raw API key on a line without KEY=
    if env_path.exists():
        for raw_line in env_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                return line.strip("\"'")

    raise RuntimeError(
        f"Could not find GOOGLE_MAPS_API_KEY in {env_path}. "
        "Make sure .env contains your Google API key."
    )


def fetch_place_details(business_name: str, location: str, api_key: str) -> Dict[str, Any]:
    """Query Google Places API (New) Text Search for the target business."""
    query = f"{business_name} {location}".strip()
    headers = {
        "Content-Type": "application/json",
        "X-Goog-Api-Key": api_key,
        "X-Goog-FieldMask": PLACES_FIELD_MASK,
    }
    payload = {"textQuery": query, "maxResultCount": 1}

    resp = requests.post(PLACES_SEARCH_URL, headers=headers, json=payload, timeout=20)
    if resp.status_code != 200:
        raise RuntimeError(
            f"Google Places API error ({resp.status_code}): {resp.text[:300]}"
        )

    data = resp.json()
    places = data.get("places") or []
    if not places:
        raise RuntimeError(f"No business found on Google Maps for '{query}'.")

    place = places[0]
    display_name = (place.get("displayName") or {}).get("text") or business_name
    opening_hours = place.get("regularOpeningHours") or {}
    weekday_descriptions = opening_hours.get("weekdayDescriptions") or []
    photos = place.get("photos") or []

    return {
        "query": query,
        "name": display_name,
        "address": place.get("formattedAddress") or location,
        "phone": place.get("nationalPhoneNumber") or "Not listed",
        "website_url": place.get("websiteUri"),
        "rating": place.get("rating"),
        "review_count": int(place.get("userRatingCount") or 0),
        "has_hours": len(weekday_descriptions) > 0,
        "hours_count": len(weekday_descriptions),
        "photo_count": len(photos),
        "maps_url": place.get("googleMapsUri"),
    }


def fetch_pagespeed(website_url: str, api_key: str) -> Dict[str, Any]:
    """Fetch mobile Performance (speed) and SEO scores from Google PageSpeed Insights."""
    params: List[Tuple[str, str]] = [
        ("url", website_url),
        ("strategy", "mobile"),
        ("category", "performance"),
        ("category", "seo"),
    ]

    def _call(with_key: bool) -> requests.Response:
        call_params = list(params)
        if with_key and api_key:
            call_params.append(("key", api_key))
        return requests.get(PAGESPEED_URL, params=call_params, timeout=60)

    try:
        resp = _call(with_key=True)
        if resp.status_code in (400, 403):
            # Retry without API key in case key is restricted to Places API only
            resp = _call(with_key=False)

        if resp.status_code != 200:
            return {
                "speed_score": None,
                "seo_score": None,
                "error": f"PageSpeed API returned HTTP {resp.status_code}",
            }

        categories = (resp.json().get("lighthouseResult") or {}).get("categories") or {}
        perf_raw = (categories.get("performance") or {}).get("score")
        seo_raw = (categories.get("seo") or {}).get("score")

        return {
            "speed_score": round(perf_raw * 100) if perf_raw is not None else None,
            "seo_score": round(seo_raw * 100) if seo_raw is not None else None,
            "error": None,
        }
    except requests.RequestException as exc:
        return {
            "speed_score": None,
            "seo_score": None,
            "error": f"PageSpeed request failed: {exc}",
        }


def inspect_mobile_website(website_url: str, screenshot_path: Path) -> Dict[str, Any]:
    """Open website in headless Chromium (390x844), save screenshot, and inspect key elements."""
    result: Dict[str, Any] = {
        "has_https": website_url.lower().startswith("https://"),
        "has_tel_link": False,
        "has_booking_or_contact": False,
        "final_url": website_url,
        "screenshot_saved": False,
        "error": None,
    }

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 390, "height": 844},
                is_mobile=True,
                has_touch=True,
                ignore_https_errors=False,
            )
            page = context.new_page()
            try:
                page.goto(website_url, wait_until="domcontentloaded", timeout=30000)
                try:
                    page.wait_for_load_state("networkidle", timeout=6000)
                except Exception:
                    pass
                page.wait_for_timeout(1200)

                final_url = page.url or website_url
                result["final_url"] = final_url
                result["has_https"] = final_url.lower().startswith("https://")

                dom_checks = page.evaluate(
                    """() => {
                        const anchors = Array.from(document.querySelectorAll('a'));
                        const hasTelLink = anchors.some(a => {
                            const href = (a.getAttribute('href') || '').trim().toLowerCase();
                            return href.startsWith('tel:') || href.includes('tel:');
                        });

                        const interactive = Array.from(
                            document.querySelectorAll(
                                'a, button, input[type="submit"], input[type="button"], [role="button"]'
                            )
                        );
                        const keywords = [
                            'book', 'booking', 'appointment', 'schedule', 'contact',
                            'quote', 'estimate', 'reserve', 'request', 'get in touch',
                            'message', 'consultation', 'call now', 'service'
                        ];
                        const hasBookingOrContact = interactive.some(el => {
                            const text = (el.innerText || el.value || el.getAttribute('aria-label') || '').toLowerCase();
                            const href = (el.getAttribute('href') || '').toLowerCase();
                            return keywords.some(kw => text.includes(kw) || href.includes(kw));
                        });

                        return { hasTelLink, hasBookingOrContact };
                    }"""
                )

                result["has_tel_link"] = bool(dom_checks.get("hasTelLink"))
                result["has_booking_or_contact"] = bool(dom_checks.get("hasBookingOrContact"))

                screenshot_path.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(screenshot_path), full_page=False)
                result["screenshot_saved"] = screenshot_path.exists()
            finally:
                browser.close()
    except Exception as exc:
        result["error"] = str(exc)

    return result


def evaluate_audit(
    gbp: Dict[str, Any],
    pagespeed: Dict[str, Any],
    web: Dict[str, Any],
) -> Dict[str, Any]:
    """Compute visibility score (0-100), status flags, and plain-English Top 3 Fixes."""
    has_website = bool(gbp["website_url"])
    rating = gbp["rating"]
    review_count = gbp["review_count"]
    photo_count = gbp["photo_count"]
    has_hours = gbp["has_hours"]

    # --- Google Business Profile flags ---
    flag_missing_website = not has_website
    flag_missing_hours = not has_hours
    flag_low_photos = photo_count < 10
    flag_low_rating = rating is None or rating < 4.3
    flag_low_reviews = review_count < 25

    # --- Score calculation (100 points total) ---
    score = 0
    # GBP (50 pts)
    if not flag_missing_website:
        score += 10
    if not flag_missing_hours:
        score += 10
    score += min(photo_count, 10)  # up to 10 pts

    if rating is not None:
        if rating >= 4.5:
            score += 10
        elif rating >= 4.3:
            score += 8
        elif rating >= 4.0:
            score += 5
        else:
            score += 2

    if review_count >= 50:
        score += 10
    elif review_count >= 25:
        score += 8
    elif review_count >= 10:
        score += 4
    elif review_count > 0:
        score += 2

    # Website & Mobile (50 pts)
    speed_score = pagespeed.get("speed_score")
    seo_score = pagespeed.get("seo_score")
    if has_website:
        if speed_score is not None:
            score += round(speed_score * 0.15)
        if seo_score is not None:
            score += round(seo_score * 0.15)
        if web.get("has_https"):
            score += 8
        if web.get("has_tel_link"):
            score += 6
        if web.get("has_booking_or_contact"):
            score += 6

    score = max(0, min(100, score))

    # --- Prioritized plain-English fixes ---
    candidate_fixes: List[Tuple[int, str, str]] = []

    if flag_missing_website:
        candidate_fixes.append((
            100,
            "Add a Website to Your Google Profile",
            "Customers looking you up on Google Maps have nowhere to learn about your services or pricing. Set up a simple, mobile-friendly website and link it on your Google Business Profile.",
        ))

    if flag_missing_hours:
        candidate_fixes.append((
            95,
            "Add Your Opening & Closing Hours",
            "Your Google listing is missing business hours, which makes people unsure if you are open right now. Log in to your Google Business Profile and add accurate hours for every day of the week.",
        ))

    if flag_low_reviews:
        candidate_fixes.append((
            90,
            f"Collect More Google Reviews (Currently {review_count})",
            "Businesses with 25 or more reviews earn much more trust and appear higher in local search results. Text or email a direct Google review link to happy customers right after each job.",
        ))

    if flag_low_rating:
        rating_text = f"{rating:.1f}" if rating is not None else "no"
        candidate_fixes.append((
            88,
            f"Raise Your Star Rating Above 4.3 (Currently {rating_text})",
            "Shoppers often filter out businesses below 4.3 stars. Reply politely to past feedback to show you care, and invite your happiest customers to share their experience.",
        ))

    if has_website and not web.get("has_https"):
        candidate_fixes.append((
            85,
            "Secure Your Website with HTTPS",
            "Browsers show a 'Not Secure' warning when a site lacks HTTPS, which can scare away new customers. Ask your website host to turn on a free SSL security certificate.",
        ))

    if has_website and speed_score is not None and speed_score < 60:
        candidate_fixes.append((
            80,
            f"Speed Up Your Mobile Website (Speed Score: {speed_score}/100)",
            "Your site loads slowly on phones, and impatient visitors often tap the back button before reading anything. Ask your web developer to shrink large images and remove unused add-ons.",
        ))

    if has_website and not web.get("has_tel_link"):
        candidate_fixes.append((
            75,
            "Make Your Phone Number Tap-to-Call on Mobile",
            "Visitors on smartphones cannot tap your phone number to dial you right away. Have your web designer turn your phone number into a clickable call link at the top of the page.",
        ))

    if has_website and not web.get("has_booking_or_contact"):
        candidate_fixes.append((
            72,
            "Add a Clear 'Book Now' or 'Contact Us' Button",
            "Phone visitors need an obvious button to request an appointment or quote without hunting through menus. Put a bright, easy-to-tap booking or contact button near the top of your homepage.",
        ))

    if has_website and seo_score is not None and seo_score < 85:
        candidate_fixes.append((
            68,
            f"Fix Basic Search Labels on Your Website (SEO Score: {seo_score}/100)",
            "Google needs clear page titles and descriptions to understand what you do and which city you serve. Update your page headlines and descriptions to include your main service and city name.",
        ))

    if flag_low_photos:
        candidate_fixes.append((
            65,
            f"Upload More Real Photos (Currently {photo_count} Returned)",
            "Listings with 10 or more real photos get noticeably more clicks and direction requests. Add bright photos of your storefront, team at work, and finished results.",
        ))

    # Proactive tips if fewer than 3 issues were flagged
    proactive_tips = [
        (
            20,
            "Keep Asking Customers for Fresh Reviews Every Month",
            "Steady new reviews signal to Google that your business is active and trusted. Make asking for a quick review part of your normal wrap-up with every customer.",
        ),
        (
            15,
            "Post Weekly Updates & Photos on Google",
            "Sharing seasonal offers, completed projects, or quick tips on your Google Business Profile helps your listing stay active and stand out above nearby competitors.",
        ),
        (
            10,
            "Check Your Mobile Site Speed Every Few Months",
            "Adding new photos or banners over time can slow down your phone experience. Re-test your mobile page occasionally so customers can always reach you in seconds.",
        ),
    ]

    candidate_fixes.sort(key=lambda item: item[0], reverse=True)
    top_fixes = [(title, desc) for _, title, desc in candidate_fixes[:3]]
    for _, title, desc in proactive_tips:
        if len(top_fixes) >= 3:
            break
        top_fixes.append((title, desc))

    gbp_flags_count = sum([
        flag_missing_website,
        flag_missing_hours,
        flag_low_photos,
        flag_low_rating,
        flag_low_reviews,
    ])
    web_flags_count = 0
    if has_website:
        web_flags_count = sum([
            speed_score is not None and speed_score < 60,
            seo_score is not None and seo_score < 85,
            not web.get("has_https"),
            not web.get("has_tel_link"),
            not web.get("has_booking_or_contact"),
        ])

    total_flags = gbp_flags_count + web_flags_count

    if score >= 80:
        score_class, score_tier = "good", "Strong Visibility"
    elif score >= 55:
        score_class, score_tier = "warn", "Needs Attention"
    else:
        score_class, score_tier = "bad", "Needs Urgent Fixes"

    if total_flags == 0:
        flags_summary = "0 critical flags found"
    elif total_flags == 1:
        flags_summary = "1 issue flagged"
    else:
        flags_summary = f"{total_flags} issues flagged"

    if flag_missing_website:
        summary_blurb = (
            "Your Google profile is missing a website link, which sends interested local shoppers "
            "away without an easy way to inspect your services or contact you."
        )
    elif total_flags == 0:
        summary_blurb = (
            "Your Google Business Profile and mobile website cover the core essentials well. "
            "Focus on steady new reviews and fresh photos to stay ahead of local competitors."
        )
    else:
        summary_blurb = (
            f"We found {total_flags} opportunity area{'s' if total_flags != 1 else ''} across your "
            "Google listing and mobile site. Tackling the Top 3 Fixes on the left will help more "
            "local customers find, trust, and contact you."
        )

    return {
        "score": score,
        "score_class": score_class,
        "score_tier": score_tier,
        "flags_summary": flags_summary,
        "summary_blurb": summary_blurb,
        "top_fixes": top_fixes,
        "flags": {
            "missing_website": flag_missing_website,
            "missing_hours": flag_missing_hours,
            "low_photos": flag_low_photos,
            "low_rating": flag_low_rating,
            "low_reviews": flag_low_reviews,
        },
        "total_flags": total_flags,
    }


def _row_html(label: str, note: str, value: str, badge_text: str, badge_kind: str) -> str:
    """Build a single check-list row HTML block."""
    badge_cls = {
        "pass": "badge-pass",
        "warn": "badge-warn",
        "flag": "badge-flag",
    }[badge_kind]
    return (
        '<div class="check-row">'
        f'<div><div class="check-label">{html.escape(label)}</div>'
        f'<div class="check-note">{html.escape(note)}</div></div>'
        '<div class="check-right">'
        f'<span class="check-value">{html.escape(value)}</span>'
        f'<span class="badge {badge_cls}">{html.escape(badge_text)}</span>'
        "</div></div>"
    )


def render_and_export_report(
    base_dir: Path,
    output_dir: Path,
    slug: str,
    gbp: Dict[str, Any],
    pagespeed: Dict[str, Any],
    web: Dict[str, Any],
    evaluation: Dict[str, Any],
    screenshot_path: Path,
) -> Tuple[Path, Path]:
    """Populate report_template.html, write HTML report, and render single-page PDF."""
    template_path = base_dir / "report_template.html"
    template = template_path.read_text(encoding="utf-8")

    flags = evaluation["flags"]
    has_website = bool(gbp["website_url"])

    # Build Google Business Profile rows
    gbp_rows = [
        _row_html(
            "Website Listed",
            "Helps customers learn more & book",
            "Listed" if not flags["missing_website"] else "Missing",
            "Pass" if not flags["missing_website"] else "Flagged",
            "pass" if not flags["missing_website"] else "flag",
        ),
        _row_html(
            "Business Hours",
            "Tells local searchers when you are open",
            f"{gbp['hours_count']} days" if not flags["missing_hours"] else "Missing",
            "Pass" if not flags["missing_hours"] else "Flagged",
            "pass" if not flags["missing_hours"] else "flag",
        ),
        _row_html(
            "Profile Photos",
            "Target: 10+ photos (API returns up to 10)",
            f"{gbp['photo_count']} photos",
            "Pass" if not flags["low_photos"] else "Needs More",
            "pass" if not flags["low_photos"] else "warn",
        ),
        _row_html(
            "Star Rating",
            "Target: 4.3 stars or higher",
            f"{gbp['rating']:.1f} ★" if gbp["rating"] is not None else "No rating",
            "Pass" if not flags["low_rating"] else "Below 4.3",
            "pass" if not flags["low_rating"] else "flag",
        ),
        _row_html(
            "Customer Reviews",
            "Target: 25+ reviews for strong trust",
            f"{gbp['review_count']} reviews",
            "Pass" if not flags["low_reviews"] else "Under 25",
            "pass" if not flags["low_reviews"] else "flag",
        ),
    ]

    # Build Website & Mobile rows
    if not has_website:
        web_rows = [
            _row_html(
                "Mobile Speed Score",
                "Requires a website to test",
                "N/A",
                "No Website",
                "flag",
            ),
            _row_html(
                "Mobile SEO Score",
                "Requires a website to test",
                "N/A",
                "No Website",
                "flag",
            ),
            _row_html(
                "Secure Connection (HTTPS)",
                "Protects visitors from browser warnings",
                "N/A",
                "No Website",
                "flag",
            ),
            _row_html(
                "Tap-to-Call Phone Link",
                "Lets phone visitors call with one tap",
                "N/A",
                "No Website",
                "flag",
            ),
            _row_html(
                "Booking / Contact Button",
                "Makes scheduling or reaching out easy",
                "N/A",
                "No Website",
                "flag",
            ),
        ]
    else:
        speed = pagespeed.get("speed_score")
        seo = pagespeed.get("seo_score")

        if speed is None:
            speed_val, speed_badge, speed_kind = "Unavailable", "Check Failed", "warn"
        elif speed >= 70:
            speed_val, speed_badge, speed_kind = f"{speed} / 100", "Fast", "pass"
        elif speed >= 50:
            speed_val, speed_badge, speed_kind = f"{speed} / 100", "Needs Boost", "warn"
        else:
            speed_val, speed_badge, speed_kind = f"{speed} / 100", "Slow", "flag"

        if seo is None:
            seo_val, seo_badge, seo_kind = "Unavailable", "Check Failed", "warn"
        elif seo >= 85:
            seo_val, seo_badge, seo_kind = f"{seo} / 100", "Strong", "pass"
        elif seo >= 70:
            seo_val, seo_badge, seo_kind = f"{seo} / 100", "Fair", "warn"
        else:
            seo_val, seo_badge, seo_kind = f"{seo} / 100", "Needs Work", "flag"

        web_rows = [
            _row_html(
                "Mobile Speed Score",
                "Google PageSpeed mobile performance",
                speed_val,
                speed_badge,
                speed_kind,
            ),
            _row_html(
                "Mobile SEO Score",
                "Search engine readability on phones",
                seo_val,
                seo_badge,
                seo_kind,
            ),
            _row_html(
                "Secure Connection (HTTPS)",
                "Prevents 'Not Secure' browser warnings",
                "HTTPS Active" if web["has_https"] else "Not HTTPS",
                "Pass" if web["has_https"] else "Flagged",
                "pass" if web["has_https"] else "flag",
            ),
            _row_html(
                "Tap-to-Call Phone Link",
                "Clickable tel: link for smartphone callers",
                "Found" if web["has_tel_link"] else "Missing",
                "Pass" if web["has_tel_link"] else "Flagged",
                "pass" if web["has_tel_link"] else "flag",
            ),
            _row_html(
                "Booking / Contact Button",
                "Clear button to schedule or contact you",
                "Found" if web["has_booking_or_contact"] else "Missing",
                "Pass" if web["has_booking_or_contact"] else "Flagged",
                "pass" if web["has_booking_or_contact"] else "flag",
            ),
        ]

    # Top 3 Fixes HTML
    fixes_html = []
    for idx, (title, desc) in enumerate(evaluation["top_fixes"], start=1):
        fixes_html.append(
            '<div class="fix-card">'
            f'<div class="fix-num">{idx}</div>'
            '<div>'
            f'<div class="fix-title">{html.escape(title)}</div>'
            f'<div class="fix-desc">{html.escape(desc)}</div>'
            "</div></div>"
        )

    # Screenshot HTML (relative path inside output/ so HTML opens cleanly anywhere)
    if web.get("screenshot_saved") and screenshot_path.exists():
        screenshot_html = (
            f'<img src="{html.escape(screenshot_path.name)}" '
            f'alt="Mobile screenshot of {html.escape(gbp["name"])}" />'
        )
    else:
        reason = "No website listed on Google Business Profile." if not has_website else (
            f"Could not capture screenshot ({web.get('error') or 'unknown error'})."
        )
        screenshot_html = f'<div class="no-screenshot">{html.escape(reason)}</div>'

    replacements = {
        "{{BUSINESS_NAME}}": html.escape(gbp["name"]),
        "{{BUSINESS_ADDRESS}}": html.escape(gbp["address"]),
        "{{BUSINESS_PHONE}}": html.escape(gbp["phone"]),
        "{{AUDIT_DATE}}": datetime.now().strftime("%b %d, %Y"),
        "{{OVERALL_SCORE}}": str(evaluation["score"]),
        "{{SCORE_CLASS}}": evaluation["score_class"],
        "{{SCORE_TIER}}": html.escape(evaluation["score_tier"]),
        "{{FLAGS_SUMMARY}}": html.escape(evaluation["flags_summary"]),
        "{{GBP_ROWS}}": "\n".join(gbp_rows),
        "{{WEB_ROWS}}": "\n".join(web_rows),
        "{{TOP_FIXES}}": "\n".join(fixes_html),
        "{{SCREENSHOT_HTML}}": screenshot_html,
        "{{WEBSITE_DISPLAY}}": html.escape(gbp["website_url"] or "No website URL on profile"),
        "{{SUMMARY_BLURB}}": html.escape(evaluation["summary_blurb"]),
        "{{SEARCH_QUERY}}": html.escape(gbp["query"]),
    }

    rendered = template
    for placeholder, value in replacements.items():
        rendered = rendered.replace(placeholder, value)

    output_dir.mkdir(parents=True, exist_ok=True)
    html_path = output_dir / f"{slug}_audit_report.html"
    pdf_path = output_dir / f"{slug}_audit_report.pdf"

    html_path.write_text(rendered, encoding="utf-8")

    # Render single-page PDF using Playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        page.goto(html_path.resolve().as_uri(), wait_until="load")
        page.wait_for_timeout(400)
        page.pdf(
            path=str(pdf_path),
            format="Letter",
            print_background=True,
            margin={"top": "0.35in", "right": "0.35in", "bottom": "0.35in", "left": "0.35in"},
            page_ranges="1",
        )
        browser.close()

    return html_path, pdf_path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run a Local SEO & Google Business Profile audit and generate a PDF report."
    )
    parser.add_argument("business_name", help='Business name, e.g. "Midwest Auto Care"')
    parser.add_argument("location", help='City and state, e.g. "Topeka, KS"')
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    output_dir = base_dir / "output"
    slug = slugify(args.business_name)
    screenshot_path = output_dir / f"{slug}_mobile.png"

    print(f"Starting audit for: {args.business_name} ({args.location})")
    api_key = load_api_key(base_dir)

    print("1/4 Fetching Google Business Profile details...")
    gbp = fetch_place_details(args.business_name, args.location, api_key)
    print(f"    Found: {gbp['name']} | Rating: {gbp['rating']} ({gbp['review_count']} reviews)")

    if gbp["website_url"]:
        print(f"2/4 Checking mobile speed & SEO via PageSpeed Insights for {gbp['website_url']}...")
        pagespeed = fetch_pagespeed(gbp["website_url"], api_key)
        print(
            f"    Speed: {pagespeed.get('speed_score')} | SEO: {pagespeed.get('seo_score')}"
            + (f" ({pagespeed['error']})" if pagespeed.get("error") else "")
        )

        print("3/4 Inspecting mobile site in headless Chromium (390x844)...")
        web = inspect_mobile_website(gbp["website_url"], screenshot_path)
        print(
            f"    HTTPS: {web['has_https']} | tel: link: {web['has_tel_link']} | "
            f"Booking/Contact: {web['has_booking_or_contact']}"
        )
    else:
        print("2/4 Skipping PageSpeed Insights (no website listed).")
        pagespeed = {"speed_score": None, "seo_score": None, "error": "No website"}
        print("3/4 Skipping mobile browser check (no website listed).")
        web = {
            "has_https": False,
            "has_tel_link": False,
            "has_booking_or_contact": False,
            "final_url": None,
            "screenshot_saved": False,
            "error": None,
        }

    print("4/4 Scoring audit & generating HTML + PDF report...")
    evaluation = evaluate_audit(gbp, pagespeed, web)
    html_path, pdf_path = render_and_export_report(
        base_dir=base_dir,
        output_dir=output_dir,
        slug=slug,
        gbp=gbp,
        pagespeed=pagespeed,
        web=web,
        evaluation=evaluation,
        screenshot_path=screenshot_path,
    )

    print("\nAudit complete!")
    print(f"  Overall Score : {evaluation['score']} / 100 ({evaluation['score_tier']})")
    print(f"  HTML Report   : {html_path}")
    print(f"  PDF Report    : {pdf_path}")
    if web.get("screenshot_saved"):
        print(f"  Screenshot    : {screenshot_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
