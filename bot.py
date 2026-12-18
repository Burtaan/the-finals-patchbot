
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
    "User-Agent": "Mozilla/5.0 (compatible; THE-FINALS-Patchbot/1.0)"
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
            raise ValueError("state.json must contain a JSON object.")

        if not isinstance(state.get("seen"), list):
            raise ValueError("state.json must contain a 'seen' list.")

        return state

    except (json.JSONDecodeError, OSError, ValueError) as error:
        raise RuntimeError(f"Failed to load state.json: {error}")


def save_state(state):
    try:
        with STATE_FILE.open("w", encoding="utf-8") as file:
            json.dump(state, file, indent=2, ensure_ascii=False)

    except OSError as error:
        raise RuntimeError(f"Failed to save state.json: {error}")


# ---------------------------------------------------------
# PATCH NOTE DISCOVERY
# ---------------------------------------------------------

def get_patch_notes():
    print("Checking official patch notes...")

    try:
        response = SESSION.get(
            PATCH_NOTES_URL,
            timeout=30
        )
        response.raise_for_status()

    except requests.RequestException as error:
        raise RuntimeError(
            f"Could not access the official patch notes page: {error}"
        )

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

        url = urljoin(PATCH_NOTES_URL, link["href"])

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

def get_article_text(url):
    print(f"Reading article: {url}")

    try:
        response = SESSION.get(
            url,
            timeout=30
        )
        response.raise_for_status()

    except requests.RequestException as error:
        raise RuntimeError(
            f"Could not download article {url}: {error}"
        )

    soup = BeautifulSoup(response.text, "html.parser")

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

    lines = []

    for element in article.find_all([
        "h1",
        "h2",
        "h3",
        "h4",
        "p",
        "li"
    ]):
        text = re.sub(
            r"\s+",
            " ",
            element.get_text(" ", strip=True)
        ).strip()

        if text and text not in lines:
            lines.append(text)

    if not lines:
        raise RuntimeError(
            f"No readable text found in article: {url}"
        )

    return lines


# ---------------------------------------------------------
# RECAP GENERATION
# ---------------------------------------------------------

def is_heading(text):
    text = text.strip().rstrip(":")

    known_headings = {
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
        "developer commentary",
        "world tour",
        "contracts",
        "events",
        "cosmetics",
        "quality of life"
    }

    return text.lower() in known_headings


def build_recap(lines):
    grouped = []

    current_title = "PATCH HIGHLIGHTS"
    current_items = []

    ignored_pattern = re.compile(
        r"^(by\s|published\s|updated\s|patch notes$)",
        re.IGNORECASE
    )

    for line in lines:
        line = line.strip()

        if not line or len(line) < 8:
            continue

        if ignored_pattern.match(line):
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

        current_items.append(line)

    if current_items:
        grouped.append({
            "title": current_title,
            "items": current_items
        })

    result = []

    for section in grouped:
        items = section["items"]

        if not items:
            continue

        result.append(f"**{section['title']}**")

        for item in items[:8]:
            if len(item) > 450:
                item = item[:447] + "..."

            result.append(f"• {item}")

    recap = "\n".join(result)

    if len(recap) > MAX_EMBED_DESCRIPTION:
        recap = (
            recap[:MAX_EMBED_DESCRIPTION - 60]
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

    lines = get_article_text(patch["url"])
    recap = build_recap(lines)

    if not recap:
        raise RuntimeError(
            f"Could not generate recap for {patch['title']}."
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

    print(f"Sending {patch['title']} to Fluxer...")

    try:
        response = SESSION.post(
            WEBHOOK_URL,
            json=payload,
            timeout=30
        )

        if not response.ok:
            raise RuntimeError(
                f"Fluxer returned HTTP {response.status_code}: "
                f"{response.text[:1000]}"
            )

    except requests.RequestException as error:
        raise RuntimeError(
            f"Could not send webhook to Fluxer: {error}"
        )

    print(f"Successfully announced: {patch['title']}")


# ---------------------------------------------------------
# MAIN
# ---------------------------------------------------------

def main():
    if not WEBHOOK_URL:
        raise RuntimeError(
            "FLUXER_WEBHOOK_URL is missing. "
            "Check your GitHub Actions repository secret."
        )

    state = load_state()
    seen = set(state["seen"])

    patches = get_patch_notes()

    if not patches:
        print("No patch notes found.")
        return

    # First run: establish a baseline without announcing old articles.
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

    # Announce older articles before newer ones.
    new_patches.reverse()

    print(f"Found {len(new_patches)} new update(s).")

    for patch in new_patches:
        send_to_fluxer(patch)

        # Only mark an article as seen after successful delivery.
        seen.add(patch["url"])

        state["seen"] = sorted(seen)
        save_state(state)

    print("All announcements completed.")


# ---------------------------------------------------------
# ENTRY POINT
# ---------------------------------------------------------

if __name__ == "__main__":
    try:
        main()

    except Exception as error:
        print(f"\nERROR: {error}")
        raise
