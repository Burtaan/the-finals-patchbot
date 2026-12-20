import json
import os
import re
import string
import time
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, NavigableString, Tag


# ---------------------------------------------------------
# CONFIGURATION
# ---------------------------------------------------------

PATCH_NOTES_URL = (
    "https://www.reachthefinals.com/patchnotes/category/Patchnotes"
)

STATE_FILE = Path("state.json")
WEBHOOK_URL = os.environ.get("FLUXER_WEBHOOK_URL")

BOT_NAME = "Embark | Oscar"
EMBED_COLOR = 0xD6A84F

MAX_DESCRIPTION = 3800
MAX_LINE = 1000

SECTION_EMOJI = {
    "STORE": "🛒",
    "GIVEAWAY": "🎁",
    "GAME UPDATE": "🛠️",
    "KNOWN ISSUES": "⚠️",
    "WORLD TOUR": "🏆",
    "EVENT": "🎉",
}
DEFAULT_EMOJI = "📌"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; THE-FINALS-Patchbot/2.0)"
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
        response = SESSION.get(PATCH_NOTES_URL, timeout=30)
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
# ARTICLE PARSING
# ---------------------------------------------------------

JUNK_SELECTORS = [
    "script",
    "style",
    "nav",
    "footer",
    "form",
    ".blog-item-meta",
    ".blog-meta-section",
    ".blog-item-tags",
    ".blog-item-author-profile",
    ".blog-item-pagination",
    ".blog-item-comments",
    ".blog-item-share",
    ".blog-item-title",
]

DATE_LINE = re.compile(r"^\d{4}[./-]\d{2}[./-]\d{2}$")
SKIP_LINE = re.compile(r"^(written by\b|patchnotes$)", re.IGNORECASE)
SECTION_HEADER = re.compile(r"^[A-Z0-9][A-Z0-9 &'’:/\-]*\s\|\s.+$")


def inline(node):
    """Convert an HTML node to Discord-style markdown text."""
    parts = []

    for child in node.children:
        if isinstance(child, NavigableString):
            parts.append(str(child))
            continue

        if not isinstance(child, Tag):
            continue

        if child.name in ("ul", "ol"):
            continue

        if child.name == "br":
            parts.append("\n")
            continue

        inner = inline(child)

        if child.name in ("strong", "b", "em", "i"):
            marker = "**" if child.name in ("strong", "b") else "*"
            stripped = inner.strip()

            if not stripped:
                parts.append(inner)
                continue

            lead = inner[:len(inner) - len(inner.lstrip())]
            trail = inner[len(inner.rstrip()):]
            parts.append(f"{lead}{marker}{stripped}{marker}{trail}")
            continue

        if child.name == "a":
            href = child.get("href", "")
            stripped = inner.strip()

            if stripped and href.startswith("http"):
                parts.append(f"[{stripped}]({href})")
            else:
                parts.append(inner)
            continue

        parts.append(inner)

    return "".join(parts)


def clean(text):
    text = text.replace("\xa0", " ")
    text = re.sub(r"[ \t]*\n[ \t]*", " ", text)
    text = re.sub(r" {2,}", " ", text)
    text = text.replace("****", "")
    return text.strip()


def plain(text):
    return re.sub(r"[*_`]", "", text).strip()


def limit(text, size=MAX_LINE):
    if len(text) <= size:
        return text

    return text[:size - 3].rstrip() + "..."


def image_url(img):
    src = img.get("data-src") or img.get("src") or ""

    if not src.startswith("http"):
        return None

    if "squarespace" not in src:
        return None

    return src.split("?")[0] + "?format=1500w"


def new_section(title=None):
    return {"title": title, "items": [], "image": None}


def parse_article(html):
    soup = BeautifulSoup(html, "html.parser")

    timestamp = None
    time_tag = soup.find("time", attrs={"datetime": True})

    if time_tag:
        value = time_tag["datetime"].strip()

        if re.match(r"^\d{4}-\d{2}-\d{2}$", value):
            timestamp = f"{value}T00:00:00+00:00"

    for selector in JUNK_SELECTORS:
        for element in soup.select(selector):
            element.decompose()

    container = (
        soup.find("article")
        or soup.select_one(".blog-item-inner-wrapper")
        or soup.select_one("main")
        or soup.body
    )

    if container is None:
        raise RuntimeError("Could not find article content.")

    sections = [new_section()]
    main_image = None
    pending_break = False

    def start_section(title=None):
        current = sections[-1]

        if current["title"] is None and not current["items"]:
            current["title"] = title
            return

        sections.append(new_section(title))

    for element in container.find_all(
        ["h1", "h2", "h3", "h4", "h5", "p", "li", "hr", "img"]
    ):
        name = element.name

        if name == "hr":
            pending_break = True
            continue

        if name == "img":
            url = image_url(element)

            if not url:
                continue

            has_text = any(section["items"] for section in sections)

            if main_image is None and not has_text and len(sections) == 1:
                main_image = url
            elif pending_break:
                start_section()
                pending_break = False
                sections[-1]["image"] = url
            elif sections[-1]["image"] is None:
                sections[-1]["image"] = url

            continue

        if name == "h1":
            continue

        if name == "p" and element.find_parent("li"):
            continue

        raw = clean(inline(element))
        text = plain(raw)

        if not text or len(text) < 2:
            continue

        if DATE_LINE.match(text) or SKIP_LINE.match(text):
            continue

        if pending_break:
            start_section()
            pending_break = False

        if name in ("h2", "h3", "h4", "h5"):
            sections[-1]["items"].append(("sub", f"**▸ {text}**"))
            continue

        if name == "li":
            depth = len(element.find_parents("li"))
            bullet = "◦" if depth else "•"
            indent = "  " * depth
            sections[-1]["items"].append(
                ("li", f"{indent}{bullet} {limit(raw)}")
            )
            continue

        if SECTION_HEADER.match(text):
            start_section(text)
            continue

        if re.match(r"^dev note\s*:?", text, re.IGNORECASE):
            body = re.sub(
                r"^dev note\s*:?\s*", "", text, flags=re.IGNORECASE
            )
            sections[-1]["items"].append(
                ("dev", f"> 💬 **Dev Note:** {limit(body)}")
            )
            continue

        is_bold = raw.startswith("**") and raw.endswith("**")

        if is_bold and len(text) <= 80:
            sections[-1]["items"].append(("sub", f"**{text}**"))
            continue

        sections[-1]["items"].append(("p", limit(raw)))

    sections = [
        section for section in sections
        if section["title"] or section["items"] or section["image"]
    ]

    if not sections and not main_image:
        raise RuntimeError("No readable content found in article.")

    og = soup.find("meta", attrs={"property": "og:image"})

    if main_image is None and og and og.get("content"):
        main_image = og["content"]

    return {
        "sections": sections,
        "image": main_image,
        "timestamp": timestamp,
    }


def get_article(url):
    print(f"Reading article: {url}")

    try:
        response = SESSION.get(url, timeout=30)
        response.raise_for_status()

    except requests.RequestException as error:
        raise RuntimeError(
            f"Could not download article {url}: {error}"
        )

    return parse_article(response.text)


# ---------------------------------------------------------
# RECAP BUILDING
# ---------------------------------------------------------

MAX_LINES_PER_SECTION = 6
MAX_RECAP_LINE = 260
FRIENDLY_PARAGRAPH_LIMIT = 420
COLLAPSED_HEADS = ("GAME UPDATE", "KNOWN ISSUES")


def first_sentence(text, size=220):
    parts = re.split(r"(?<=[.!?])\s+", text.strip(), maxsplit=1)
    return limit(parts[0], size)


def strip_bullet(text):
    return re.sub(r"^\s*[•◦]\s*", "", text).strip()


def shorten(text):
    text = strip_bullet(text)
    text = re.sub(
        r",\s+(giving|which|so that|meaning|making)\b.*$",
        "",
        text,
        flags=re.IGNORECASE
    )
    return text.strip().rstrip(".")


def emoji_for(title):
    head = title.split("|")[0].strip().upper()

    for key, value in SECTION_EMOJI.items():
        if head.startswith(key):
            return value

    return DEFAULT_EMOJI


def pretty_subtitle(title):
    if "|" not in title:
        return title.title()

    head, tail = [part.strip() for part in title.split("|", 1)]
    return f"{head.title()} · {tail.title()}"


def trim_to_sentences(text, size=FRIENDLY_PARAGRAPH_LIMIT):
    """Cut text at the last whole sentence that fits, never mid-word."""
    text = text.strip()

    if len(text) <= size:
        return text

    sentences = re.split(r"(?<=[.!?])\s+", text)
    kept = []
    total = 0

    for sentence in sentences:
        extra = len(sentence) + (1 if kept else 0)

        if total + extra > size:
            break

        kept.append(sentence)
        total += extra

    if kept:
        result = " ".join(kept)
    else:
        result = text[:size - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"

    if result.count("**") % 2:
        result += "**"

    return result


def section_head(title):
    return title.split("|")[0].strip().upper()


def collapsed_name(title):
    if "|" in title:
        head, tail = [part.strip() for part in title.split("|", 1)]
    else:
        head, tail = title.strip(), ""

    if head.upper().startswith("GAME UPDATE") and tail:
        return string.capwords(tail)

    return string.capwords(head)


def friendly_paragraph(section):
    for kind, text in section["items"]:
        if kind == "p":
            return trim_to_sentences(text)

    return None


def recap_section(section):
    lines = []
    groups = []
    label = None

    for kind, text in section["items"]:
        if kind == "sub":
            if text.startswith("**▸"):
                continue

            label = plain(text)
            groups.append({"label": label, "lis": []})

        elif kind == "li":
            if not groups:
                groups.append({"label": None, "lis": []})

            groups[-1]["lis"].append(shorten(text))

    for group in groups:
        if not group["lis"]:
            continue

        if group["label"]:
            body = "; ".join(group["lis"])
            lines.append(limit(f"**{group['label']}** — {body}", MAX_RECAP_LINE))
        else:
            for item in group["lis"]:
                lines.append(limit(f"• {item}", MAX_RECAP_LINE))

    if not lines:
        paragraphs = [
            text for kind, text in section["items"] if kind == "p"
        ]
        subs = [
            plain(text) for kind, text in section["items"]
            if kind == "sub" and not text.startswith("**▸")
        ]

        if paragraphs:
            lines.append(first_sentence(paragraphs[0]))
        elif subs:
            lines.append(subs[0])

    extra = len(lines) - MAX_LINES_PER_SECTION

    if extra > 0:
        lines = lines[:MAX_LINES_PER_SECTION]
        lines.append(f"…and {extra} more in the full notes")

    return lines


def build_compact_blocks(sections, article):
    """Friendly short recap. Returns (blocks, number of friendly sections)."""
    sections = list(sections)
    blocks = []
    collapsed = []
    friendly_count = 0

    if sections and sections[0]["title"] is None:
        intro = sections.pop(0)
        paragraphs = [
            text for kind, text in intro["items"] if kind == "p"
        ]

        if paragraphs:
            blocks.append(f"*{first_sentence(paragraphs[0])}*")

        if intro["image"] and not article["image"]:
            article["image"] = intro["image"]

    for section in sections:
        title = section["title"]
        head = section_head(title) if title else ""

        if title and head.startswith(COLLAPSED_HEADS):
            collapsed.append(collapsed_name(title))
            continue

        paragraph = friendly_paragraph(section)

        if not paragraph:
            if title:
                collapsed.append(collapsed_name(title))
            continue

        if title:
            title_line = f"{emoji_for(title)} **{pretty_subtitle(title)}**"
        else:
            title_line = "📌 **More**"

        blocks.append(title_line + "\n" + paragraph)
        friendly_count += 1

    if collapsed:
        names = ", ".join(dict.fromkeys(collapsed))
        blocks.append(
            f"🛠️ **Also in this update:** {names}. "
            "Details in the full notes."
        )

    return blocks, friendly_count


def build_detailed_blocks(sections, article):
    """Original bullet-style recap, used when there is nothing friendly."""
    sections = list(sections)
    blocks = []

    if sections and sections[0]["title"] is None:
        intro = sections.pop(0)
        paragraphs = [
            text for kind, text in intro["items"] if kind == "p"
        ]

        if paragraphs:
            blocks.append(f"*{first_sentence(paragraphs[0])}*")

        if intro["image"] and not article["image"]:
            article["image"] = intro["image"]

    for section in sections:
        lines = recap_section(section)

        if not lines:
            continue

        if section["title"]:
            title_line = (
                f"{emoji_for(section['title'])} "
                f"**{pretty_subtitle(section['title'])}**"
            )
        else:
            title_line = "📌 **More**"

        blocks.append(title_line + "\n" + "\n".join(lines))

    return blocks


def build_recap_embed(patch, article):
    blocks, friendly_count = build_compact_blocks(
        article["sections"], article
    )

    if not friendly_count:
        blocks = build_detailed_blocks(article["sections"], article)

    description = "\n\n".join(blocks)

    if len(description) > MAX_DESCRIPTION:
        cut = description[:MAX_DESCRIPTION]

        if "\n\n" in cut:
            cut = cut.rsplit("\n\n", 1)[0]

        description = cut.rstrip()

    if not description:
        raise RuntimeError(f"Could not build a recap for {patch['title']}.")

    embed = {
        "title": limit(patch["title"], 250),
        "url": patch["url"],
        "description": description,
        "color": EMBED_COLOR,
        "author": {"name": "THE FINALS · Recap"},
        "footer": {"text": "Full notes: click the title"},
    }

    if article["image"]:
        embed["image"] = {"url": article["image"]}

    if article["timestamp"]:
        embed["timestamp"] = article["timestamp"]

    return embed


# ---------------------------------------------------------
# FLUXER WEBHOOK
# ---------------------------------------------------------

def post_message(embeds):
    payload = {
        "username": BOT_NAME,
        "embeds": embeds,
        "allowed_mentions": {"parse": []},
    }

    for attempt in range(2):
        try:
            response = SESSION.post(
                WEBHOOK_URL,
                json=payload,
                timeout=30
            )

        except requests.RequestException as error:
            raise RuntimeError(
                f"Could not send webhook to Fluxer: {error}"
            )

        if response.status_code == 429 and attempt == 0:
            try:
                wait = float(response.json().get("retry_after", 2))
            except (ValueError, TypeError):
                wait = 2

            time.sleep(wait + 0.5)
            continue

        if not response.ok:
            raise RuntimeError(
                f"Fluxer returned HTTP {response.status_code}: "
                f"{response.text[:1000]}"
            )

        return


def send_to_fluxer(patch):
    if not WEBHOOK_URL:
        raise RuntimeError("FLUXER_WEBHOOK_URL secret is missing.")

    article = get_article(patch["url"])
    embed = build_recap_embed(patch, article)

    print(f"Sending {patch['title']} to Fluxer...")

    post_message([embed])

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

    # No history yet (state.json missing or empty): announce only the
    # newest update once, then remember everything currently listed so
    # older updates are never posted.
    if not seen:
        latest = patches[0]

        print(
            "First run: announcing only the latest update: "
            f"{latest['title']}"
        )

        send_to_fluxer(latest)

        state["seen"] = sorted({patch["url"] for patch in patches})
        save_state(state)

        print("First run completed.")
        return

    new_patches = [
        patch for patch in patches if patch["url"] not in seen
    ]

    if not new_patches:
        print("No new updates.")
        return

    # Announce older updates before newer ones.
    new_patches.reverse()

    print(f"Found {len(new_patches)} new update(s).")

    for patch in new_patches:
        send_to_fluxer(patch)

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
