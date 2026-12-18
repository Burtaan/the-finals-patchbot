
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

PATCH_NOTES_URL = (
    "https://www.reachthefinals.com/patchnotes/category/Patchnotes"
)

STATE_FILE = Path("state.json")
WEBHOOK_URL = os.environ.get("FLUXER_WEBHOOK_URL")

HEADERS = {
    "User-Agent": "TheFinalsPatchBot/1.0"
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)


def load_state():
    if not STATE_FILE.exists():
        return {"seen": []}

    with STATE_FILE.open("r", encoding="utf-8") as file:
        return json.load(file)


def save_state(state):
    with STATE_FILE.open("w", encoding="utf-8") as file:
        json.dump(state, file, indent=2)


def get_patch_notes():
    print("Checking official patch notes...")

    response = SESSION.get(PATCH_NOTES_URL, timeout=30)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    patches = []
    found_urls = set()

    for link in soup.find_all("a", href=True):
        title = link.get_text(" ", strip=True)

        # Only announce actual game updates and hotfixes.
        if not re.match(
            r"^(update\s+\d|hotfix\b)",
            title,
            re.IGNORECASE
        ):
            continue

        url = urljoin(PATCH_NOTES_URL, link["href"])

        if url in found_urls:
            continue

        if "/patchnotes/" not in url:
            continue

        found_urls.add(url)

        patches.append({
            "title": title,
            "url": url
        })

    print(f"Found {len(patches)} patch notes.")

    return patches


def get_article_content(url):
    print(f"Reading: {url}")

    response = SESSION.get(url, timeout=30)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    article = soup.find("article")

    if article is None:
        article = (
            soup.select_one(".blog-item-inner-wrapper")
            or soup.find("main")
            or soup.body
        )

    if article is None:
        raise RuntimeError("Could not find article content.")

    for element in article.find_all(
        ["script", "style", "nav", "footer"]
    ):
        element.decompose()

    text = article.get_text("\n", strip=True)

    # Clean up excessive empty lines.
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip()
    ]

    content = "\n".join(lines)

    # Keep within Fluxer's embed description limit.
    if len(content) > 3800:
        content = content[:3750] + "\n\n... Read the full patch notes."

    return content


def send_to_fluxer(patch):
    if not WEBHOOK_URL:
        raise RuntimeError("FLUXER_WEBHOOK_URL secret is missing.")

    description = get_article_content(patch["url"])

    payload = {
        "username": "THE FINALS Patchbot",
        "embeds": [
            {
                "title": patch["title"],
                "url": patch["url"],
                "description": description,
                "color": 10181046,
                "footer": {
                    "text": "THE FINALS | Official Patch Notes"
                }
            }
        ],
        "allowed_mentions": {
            "parse": []
        }
    }

    response = requests.post(
        WEBHOOK_URL,
        json=payload,
        timeout=30
    )

    if not response.ok:
        raise RuntimeError(
            f"Fluxer webhook failed: "
            f"{response.status_code} {response.text}"
        )

    print(f"Successfully announced: {patch['title']}")


def main():
    if not WEBHOOK_URL:
        print("ERROR: Missing FLUXER_WEBHOOK_URL.")
        sys.exit(1)

    state = load_state()
    seen = set(state.get("seen", []))

    patches = get_patch_notes()

    if not patches:
        print("No patch notes found.")
        return

    # First run: establish a baseline without announcing old posts.
    if not seen:
        state["seen"] = [patch["url"] for patch in patches]
        save_state(state)

        print("Initial scan completed.")
        print("Existing patch notes have been marked as seen.")
        return

    # Identify previously unseen articles.
    new_patches = [
        patch for patch in patches
        if patch["url"] not in seen
    ]

    if not new_patches:
        print("No new updates.")
        return

    # Oldest first, so announcements appear in chronological order.
    new_patches.reverse()

    print(f"Found {len(new_patches)} new updates!")

    for patch in new_patches:
        send_to_fluxer(patch)

        seen.add(patch["url"])

        state["seen"] = sorted(seen)
        save_state(state)

    print("All announcements completed.")


if __name__ == "__main__":
    main()
