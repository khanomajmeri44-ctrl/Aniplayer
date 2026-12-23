"""Keep icon-only download links attached to a single identifiable listing row."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from .network import SafeLinkParser


class ListingParser(SafeLinkParser):
    def __init__(self, page_url: str):
        super().__init__()
        self.page_url = page_url
        self.host = urlsplit(page_url).hostname
        self.row: int | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr" and self.host == "nyaa.si":
            self.row = len(self.links)
        super().handle_starttag(tag, attrs)

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if tag != "tr" or self.row is None:
            return
        start, self.row = self.row, None
        row = self.links[start:]
        details = set()
        downloads = []
        magnets = []
        for index, (href, label) in enumerate(row, start):
            url = urlsplit(urljoin(self.page_url, href))
            if url.scheme == "magnet":
                magnets.append(index)
            elif url.hostname == self.host:
                match = re.fullmatch(r"/view/(\d+)", url.path)
                if match and label and not url.fragment:
                    details.add((match[1], label))
                torrent = re.fullmatch(r"/download/(\d+)\.torrent", url.path)
                if torrent:
                    downloads.append((index, torrent[1]))
        if len(details) != 1 or len(magnets) > 1:
            return
        identifier, title = details.pop()
        if any(other != identifier for _, other in downloads):
            return
        for index in magnets + [i for i, _ in downloads]:
            href, label = self.links[index]
            if not label:
                self.links[index] = (href, title)
