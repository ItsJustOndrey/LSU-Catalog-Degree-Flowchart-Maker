"""Scrape LSU's Modern Campus catalog into DegreePath's data format.

The scraper treats LSU's published semester plans as the source of truth. It
also follows each listed course to collect prerequisites and co-requisites and
turns numbered catalog footnotes into selectable elective groups.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag


DEFAULT_INDEX = "https://catalog.lsu.edu/content.php?catoid=35&navoid=3400"
COURSE_CODE = re.compile(r"\b([A-Z]{2,5}\s+\d{4}[A-Z]?)\b")
COURSE_LINE = re.compile(
    r"^([A-Z]{2,5}\s+\d{4}[A-Z]?)\s+(.+?)\s*\((\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?)\)\s*$"
)
SEMESTER = re.compile(r"^Semester\s+(\d+)$", re.I)
SEMESTER_TOTAL = re.compile(r"Total\s+Semester\s+Hours\s*:\s*(\d+(?:\.\d+)?)", re.I)
TOTAL = re.compile(r"(\d+)\s+Total\s+Sem", re.I)
FOOTNOTE = re.compile(r"^\s*(\d+)\s*[\-–—]\s*(.+)$", re.S)
BACHELOR = re.compile(
    r"\b(B\.?S\.?|B\.?A\.?|B\.?Arch\.?|B\.?F\.?A\.?|B\.?I\.?D\.?|"
    r"B\.?L\.?A\.?|B\.?S\.?W\.?|B\.?M\.?|B\.?M\.?E\.?|B\.?M\.?T\.?)\b",
    re.I,
)


def clean(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip()


def slug(value: str) -> str:
    result = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return result or "general"


def number(value: str | None) -> int | float:
    if not value:
        return 0
    parsed = float(value.split("-")[0].strip())
    return int(parsed) if parsed.is_integer() else parsed


def is_challenge(response: requests.Response) -> bool:
    sample = response.text[:5000].lower()
    return (
        response.status_code != 200
        or len(response.text) < 5000
        or "challenge-platform" in sample
        or "enable javascript and cookies" in sample
        or "just a moment" in sample
    )


@dataclass
class CatalogFetcher:
    headed: bool = False
    delay: float = 0.15

    def __post_init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 Chrome/131 Safari/537.36 LSU-DegreePath/1.0",
                "Accept": "text/html,application/xhtml+xml",
            }
        )
        self._playwright = None
        self._browser = None
        self._page = None

    def _start_browser(self) -> None:
        if self._page:
            return
        from playwright.sync_api import sync_playwright

        self._playwright = sync_playwright().start()
        launch_options = {"headless": not self.headed}
        try:
            self._browser = self._playwright.chromium.launch(channel="msedge", **launch_options)
        except Exception:
            self._browser = self._playwright.chromium.launch(**launch_options)
        self._page = self._browser.new_page()

    def get(self, url: str) -> str:
        response = self.session.get(url, timeout=30)
        if not is_challenge(response):
            time.sleep(self.delay)
            return response.text
        self._start_browser()
        self._page.goto(url, wait_until="domcontentloaded", timeout=60000)
        self._page.wait_for_selector("#acalog-page-title, #course_preview_title", timeout=60000)
        html = self._page.content()
        time.sleep(self.delay)
        return html

    def close(self) -> None:
        if self._browser:
            self._browser.close()
        if self._playwright:
            self._playwright.stop()

    def __enter__(self) -> "CatalogFetcher":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def nearest_heading(anchor: Tag, level: str) -> str:
    heading = anchor.find_previous(level)
    return clean(heading.get_text(" ", strip=True)) if heading else ""


def discover_programs(html: str, index_url: str) -> list[dict]:
    soup = BeautifulSoup(html, "html.parser")
    programs, seen, seen_titles = [], set(), set()
    for anchor in soup.select('a[href*="preview_program.php"]'):
        title = clean(anchor.get_text(" ", strip=True))
        url = urljoin(index_url, anchor.get("href", ""))
        title_key = title.casefold()
        if not title or not BACHELOR.search(title) or url in seen or title_key in seen_titles:
            continue
        seen.add(url)
        seen_titles.add(title_key)
        programs.append(
            {
                "id": slug(title),
                "name": title,
                "url": url,
                "college": nearest_heading(anchor, "h3"),
                "department": nearest_heading(anchor, "h4"),
            }
        )
    return sorted(programs, key=lambda program: program["name"].casefold())


def course_id_from_anchor(anchor: Tag | None) -> str | None:
    if not anchor:
        return None
    match = re.search(r"showCourse\('[^']+',\s*'([^']+)'", anchor.get("onclick", ""))
    if match:
        return match.group(1)
    popup_match = re.search(r"[?&]coid=(\d+)", anchor.get("onclick", ""))
    if popup_match:
        return popup_match.group(1)
    return parse_qs(urlparse(anchor.get("href", "")).query).get("coid", [None])[0]


def classify_requirement(text: str) -> str:
    lowered = text.lower()
    if "general education" in lowered or "integrative learning" in lowered:
        return "gened"
    if "elective" in lowered or "select" in lowered or "choose" in lowered:
        return "elective"
    return "requirement"


def parse_semester(core: Tag, catalog_id: str) -> tuple[dict, set[str]]:
    heading = core.find(["h2", "h3", "h4", "h5"])
    semester_number = int(SEMESTER.match(clean(heading.get_text(" ", strip=True))).group(1))
    items, course_ids = [], set()
    nodes = core.select("ul > li")
    node_index = 0
    while node_index < len(nodes):
        item = nodes[node_index]
        classes = set(item.get("class", []))
        text = clean(item.get_text(" ", strip=True))
        if not text or ("acalog-adhoc-before" in classes and text.upper().startswith("CRITICAL")):
            node_index += 1
            continue
        if "acalog-course" in classes:
            alternatives = []
            footnote = None
            while node_index < len(nodes) and "acalog-course" in set(nodes[node_index].get("class", [])):
                course_item = nodes[node_index]
                components = []
                for anchor in course_item.find_all("a"):
                    display = clean(anchor.get_text(" ", strip=True))
                    parsed = COURSE_LINE.match(display)
                    if not parsed:
                        continue
                    code, title, credits = parsed.groups()
                    coid = course_id_from_anchor(anchor)
                    url = f"https://catalog.lsu.edu/preview_course_nopop.php?catoid={catalog_id}&coid={coid}" if coid else None
                    components.append({"code": code, "title": title, "credits": number(credits), "coid": coid, "url": url})
                    if coid:
                        course_ids.add(coid)
                if not components:
                    node_index += 1
                    continue
                alternatives.append(
                    {
                        "code": " + ".join(course["code"] for course in components),
                        "title": " + ".join(course["title"] for course in components),
                        "credits": sum(course["credits"] for course in components),
                        "coid": components[0]["coid"],
                        "url": components[0]["url"],
                        "components": components,
                    }
                )
                marker = course_item.find("sup")
                marker_text = clean(marker.get_text(" ", strip=True)) if marker else ""
                if marker_text.isdigit():
                    footnote = marker_text
                has_next_choice = bool(re.search(r"\bor\s*$", clean(course_item.get_text(" ", strip=True)), re.I))
                if not has_next_choice or node_index + 1 >= len(nodes):
                    break
                if "acalog-course" not in set(nodes[node_index + 1].get("class", [])):
                    break
                node_index += 1

            if len(alternatives) == 1:
                course = alternatives[0]
                items.append(
                    {
                        "id": slug(f"{course['code']}-{semester_number}-{len(items)}"),
                        "kind": "course",
                        **course,
                    }
                )
            else:
                codes = [course["code"] for course in alternatives]
                option_credits = [course["credits"] for course in alternatives]
                items.append(
                    {
                        "id": slug(f"{'-or-'.join(codes)}-{semester_number}-{len(items)}"),
                        "kind": "elective",
                        "label": " or ".join(codes),
                        "credits": min(option_credits),
                        "creditRange": (
                            f"{min(option_credits)}–{max(option_credits)}"
                            if min(option_credits) != max(option_credits)
                            else str(min(option_credits))
                        ),
                        "footnote": footnote,
                        "options": codes,
                        "alternatives": alternatives,
                        "description": "Choose one of the catalog-listed course alternatives.",
                    }
                )
            node_index += 1
            continue

        sup = item.find("sup")
        ref = clean(sup.get_text(" ", strip=True)) if sup else None
        for marker in item.find_all("sup"):
            marker.decompose()
        requirement = clean(item.get_text(" ", strip=True))
        credit_match = re.search(r"\((\d+(?:\.\d+)?(?:\s*-\s*\d+(?:\.\d+)?)?)\)\s*$", requirement)
        credits = number(credit_match.group(1)) if credit_match else 0
        label = re.sub(r"\s*\([^)]*\)\s*$", "", requirement).strip()
        items.append(
            {
                "id": slug(f"{label}-{semester_number}-{len(items)}"),
                "kind": classify_requirement(label),
                "label": label,
                "credits": credits,
                "footnote": ref if ref and ref.isdigit() else None,
            }
        )
        node_index += 1
    return {"number": semester_number, "items": items}, course_ids


def parse_footnotes(core: Tag) -> dict[str, dict]:
    result = {}
    current_key = None
    current_group = None
    for paragraph in core.find_all(["p", "li"], recursive=True):
        text = clean(paragraph.get_text(" ", strip=True))
        match = FOOTNOTE.match(text)
        if match:
            key, description = match.groups()
            current_key = key
            current_group = None
            result[key] = {
                "id": f"footnote-{key}",
                "name": clean(description.split(":", 1)[0]).title(),
                "description": description,
                "options": [],
                "groups": [],
            }
        elif current_key is None:
            continue

        strong = paragraph.find("strong")
        strong_text = clean(strong.get_text(" ", strip=True)) if strong else ""
        group_match = re.search(r"\bGROUP\W*([A-Z])\b", strong_text, re.I)
        if group_match:
            current_group = {
                "name": f"Group {group_match.group(1).upper()}",
                "description": text,
                "options": [],
            }
            result[current_key]["groups"].append(current_group)

        codes = []
        for anchor in paragraph.find_all("a"):
            code_match = COURSE_CODE.search(clean(anchor.get_text(" ", strip=True)))
            if code_match and code_match.group(1) not in codes:
                codes.append(code_match.group(1))
        if not codes:
            codes = list(dict.fromkeys(COURSE_CODE.findall(text)))
        for code in codes:
            if code not in result[current_key]["options"]:
                result[current_key]["options"].append(code)
            if current_group is not None and code not in current_group["options"]:
                current_group["options"].append(code)
    return result


def parse_program(html: str, meta: dict, catalog_id: str) -> tuple[dict, set[str]]:
    soup = BeautifulSoup(html, "html.parser")
    title_node = soup.select_one("#acalog-page-title")
    title = clean(title_node.get_text(" ", strip=True)) if title_node else meta["name"]
    concentrations, current, all_course_ids = [], None, set()
    cores = soup.select(".acalog-core")
    for core_index, core in enumerate(cores):
        heading = core.find(["h2", "h3", "h4", "h5"], recursive=False)
        heading_text = clean(heading.get_text(" ", strip=True)) if heading else ""
        if SEMESTER.match(heading_text):
            if current is None:
                current = {"id": "general", "name": "General curriculum", "semesters": [], "electiveGroups": [], "totalCredits": 0}
                concentrations.append(current)
            semester, course_ids = parse_semester(core, catalog_id)
            current["semesters"].append(semester)
            all_course_ids.update(course_ids)
            continue
        semester_total_match = SEMESTER_TOTAL.search(heading_text)
        if semester_total_match and current and current["semesters"]:
            current["semesters"][-1]["credits"] = number(semester_total_match.group(1))
            continue
        total_match = TOTAL.search(heading_text)
        if total_match and current:
            current["totalCredits"] = int(total_match.group(1))
            notes = parse_footnotes(core)
            current["electiveGroups"] = list(notes.values())
            for semester in current["semesters"]:
                for item in semester["items"]:
                    if item.get("footnote") in notes:
                        item["electiveGroupId"] = notes[item["footnote"]]["id"]
            continue

        if (
            not heading_text
            or heading_text.upper() == "CRITICAL REQUIREMENTS"
            or heading_text.lower() == "areas of concentration"
            or heading_text.lower().startswith("total semester hours")
        ):
            continue
        next_heading_text = ""
        for next_core in cores[core_index + 1:]:
            next_heading = next_core.find(["h2", "h3", "h4", "h5"], recursive=False)
            if next_heading:
                next_heading_text = clean(next_heading.get_text(" ", strip=True))
                break
        if next_heading_text.upper() == "CRITICAL REQUIREMENTS" or SEMESTER.match(next_heading_text):
            current = {
                "id": slug(heading_text),
                "name": heading_text,
                "semesters": [],
                "electiveGroups": [],
                "totalCredits": 0,
            }
            concentrations.append(current)
    concentrations = [value for value in concentrations if value["semesters"]]
    for concentration in concentrations:
        if not concentration["totalCredits"]:
            concentration["totalCredits"] = sum(item.get("credits", 0) for semester in concentration["semesters"] for item in semester["items"])
    return {**meta, "name": title, "concentrations": concentrations}, all_course_ids


def extract_em_field(container: Tag, label: str) -> str:
    """Read a Modern Campus metadata field without swallowing description text."""
    label_pattern = re.compile(rf"^{re.escape(label)}\.?\s*:", re.I)
    for emphasis in container.find_all("em"):
        value = clean(emphasis.get_text(" ", strip=True))
        if not label_pattern.search(value):
            continue
        parts = []
        inline_value = clean(label_pattern.sub("", value, count=1))
        if inline_value:
            parts.append(inline_value)
        sibling = emphasis.next_sibling
        while sibling is not None:
            if isinstance(sibling, NavigableString):
                if clean(str(sibling)):
                    break
                sibling = sibling.next_sibling
                continue
            if not isinstance(sibling, Tag) or sibling.name != "em":
                break
            sibling_text = clean(sibling.get_text(" ", strip=True))
            if re.match(r"^(Prereq|Coreq|Credit will|Repeatable|\d+\s+hrs?\.)", sibling_text, re.I):
                break
            if sibling_text:
                parts.append(sibling_text)
            sibling = sibling.next_sibling
        return clean(" ".join(parts))
    return ""


def parse_course(html: str, url: str, coid: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    heading = soup.select_one("#course_preview_title")
    title_text = clean(heading.get_text(" ", strip=True)) if heading else ""
    parsed = COURSE_LINE.match(title_text)
    code, title, credits = parsed.groups() if parsed else (title_text, title_text, "0")
    container = heading.parent if heading else soup
    prereq = extract_em_field(container, "Prereq")
    coreq = extract_em_field(container, "Coreq")
    return {"id": coid, "code": code, "title": title, "credits": number(credits), "prerequisites": prereq, "corequisites": coreq, "url": url}


def main() -> int:
    parser = argparse.ArgumentParser(description="Scrape LSU degree plans into catalog.json")
    parser.add_argument("--url", default=DEFAULT_INDEX)
    parser.add_argument("--output", default="dist/catalog.json")
    parser.add_argument("--program", action="append", help="Only scrape matching program name(s)")
    parser.add_argument("--limit", type=int, help="Limit programs for a quick run")
    parser.add_argument("--headed", action="store_true", help="Show the browser fallback")
    parser.add_argument("--skip-course-details", action="store_true")
    args = parser.parse_args()
    catalog_id = parse_qs(urlparse(args.url).query).get("catoid", ["35"])[0]
    output = Path(args.output)

    with CatalogFetcher(headed=args.headed) as fetcher:
        print(f"Reading degree index: {args.url}", file=sys.stderr)
        candidates = discover_programs(fetcher.get(args.url), args.url)
        if args.program:
            requested = [value.casefold() for value in args.program]
            candidates = [p for p in candidates if any(value in p["name"].casefold() for value in requested)]
        if args.limit:
            candidates = candidates[: args.limit]
        if not candidates:
            raise SystemExit("No matching bachelor's degree programs were found.")

        programs, course_ids, course_urls = [], set(), {}
        for index, meta in enumerate(candidates, 1):
            print(f"[{index}/{len(candidates)}] {meta['name']}", file=sys.stderr)
            program, linked_ids = parse_program(fetcher.get(meta["url"]), meta, catalog_id)
            if program["concentrations"]:
                programs.append(program)
                course_ids.update(linked_ids)
                for concentration in program["concentrations"]:
                    for semester in concentration["semesters"]:
                        for item in semester["items"]:
                            if item.get("coid") and item.get("url"):
                                course_urls[item["coid"]] = item["url"]
                            for alternative in item.get("alternatives", []):
                                if alternative.get("coid") and alternative.get("url"):
                                    course_urls[alternative["coid"]] = alternative["url"]
                                for component in alternative.get("components", []):
                                    if component.get("coid") and component.get("url"):
                                        course_urls[component["coid"]] = component["url"]

        courses = {}
        if not args.skip_course_details:
            for index, coid in enumerate(sorted(course_ids), 1):
                url = course_urls[coid]
                print(f"  course {index}/{len(course_ids)}: {coid}", file=sys.stderr)
                course = parse_course(fetcher.get(url), url, coid)
                courses[course["code"]] = course

    payload = {
        "schemaVersion": 2,
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "catalog": {"id": catalog_id, "source": args.url, "name": "LSU General Catalog"},
        "programs": programs,
        "courses": courses,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {len(programs)} programs and {len(courses)} course records to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
