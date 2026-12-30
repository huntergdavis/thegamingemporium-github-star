#!/usr/bin/env python3
"""Star GitHub repositories linked from The Gaming Emporium's Recent Additions page.

The site renders the whole "Recent Additions" catalogue in one HTML document and
paginates it client-side (currently 50 cards per page).  This script follows the
first page (or more with --pages), follows each card link, discovers GitHub
repository links (directly or on the linked page), and stars missing repos.

Safety: this script can only read the user's stars and PUT new stars.  It never removes a star.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

VERSION = "1.0.0"
DEFAULT_SOURCE = "https://thegamingemporium.com/recent/"
DEFAULT_PAGE_SIZE = 50
DEFAULT_WORKERS = 6
DEFAULT_TIMEOUT = 20
DEFAULT_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_SOURCE_MAX_BYTES = 32 * 1024 * 1024
USER_AGENT = (
    "thegamingemporium-github-star/1.0 "
    "(+https://github.com/huntergdavis/thegamingemporium-github-star)"
)

VOID_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
}

# Paths on github.com that are not user/org accounts.
RESERVED_OWNERS = {
    "about", "account", "apps", "blog", "business", "codespaces", "collections",
    "contact", "copilot", "customer-stories", "dashboard", "developer", "docs",
    "education", "enterprise", "events", "explore", "features", "gist", "github",
    "issues", "join", "login", "marketplace", "models", "new", "notifications",
    "open-source", "organizations", "orgs", "pricing", "privacy", "pulls",
    "readme", "releases", "search", "security", "settings", "site",
    "site-policy", "sponsors", "stars", "team", "teams", "terms", "topics",
    "trending", "users", "welcome",
}

OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")
REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


class FetchError(Exception):
    """Raised when an HTTP page cannot be fetched."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def attrs_dict(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in attrs:
        if value is None:
            value = ""
        if key == "class" and key in out:
            out[key] = out[key] + " " + value
        else:
            out[key] = value
    return out


def fetch_url(
    url: str,
    timeout: int = DEFAULT_TIMEOUT,
    max_bytes: int = DEFAULT_MAX_BYTES,
) -> tuple[int, str, str]:
    """Fetch a page and return (status, text, final_url)."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status < 200 or status >= 300:
                raise FetchError(f"HTTP {status} for {url}")
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raw = raw[:max_bytes]
            encoding = (resp.headers.get("Content-Encoding") or "").lower()
            try:
                if "gzip" in encoding:
                    raw = gzip.decompress(raw)
                elif "deflate" in encoding:
                    raw = zlib.decompress(raw)
            except (OSError, zlib.error):
                pass
            charset = resp.headers.get_content_charset() or "utf-8"
            text = raw.decode(charset, errors="replace")
            return status, text, resp.geturl()
    except urllib.error.HTTPError as exc:
        raise FetchError(f"HTTP {exc.code} for {url}") from exc
    except FetchError:
        raise
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise FetchError(f"{exc} for {url}") from exc


class RecentPageParser(HTMLParser):
    """Parse card links and page size from the Recent Additions HTML."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.page_size: int | None = None
        self.cards: list[dict[str, Any]] = []
        self._stack: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = attrs_dict(attrs)
        tag = tag.lower()
        classes = set(ad.get("class", "").split())

        if self.page_size is None and ad.get("data-page-size"):
            try:
                value = int(ad["data-page-size"])
                if value > 0:
                    self.page_size = value
            except ValueError:
                pass

        parent = self._stack[-1] if self._stack else {"card": None, "link": None}
        card = parent["card"]
        link = parent["link"]

        if tag == "div" and "game-card" in classes:
            card = {
                "id": ad.get("data-favourite-id", "").strip(),
                "title": ad.get("data-title", "").strip(),
                "date_added": ad.get("data-date-added", "").strip(),
                "url": "",
                "has_image": False,
                "reason": "",
            }
            self.cards.append(card)
            link = None

        if tag == "a" and "game-card__link" in classes and card is not None:
            link = card
            href = ad.get("href", "").strip()
            if href:
                card["url"] = href
            if not card["id"]:
                card["id"] = ad.get("data-game-id", "").strip()

        if tag == "img" and link is not None:
            link["has_image"] = True
            if not card.get("title") and ad.get("alt"):
                card["title"] = ad.get("alt", "").strip()

        self._stack.append({"tag": tag, "card": card, "link": link})
        if tag in VOID_TAGS:
            self._stack.pop()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx]["tag"] == tag:
                del self._stack[idx:]
                return

    def usable_cards(self) -> list[dict[str, Any]]:
        """Return cards in page order, filling in stable ids and filtering bad rows."""
        out: list[dict[str, Any]] = []
        for idx, card in enumerate(self.cards):
            url = (card.get("url") or "").strip()
            if not url:
                continue
            item = dict(card)
            if not item.get("id"):
                item["id"] = "url:" + hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
            if not item.get("title"):
                item["title"] = item["id"]
            item["position"] = idx
            out.append(item)
        return out


class AnchorHrefParser(HTMLParser):
    """Collect href attributes only from real anchor elements."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() not in {"a", "area"}:
            return
        for key, value in attrs:
            if key.lower() == "href" and value:
                self.hrefs.append(value)
                break

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)


def github_repo_from_url(url: str) -> str | None:
    """Return canonical owner/repo for a github.com repository URL."""
    if not url:
        return None
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"}:
        return None
    host = parts.netloc.lower().split(":")[0]
    if host not in {"github.com", "www.github.com"}:
        return None
    segments = [urllib.parse.unquote(s) for s in parts.path.split("/") if s]
    if len(segments) < 2:
        return None
    owner, repo = segments[0], segments[1]
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not owner or not repo:
        return None
    if owner.lower() in RESERVED_OWNERS:
        return None
    if "/" in owner or "/" in repo:
        return None
    if not OWNER_RE.match(owner) or not REPO_RE.match(repo):
        return None
    return f"{owner}/{repo}"


def extract_github_repos_from_html(html_text: str, base_url: str) -> list[str]:
    """Extract unique GitHub repo links from anchors in an HTML page."""
    parser = AnchorHrefParser()
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:
        pass
    seen: set[str] = set()
    repos: list[str] = []
    for href in parser.hrefs:
        href = href.strip()
        if not href or href.startswith("#") or href.lower().startswith("javascript:"):
            continue
        absolute = urllib.parse.urljoin(base_url, href)
        repo = github_repo_from_url(absolute)
        if repo and repo.lower() not in seen:
            seen.add(repo.lower())
            repos.append(repo)
    return repos


def select_cards(cards: list[dict[str, Any]], page_size: int, pages: int) -> list[dict[str, Any]]:
    """Select the requested client-side pagination pages from the full card list."""
    if not cards:
        return []
    if pages <= 0:
        return list(cards)
    return list(cards[: max(1, page_size) * pages])


def card_key(card: dict[str, Any]) -> str:
    return str(card["id"])


def order_entries(cards: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {
            "id": str(card.get("id", "")),
            "url": str(card.get("url", "")),
            "title": str(card.get("title", "")),
            "date_added": str(card.get("date_added", "")),
        }
        for card in cards
    ]


def order_hash(order: list[dict[str, Any]]) -> str:
    payload = [[x.get("id", ""), x.get("url", "")] for x in order]
    return hashlib.sha256(
        json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def is_card_processed(state: dict[str, Any], card: dict[str, Any]) -> bool:
    done = state.get("processed_cards", {}).get(card_key(card))
    return bool(done and done.get("status") == "ok" and done.get("url") == card["url"])


def empty_state(source_url: str) -> dict[str, Any]:
    return {
        "version": 1,
        "source_url": source_url,
        "updated_at": None,
        "last_order": [],
        "last_order_hash": None,
        "processed_cards": {},
        "processed_pages": {},
        "starred": {},
        "last_report": None,
    }


def load_state(path: Path, source_url: str) -> dict[str, Any]:
    if not path.exists():
        return empty_state(source_url)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read state file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise RuntimeError(f"state file {path} is not a JSON object")
    if data.get("version") != 1:
        raise RuntimeError(f"unsupported state version in {path}: {data.get('version')!r}")
    for key in ("processed_cards", "processed_pages", "starred"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    if not isinstance(data.get("last_order"), list):
        data["last_order"] = []
    data.setdefault("source_url", source_url)
    return data


def save_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = utc_now()
    payload = json.dumps(state, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


class GitHubClient:
    """Small gh-CLI wrapper with read-only star check and PUT-only starring."""

    def __init__(self, gh_bin: str = "gh") -> None:
        self.gh_bin = gh_bin

    def _run(self, args: list[str], timeout: int = 120) -> str:
        cmd = [self.gh_bin] + args
        try:
            proc = subprocess.run(
                cmd, text=True, capture_output=True, timeout=timeout, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"gh command failed to run: {exc}") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise RuntimeError(f"gh {' '.join(args[:4])} failed (exit {proc.returncode}): {detail}")
        return proc.stdout

    def get_starred(self) -> dict[str, str]:
        out = self._run(
            ["api", "--paginate", "--jq", ".[].full_name", "user/starred?per_page=100"],
            timeout=180,
        )
        result: dict[str, str] = {}
        for line in out.splitlines():
            name = line.strip()
            if name:
                result[name.lower()] = name
        return result

    def star(self, repo: str) -> None:
        # Only method used for mutation is PUT /user/starred/{owner}/{repo}.
        self._run(["api", "--method", "PUT", f"user/starred/{repo}"], timeout=60)


def find_gh_bin(argv_value: str | None) -> str:
    candidate = argv_value or os.environ.get("GH_BIN") or "gh"
    if os.path.sep in candidate:
        return candidate
    found = shutil.which(candidate)
    if not found:
        raise RuntimeError("gh CLI not found in PATH (set GH_BIN or PATH)")
    return found


def print_summary(report: dict[str, Any]) -> None:
    print("=== The Gaming Emporium GitHub Star ===")
    print(f"time: {report['timestamp']}")
    print(f"source: {report['source_url']}")
    print(
        f"cards: total={report['cards_total']} page_size={report['page_size']} "
        f"pages={report['pages']} selected={report['cards_selected']}"
    )
    print(
        f"cached order: changed={report['order_changed']} "
        f"new_on_first_page={report['new_on_first_page']} "
        f"removed_from_first_page={report['removed_from_first_page']}"
    )
    print(
        f"new cards processed: {report['new_cards']} "
        f"(external pages fetched={report['external_fetched']} "
        f"cached={report['external_cached']} errors={report['external_errors']})"
    )
    print(
        f"repos discovered: {report['repos_discovered']} "
        f"already_starred={report['already_starred']} "
        f"newly_starred={report['newly_starred']} "
        f"dry_run={report['dry_run']}"
    )
    if report.get("errors"):
        print(f"warnings: {len(report['errors'])}")
        for err in report["errors"][:20]:
            print(f"  WARN {err}")
    print(f"state: {report['state_file']}")


def run(args: argparse.Namespace) -> int:
    source_url = args.source_url
    dry_run = bool(args.dry_run or args.no_gh)
    state_path = Path(args.state_file).expanduser()
    state = load_state(state_path, source_url)

    status, html, final_url = fetch_url(
        source_url, timeout=args.timeout, max_bytes=DEFAULT_SOURCE_MAX_BYTES
    )
    parser = RecentPageParser()
    parser.feed(html)
    parser.close()
    cards = parser.usable_cards()

    page_size = args.page_size or parser.page_size or DEFAULT_PAGE_SIZE
    selected = select_cards(cards, page_size, args.pages)
    first_page = select_cards(cards, page_size, 1)

    prev_order = state.get("last_order", [])
    current_order = order_entries(first_page)
    current_hash = order_hash(current_order)
    prev_ids = [(x.get("id", ""), x.get("url", "")) for x in prev_order]
    curr_ids = [(x["id"], x["url"]) for x in current_order]
    order_changed = current_hash != state.get("last_order_hash") or curr_ids != prev_ids
    prev_set = set(prev_ids)
    curr_set = set(curr_ids)
    new_on_first_page = sum(1 for item in curr_ids if item not in prev_set)
    removed_first = sum(1 for item in prev_ids if item not in curr_set)

    print(
        f"source {final_url} cards={len(cards)} page_size={page_size} "
        f"pages={args.pages} selected={len(selected)}"
    )
    print(
        f"cached order: changed={order_changed} new_on_first_page={new_on_first_page} "
        f"removed_from_first_page={removed_first} prev_hash={state.get('last_order_hash')} "
        f"current_hash={current_hash}"
    )

    to_process: list[dict[str, Any]] = []
    for card in selected:
        if is_card_processed(state, card):
            continue
        to_process.append(card)
    print(f"new/unprocessed cards in selected page(s): {len(to_process)}")

    errors: list[str] = []
    processed_pages = state["processed_pages"]

    # Pre-fetch previously unseen external pages for new cards in parallel.
    external_urls: list[str] = []
    for card in to_process:
        url = card["url"]
        repo = github_repo_from_url(url)
        if repo:
            continue
        host = urllib.parse.urlsplit(url).netloc.lower()
        if host in {"github.com", "www.github.com"}:
            # Non-repository GitHub links (e.g. org/user profiles) are skipped
            # rather than scraping potentially unrelated repositories.
            continue
        cached = processed_pages.get(url)
        if cached and cached.get("status") == "ok":
            continue
        if url not in external_urls:
            external_urls.append(url)

    fetched: dict[str, dict[str, Any]] = {}
    if external_urls:
        print(f"fetching {len(external_urls)} external page(s) with {args.workers} worker(s)")
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            futures = {
                pool.submit(fetch_url, url, args.timeout):
                    url for url in external_urls
            }
            for future in concurrent.futures.as_completed(futures):
                url = futures[future]
                try:
                    http_status, body, page_final = future.result()
                    repos = extract_github_repos_from_html(body, url)
                    fetched[url] = {
                        "ok": True,
                        "http_status": http_status,
                        "final_url": page_final,
                        "repos": repos,
                    }
                except Exception as exc:  # noqa: BLE001 - report page errors in summary
                    fetched[url] = {"ok": False, "error": str(exc)}

    gh: GitHubClient | None = None
    existing_stars: dict[str, str] = {}
    if not args.no_gh and to_process:
        gh_bin = find_gh_bin(args.gh_bin)
        gh = GitHubClient(gh_bin)
        existing_stars = gh.get_starred()
        for low, name in existing_stars.items():
            state["starred"].setdefault(name, "existing")

    stats = {
        "new_cards": 0,
        "external_fetched": 0,
        "external_cached": 0,
        "external_errors": 0,
        "repos_discovered": 0,
        "already_starred": 0,
        "newly_starred": 0,
    }
    discovered: dict[str, str] = {}

    for card in to_process:
        key = card_key(card)
        url = card["url"]
        repos: list[str] = []
        repos_source = "direct"
        repo = github_repo_from_url(url)
        if repo:
            repos = [repo]
            repos_source = f"direct github link {url}"
        else:
            host = urllib.parse.urlsplit(url).netloc.lower()
            if host in {"github.com", "www.github.com"}:
                card["reason"] = "non-repository GitHub link (skipped)"
                print(f"SKIP {key}: {card['reason']} {url}")
                if not dry_run:
                    state["processed_cards"][key] = {
                        "url": url,
                        "title": card.get("title", ""),
                        "date_added": card.get("date_added", ""),
                        "status": "ok",
                        "repos": [],
                        "reason": card["reason"],
                        "processed_at": utc_now(),
                    }
                    save_state(state_path, state)
                stats["new_cards"] += 1
                continue
            cached = processed_pages.get(url)
            if cached and cached.get("status") == "ok":
                repos = list(cached.get("repos", []))
                stats["external_cached"] += 1
                repos_source = f"cached page {url}"
            elif url in fetched and fetched[url].get("ok"):
                entry = fetched[url]
                repos = list(entry["repos"])
                stats["external_fetched"] += 1
                repos_source = f"fetched page {url}"
                if not dry_run:
                    processed_pages[url] = {
                        "status": "ok",
                        "http_status": entry["http_status"],
                        "final_url": entry["final_url"],
                        "repos": repos,
                        "fetched_at": utc_now(),
                    }
            else:
                entry = fetched.get(url, {})
                err = entry.get("error", "page was not fetched")
                stats["external_errors"] += 1
                errors.append(f"{key} ({url}): {err}")
                print(f"WARN {key}: could not fetch {url}: {err}")
                continue

        stats["new_cards"] += 1
        print(f"CARD {key} -> {', '.join(repos) if repos else '(no GitHub repo link)'} [{repos_source}]")

        for item in repos:
            discovered[item.lower()] = item
            stats["repos_discovered"] += 1
            low = item.lower()
            if low in existing_stars:
                stats["already_starred"] += 1
                print(f"  already starred: {existing_stars[low]}")
                continue
            if dry_run:
                stats["newly_starred"] += 1
                print(f"  would star: {item}")
                continue
            assert gh is not None
            gh.star(item)
            existing_stars[low] = item
            state["starred"][item] = utc_now()
            stats["newly_starred"] += 1
            print(f"  STARRED: {item}")

        if not dry_run:
            state["processed_cards"][key] = {
                "url": url,
                "title": card.get("title", ""),
                "date_added": card.get("date_added", ""),
                "status": "ok",
                "repos": repos,
                "processed_at": utc_now(),
            }
            save_state(state_path, state)

    report = {
        "timestamp": utc_now(),
        "source_url": final_url,
        "cards_total": len(cards),
        "page_size": page_size,
        "pages": args.pages,
        "cards_selected": len(selected),
        "order_changed": order_changed,
        "new_on_first_page": new_on_first_page,
        "removed_from_first_page": removed_first,
        "previous_order_hash": state.get("last_order_hash"),
        "current_order_hash": current_hash,
        "dry_run": dry_run,
        "state_file": str(state_path),
        "repos_discovered_unique": len(discovered),
        "errors": errors,
        **stats,
    }
    state["last_order"] = current_order
    state["last_order_hash"] = current_hash
    state["last_report"] = report
    if not dry_run:
        save_state(state_path, state)

    print_summary(report)
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Star GitHub repos linked from The Gaming Emporium Recent Additions."
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    parser.add_argument("--source-url", default=DEFAULT_SOURCE)
    parser.add_argument(
        "--state-file",
        default=os.path.expanduser("~/.local/state/tge-github-star/state.json"),
    )
    parser.add_argument(
        "--pages",
        type=int,
        default=1,
        help="Number of client-side pagination pages to process (default: 1; 0 = all)",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=None,
        help="Override page size instead of reading data-page-size from the site (default: site value)",
    )
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    parser.add_argument("--timeout", type=int, default=DEFAULT_TIMEOUT)
    parser.add_argument("--gh-bin", default=None, help="Path to gh CLI (default: GH_BIN or gh)")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch and report what would be starred, without starring or writing state",
    )
    parser.add_argument(
        "--no-gh",
        action="store_true",
        help="Do not call gh at all; report discovered repos only (implies no state writes)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return run(args)
    except Exception as exc:  # noqa: BLE001 - top-level CLI error path
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
