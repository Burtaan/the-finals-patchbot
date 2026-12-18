
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup


# ---------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------

PATCH_NOTES_URL = (
    "https://www.reachthefinals.com/patchnotes/category/Patchnotes"
)

STATE_FILE = Path("state.json")

WEBHOOK_URL = os.environ.get("FLUXER_WEBHOOK_URL")

BOT_NAME = "THE FINALS Patchbot"

EMBED_COLOR = 0xD6A84F

MAX_EMBED_DESCRIPTION = 4000

HEADERS = {
    "User-Agent": "THE-FINALS-Patchbot/1.0"
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


# ---------------------------------------------------------
# STATE MANAGEMENT
# ---------------------------------------------------------

def load_state():
    if not STATE_FILE.exists():
        return {"seen": []}

    try:
        with STATE_FILE.open("r", encoding="utf-8") as file:
            state = json.load(file)

        if not isinstance(state, dict):
            return {"seen": []}

        if not isinstance(state.get("seen"), list):
            return {"seen": []}

        return state

    except (json.JSONDecodeError, OSError) as error:
        raise RuntimeError(
            f"Could not read {STATE_FILE}: {error}"
        )


def save_state(state):
    with STATE_FILE.open("w", encoding="utf-8") as file:
        json.dump(state, file, indent=2, ensure_ascii=False)


# ---------------------------------------------------------
# PATCH NOTE DISCOVERY
# ---------------------------------------------------------

def get_patch_notes():
    print("Checking official patch notes...")

    response = SESSION.get(
        PATCH_NOTES_URL,
        timeout=30
    )

    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    patches = []
    found_urls = set()

    for link in soup.find_all("a", href=True):
        title = link.get_text(" ", strip=True)

        if not re.match(
            r"^(update\s+\d|hotfix\b)",
            title,
            re.IGNORECASE
        ):
            continue

        url = urljoin(
            PATCH_NOTES_URL,
            link["href"]
        )

        if "/patchnotes/" not in url:
            continue

        if url in found_urls:
            continue

        found_urls.add(url)

        patches.append({
            "title": title,
            "url": url
        })

    print(f"Found {len(patches)} patch notes.")

    return patches


# ---------------------------------------------------------
# ARTICLE EXTRACTION
# ---------------------------------------------------------

def get_article_soup(url):
    print(f"Reading article: {url}")

    response = SESSION.get(
        url,
        timeout=30
    )

    response.raise_for_status()

    soup = BeautifulSoup(
        response.text,
        "html.parser"
    )

    article = (
        soup.find("article")
        or soup.select_one(".blog-item-inner-wrapper")
        or soup.select_one("main")
        or soup.body
    )

    if article is None:
        raise RuntimeError(
            f"Could not find article content at {url}"
        )

    for element in article.find_all([
        "script",
        "style",
        "nav",
        "footer",
        "form"
    ]):
        element.decompose()

    return article


def get_article_text(article):
    lines = []

    for element in article.find_all([
        "h1",
        "h2",
        "h3",
        "h4",
        "p",
        "li"
    ]):
        text = element.get_text(" ", strip=True)

        if not text:
            continue

        if text not in lines:
            lines.append(text)

    return lines


# ---------------------------------------------------------
# PATCH RECAP
# ---------------------------------------------------------

def clean_text(text):
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def is_heading(text):
    text = clean_text(text)

    if len(text) > 65:
        return False

    known_headings = [
        "weapon balancing",
        "weapon balance",
        "gadgets",
        "specializations",
        "gameplay",
        "bug fixes",
        "bug fixes & improvements",
        "store",
        "store & content",
        "maps",
        "modes",
        "general",
        "ui",
        "audio",
        "performance",
        "balance changes",
        "known issues",
        "developer commentary"
    ]

    return text.lower().rstrip(":") in known_headings


def build_recap(lines):
    """
    Builds a readable recap from the article's actual headings
    and paragraphs. It does not invent changes or numerical values.
    """

    sections = []
    current_section = "PATCH HIGHLIGHTS"

    for line in lines:
        line = clean_text(line)

        if not line:
            continue

        if is_heading(line):
            current_section = line.upper().rstrip(":")
            continue

        # Skip very short fragments that are unlikely to be useful.
        if len(line) < 8:
            continue

        # Skip author/date metadata and common page labels.
        if re.match(
            r"^(by\s|published\s|updated\s|patch notes$)",
            line,
            re.IGNORECASE
        ):
            continue

        if current_section not in sections:
            sections.append(current_section)

        section = next(
            (
                item for item in recap_sections
                if item["title"] == current_section
            ),
            None
        ) if False else None

        # Store content under its original article heading.
        if not sections:
            sections.append(current_section)

        if not hasattr(build_recap, "unused"):
            pass

    # Rebuild section data in document order.
    grouped = []
    current_title = "PATCH HIGHLIGHTS"
    current_items = []

    for line in lines:
        line = clean_text(line)

        if not line or len(line) < 8:
            continue

        if is_heading(line):
            if current_items:
                grouped.append({
                    "title": current_title,
                    "items": current_items
                })

            current_title = line.upper().rstrip(":")
            current_items = []
            continue

        if re.match(
            r"^(by\s|published\s|updated\s|patch notes$)",
            line,
            re.IGNORECASE
        ):
            continue

        current_items.append(line)

    if current_items:
        grouped.append({
            "title": current_title,
            "items": current_items
        })

    # Keep the recap concise while preserving the article wording.
    result = []

    for section in grouped:
        items = section["items"]

        if not items:
            continue

        result.append(
            f"**{section['title']}**"
        )

        for item in items[:8]:
            if len(item) > 450:
                item = item[:447] + "..."

            result.append(f"• {item}")

    recap = "\n".join(result)

    if len(recap) > MAX_EMBED_DESCRIPTION:
        recap = (
            recap[:MAX_EMBED_DESCRIPTION - 45]
            + "\n\nRead the full patch notes for the remaining details."
        )

    return recap


# ---------------------------------------------------------
# FLUXER WEBHOOK
# ---------------------------------------------------------

def send_to_fluxer(patch):
    if not WEBHOOK_URL:
        raise RuntimeError(
            "FLUXER_WEBHOOK_URL secret is missing."
        )

    article = get_article_soup(patch["url"])
    lines = get_article_text(article)

    if not lines:
        raise RuntimeError(
            f"No readable article text found: {patch['url']}"
        )

    recap = build_recap(lines)

    if not recap:
        raise RuntimeError(
            f"Could not build a recap for: {patch['url']}"
        )

    payload = {
        "username": BOT_NAME,
        "embeds": [
            {
                "title": patch["title"],
                "url": patch["url"],
                "description": recap,
                "color": EMBED_COLOR,
                "footer": {
                    "text": "THE FINALS PATCHBOT | OFFICIAL PATCH NOTES"
                }
            }
        ],
        "allowed_mentions": {
            "parse": []
        }
    }

    response = SESSION.post(
        WEBHOOK_URL,
        json=payload,
        timeout=30
    )

    if not response.ok:
        raise RuntimeError(
            "Fluxer webhook failed: "
            f"{response.status_code} {response.text}"
        )

    print(
        f"Successfully announced: {patch['title']}"
    )


# ---------------------------------------------------------
# MAIN
# ---------------------------------------------------------

def main():
    if not WEBHOOK_URL:
        print("ERROR: FLUXER_WEBHOOK_URL is missing.")
        sys.exit(1)

    state = load_state()
    seen = set(state.get("seen", []))

    patches = get_patch_notes()

    if not patches:
        print("No patch notes found.")
        return

    # First run: establish a baseline without posting old articles.
    if not seen:
        state["seen"] = [
            patch["url"]
            for patch in patches
        ]

        save_state(state)

        print("Initial scan completed.")
        print("Existing patch notes have been marked as seen.")
        return

    new_patches = [
        patch
        for patch in patches
        if patch["url"] not in seen
    ]

    if not new_patches:
        print("No new updates.")
        return

    # Announce older new articles before newer ones.
    new_patches.reverse()

    print(
        f"Found {len(new_patches)} new patch note article(s)."
    )

    for patch in new_patches:
        # Only mark an article as seen after successful delivery.
        send_to_fluxer(patch)

        seen.add(patch["url"])

        state["seen"] = sorted(seen)
        save_state(state)

    print("All announcements completed.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"ERROR: {error}")
        sys.exit(1)
