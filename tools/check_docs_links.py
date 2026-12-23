"""Validate authored links in the actual rendered Sphinx output."""

from html.parser import HTMLParser
from pathlib import Path
import sys
from urllib.error import HTTPError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen

from ci_paths import comparisons, git


class Page(HTMLParser):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.urls: set[str] = set()
        self.feed(path.read_text(encoding="utf-8"))

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if "id" in attrs:
            self.ids.add(attrs["id"])
        if tag in ("a", "link") and attrs.get("href"):
            self.urls.add(attrs["href"])
        if tag in ("img", "script") and attrs.get("src"):
            self.urls.add(attrs["src"])


def check_local_links(root: Path) -> tuple[list[str], set[str]]:
    # Exclude generated theme templates and browsable Python source pages.
    # Authored pages' links to those pages and resources are still checked.
    pages = {
        path: Page(path)
        for path in root.rglob("*.html")
        if not {"_static", "_modules"}.intersection(path.relative_to(root).parts)
    }
    errors = []
    external = set()
    if not pages or root / "index.html" not in pages:
        return ["Sphinx index.html or rendered documentation is missing"], external
    for path, page in pages.items():
        for href in sorted(page.urls):
            url = urlsplit(href)
            if url.scheme or url.netloc:
                if url.scheme in ("http", "https"):
                    external.add(href)
                continue
            destination = (
                (path.parent / unquote(url.path)).resolve() if url.path else path
            )
            if destination.is_dir():
                destination /= "index.html"
            if not destination.is_relative_to(root) or not destination.is_file():
                errors.append(f"{path.relative_to(root)}: missing target {href}")
            elif (
                url.fragment
                and destination in pages
                and unquote(url.fragment) not in pages[destination].ids
            ):
                errors.append(f"{path.relative_to(root)}: missing anchor {href}")
    return errors, external


def introduced_urls(
    external: set[str], revisions: list[tuple[str, str]] | None
) -> set[str]:
    if revisions is None:
        # Without a reliable baseline, validate all rendered external destinations.
        return external
    diff = "\n".join(
        git("diff", "--find-renames", "--unified=0", *compare, "--").decode(
            errors="replace"
        )
        for compare in revisions
    )
    additions = "\n".join(
        line[1:]
        for line in diff.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    )
    return {url for url in external if url in additions}


def check_external_links(urls: set[str]) -> list[str]:
    errors = []
    for url in sorted(urls):
        try:
            with urlopen(
                Request(url, headers={"User-Agent": "Zipline documentation CI"}),
                timeout=15,
            ) as response:
                if response.status >= 400:
                    errors.append(f"{url}: HTTP {response.status}")
        except HTTPError as exc:
            errors.append(f"{url}: HTTP {exc.code}")
            exc.close()
        except OSError as exc:
            errors.append(f"{url}: {exc}")
    return errors


def main(root: Path) -> int:
    errors, external = check_local_links(root.resolve())
    added = introduced_urls(external, comparisons())
    errors.extend(check_external_links(added))
    print(f"Checked rendered local links and {len(added)} new external destinations")
    for error in errors:
        print(error, file=sys.stderr)
    return bool(errors)


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
