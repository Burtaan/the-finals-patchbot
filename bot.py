import json
import os
import re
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

# Compact recap settings
MAX_SECTIONS = 4
PARAGRAPH_CHARS = 250
PARAGRAPH_SENTENCES = 2

MAX_BALANCE_LINES = 6
MAX_CHANGES_PER_LINE = 3
MAX_BALANCE_LINE_CHARS = 180
MAX_CHANGE_CHARS = 90

# Sections shown besides Balance Changes, in priority order.
PRIORITY_HEADS = ("STORE", "GIVEAWAY", "EVENT", "LTM", "WORLD TOUR")

# Icons only for titles we are sure about.
SECTION_EMOJI = {
    "STORE": "🛒",
    "GIVEAWAY": "🎁",
    "EVENT": "🎉",
    "WORLD TOUR": "🏆",
}
BALANCE_EMOJI = "⚖️"

# Words that keep a special capitalisation in titles.
ACRONYMS = {
    "LTM": "LTM",
    "DLC": "DLC",
    "QOL": "QoL",
    "NVIDIA": "NVIDIA",
    "TGM": "TGM",
    "UI": "UI",
    "HUD": "HUD",
    "XP": "XP",
    "FPS": "FPS",
    "AI": "AI",
    "THEFINALSKEEP": "THE FINALS",
}
SMALL_WORDS = {"x", "of", "and", "the", "in", "on", "to", "a", "an", "for", "vs"}

# Balance changes are listed in this order, weapons first.
CATEGORY_ORDER = {
    "weapons": 0,
    "specializations": 1,
    "gadgets": 2,
    "builds": 3,
    "game modes": 4,
    "maps": 5,
    "arena carriables": 6,
}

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
    """Join lines into one paragraph.

    A bold heading line followed by a new line of text gets a full stop
    between them, so they never run together as one sentence.
    """
    text = text.replace("\xa0", " ")

    parts = [part.strip() for part in text.split("\n")]
    parts = [part for part in parts if part]

    text = ""

    for part in parts:
        if text:
            if (
                text.endswith("**")
                and text.rstrip("*")[-1:] not in ".!?:;,…)"
                and part.lstrip("*_")[:1].isupper()
            ):
                text += ". "
            else:
                text += " "

        text += part

    text = re.sub(r" {2,}", " ", text)
    text = text.replace("****", "")
    return text.strip()


def plain(text):
    return re.sub(r"[*_`]", "", text).strip()


def unbold(text):
    return re.sub(r"\*+", "", text)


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
# TEXT HELPERS
# ---------------------------------------------------------

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|(?<=[.!?]\*\*)\s+")
LINK_PATTERN = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def strip_links(text):
    return LINK_PATTERN.sub(r"\1", text)


def cut_words(text, size):
    """Cut at a word boundary, never mid-word."""
    if len(text) <= size:
        return text

    return text[:size - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def first_sentence(text, size=220):
    text = strip_links(text).strip()
    parts = SENTENCE_SPLIT.split(text, maxsplit=1)
    return cut_words(parts[0], size)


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


def smart_title(text):
    """Title case that keeps acronyms, numbers and THE FINALS uppercase."""
    text = re.sub(
        r"\bTHE FINALS\b", "THEFINALSKEEP", text, flags=re.IGNORECASE
    )

    def fix(match):
        word = match.group(0)
        upper = word.upper()

        if upper in ACRONYMS:
            return ACRONYMS[upper]

        if any(char.isdigit() for char in word):
            return upper

        if word.lower() in SMALL_WORDS and match.start() > 0:
            return word.lower()

        return word.capitalize()

    return re.sub(r"[A-Za-z0-9’']+", fix, text)


def section_head(title):
    return title.split("|")[0].strip().upper()


def emoji_for(title):
    head = section_head(title)

    for key, value in SECTION_EMOJI.items():
        if head.startswith(key):
            return value

    return ""


def pretty_subtitle(title):
    if "|" not in title:
        return smart_title(title)

    head, tail = [part.strip() for part in title.split("|", 1)]
    return f"{smart_title(head)} · {smart_title(tail)}"


def collapsed_name(title):
    if "|" in title:
        head, tail = [part.strip() for part in title.split("|", 1)]
    else:
        head, tail = title.strip(), ""

    if head.upper().startswith("GAME UPDATE") and tail:
        return smart_title(tail)

    return smart_title(head)


def is_balance(section):
    title = section["title"]

    if not title:
        return False

    return (
        section_head(title).startswith("GAME UPDATE")
        and "BALANCE" in title.upper()
    )


def priority_rank(title):
    head = section_head(title)

    for rank, key in enumerate(PRIORITY_HEADS):
        if head.startswith(key):
            return rank

    return None


# ---------------------------------------------------------
# RECAP BUILDING
# ---------------------------------------------------------

def trim_to_sentences(
    text,
    size=PARAGRAPH_CHARS,
    max_sentences=PARAGRAPH_SENTENCES
):
    """At most two whole sentences, within about 250 characters."""
    text = strip_links(text).strip()
    sentences = [part for part in SENTENCE_SPLIT.split(text) if part]

    kept = []
    total = 0

    for sentence in sentences[:max_sentences]:
        extra = len(sentence) + (1 if kept else 0)

        if kept and total + extra > size:
            break

        kept.append(sentence)
        total += extra

    result = " ".join(kept)

    if len(result) > size:
        result = cut_words(result, size)

    if result.count("**") % 2:
        result += "**"

    return result


def friendly_paragraph(section):
    for kind, text in section["items"]:
        if kind == "p":
            return trim_to_sentences(text)

    return None


CHANGE_PATTERN = re.compile(
    r"^(increased|raised|decreased|reduced|lowered)\s+(.+?)\s+"
    r"from\s+(.+?)\s+to\s+(.+)$",
    re.IGNORECASE
)


def compact_change(text):
    """Turn one balance bullet into a short line."""
    text = unbold(strip_links(strip_bullet(text))).strip().rstrip(".")
    text = re.sub(
        r",\s+(giving|which|so that|meaning|making|allowing)\b.*$",
        "",
        text,
        flags=re.IGNORECASE
    )

    match = CHANGE_PATTERN.match(text)

    if match:
        verb, what, old, new = match.groups()
        arrow = "▲" if verb.lower() in ("increased", "raised") else "▼"
        what = re.sub(r"^(the|its)\s+", "", what, flags=re.IGNORECASE)
        return cut_words(f"{arrow} {what} {old} → {new}", MAX_CHANGE_CHARS)

    sentence = SENTENCE_SPLIT.split(text, maxsplit=1)[0]
    return cut_words(sentence, MAX_CHANGE_CHARS)


def balance_lines(section):
    groups = []
    current = None
    category = None

    for kind, text in section["items"]:
        if kind == "sub":
            if text.startswith("**▸"):
                category = plain(text).lstrip("▸").strip()
                current = None
            else:
                current = {
                    "category": category,
                    "label": plain(text),
                    "changes": [],
                }
                groups.append(current)

        elif kind == "li":
            if current is None:
                current = {
                    "category": category,
                    "label": None,
                    "changes": [],
                }
                groups.append(current)

            current["changes"].append(compact_change(text))

    groups = [group for group in groups if group["changes"]]

    groups.sort(
        key=lambda group: CATEGORY_ORDER.get(
            (group["category"] or "").lower(), 7
        )
    )

    lines = []

    for group in groups[:MAX_BALANCE_LINES]:
        changes = group["changes"]
        kept = changes[:MAX_CHANGES_PER_LINE]

        while len(kept) > 1 and len("; ".join(kept)) > MAX_BALANCE_LINE_CHARS:
            kept.pop()

        body = "; ".join(kept)
        omitted = len(changes) - len(kept)

        if omitted:
            body += f" (+{omitted} more)"

        label = group["label"] or group["category"]

        if label:
            lines.append(f"**{label}** — {body}")
        else:
            lines.append(f"• {body}")

    extra = len(groups) - len(lines)

    if extra > 0:
        lines.append(f"…and {extra} more in the full notes")

    return lines


def balance_block(section):
    lines = balance_lines(section)

    if not lines:
        paragraph = friendly_paragraph(section)

        if not paragraph:
            return None

        lines = [paragraph]

    return f"{BALANCE_EMOJI} **Balance Changes**\n" + "\n".join(lines)


def select_sections(sections):
    """Balance Changes always, plus the most player-facing sections."""
    balance_index = None
    candidates = []

    for index, section in enumerate(sections):
        title = section["title"]

        if not title:
            continue

        if is_balance(section):
            if balance_index is None:
                balance_index = index
            continue

        rank = priority_rank(title)

        if rank is None:
            continue

        if not friendly_paragraph(section):
            continue

        candidates.append((rank, index))

    slots = MAX_SECTIONS - (1 if balance_index is not None else 0)
    chosen = [index for rank, index in sorted(candidates)[:slots]]

    if balance_index is not None:
        chosen.append(balance_index)

    return sorted(chosen)


def build_compact_blocks(sections, article):
    """Short recap. Returns (blocks, number of sections shown)."""
    sections = list(sections)
    blocks = []

    if sections and sections[0]["title"] is None:
        intro = sections.pop(0)
        paragraphs = [
            text for kind, text in intro["items"] if kind == "p"
        ]

        if paragraphs:
            blocks.append(f"*{unbold(first_sentence(paragraphs[0]))}*")

        if intro["image"] and not article["image"]:
            article["image"] = intro["image"]

    chosen = set(select_sections(sections))

    if not chosen:
        return blocks, 0

    collapsed = []
    shown = 0

    for index, section in enumerate(sections):
        title = section["title"]

        if index in chosen:
            if is_balance(section):
                block = balance_block(section)

                if block is None:
                    collapsed.append("Balance Changes")
                    continue
            else:
                emoji = emoji_for(title)
                prefix = f"{emoji} " if emoji else ""
                block = (
                    f"{prefix}**{pretty_subtitle(title)}**\n"
                    f"{friendly_paragraph(section)}"
                )

            blocks.append(block)
            shown += 1
            continue

        if title and not is_balance(section):
            collapsed.append(collapsed_name(title))

    if collapsed:
        names = ", ".join(dict.fromkeys(collapsed))
        blocks.append(
            f"🛠️ **Also in this update:** {names}. "
            "Details in the full notes."
        )

    return blocks, shown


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
            lines.append(limit(f"**{group['label']}** — {body}", 260))
        else:
            for item in group["lis"]:
                lines.append(limit(f"• {item}", 260))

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

    extra = len(lines) - 6

    if extra > 0:
        lines = lines[:6]
        lines.append(f"…and {extra} more in the full notes")

    return lines


def build_detailed_blocks(sections, article):
    """Bullet-style recap, used when nothing matches the compact format."""
    sections = list(sections)
    blocks = []

    if sections and sections[0]["title"] is None:
        intro = sections.pop(0)
        paragraphs = [
            text for kind, text in intro["items"] if kind == "p"
        ]

        if paragraphs:
            blocks.append(f"*{unbold(first_sentence(paragraphs[0]))}*")

        if intro["image"] and not article["image"]:
            article["image"] = intro["image"]

    for section in sections:
        lines = recap_section(section)

        if not lines:
            continue

        if section["title"]:
            emoji = emoji_for(section["title"])
            prefix = f"{emoji} " if emoji else ""
            title_line = f"{prefix}**{pretty_subtitle(section['title'])}**"
        else:
            title_line = "**More**"

        blocks.append(title_line + "\n" + "\n".join(lines))

    return blocks


def build_recap_embed(patch, article):
    blocks, shown = build_compact_blocks(article["sections"], article)

    if not shown:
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
