"""Fetch a company's homepage (plus a services or about page) while respecting robots.txt."""

import html
import re
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

import requests

from common import CONFIG

USER_AGENT = CONFIG["website_fetching"]["user_agent"]
MAXIMUM_PAGE_BYTES = 1_000_000
# Words in a link's address that point to the extra pages we want.
EXTRA_PAGE_WORDS = ["service", "about"]


def fetch_page(url):
    """Return (final_url, page source), or ('', '') if the page cannot be read."""
    try:
        response = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=15)
        if not response.ok or "html" not in response.headers.get("Content-Type", ""):
            return "", ""
        return response.url, response.content[:MAXIMUM_PAGE_BYTES].decode("utf-8", errors="ignore")
    except requests.RequestException:
        return "", ""


def robots_rules(site_root):
    """Read the site's robots.txt. A missing robots.txt means everything is allowed."""
    rules = RobotFileParser()
    try:
        response = requests.get(urljoin(site_root, "/robots.txt"), headers={"User-Agent": USER_AGENT}, timeout=10)
        rules.parse(response.text.splitlines() if response.ok else [])
    except requests.RequestException:
        rules.parse([])
    return rules


def visible_text(source):
    """Strip scripts, styles and tags, leaving readable text on single-spaced lines."""
    without_code = re.sub(r"(?is)<(script|style|noscript|svg).*?</\1>", " ", source)
    text = html.unescape(re.sub(r"<[^>]+>", " ", without_code))
    return re.sub(r"\s+", " ", text).strip()


def extra_page_links(homepage_url, source, link_words):
    """Return the first same-site link whose address contains each word, if the homepage has one."""
    site_host = urlparse(homepage_url).netloc
    links = [urljoin(homepage_url, href) for href in re.findall(r'href="([^"#]+)"', source, re.I)]
    same_site_links = [link for link in links if urlparse(link).netloc == site_host]
    chosen_links = []
    for word in link_words:
        matching = [link for link in same_site_links if word in urlparse(link).path.lower()]
        if matching and matching[0] not in chosen_links:
            chosen_links.append(matching[0])
    return chosen_links


def read_site_pages(website, link_words):
    """Return (status, {url: page source}) for the homepage plus linked pages matching link_words.

    status is 'ok', 'blocked by robots.txt' or 'could not load'.
    """
    if "://" not in website:
        website = "https://" + website
    parsed = urlparse(website)
    rules = robots_rules(f"{parsed.scheme}://{parsed.netloc}")
    if not rules.can_fetch(USER_AGENT, website):
        return "blocked by robots.txt", {}

    homepage_url, homepage_source = fetch_page(website)
    if not homepage_source:
        return "could not load", {}

    pages = {homepage_url: homepage_source}
    for link in extra_page_links(homepage_url, homepage_source, link_words):
        if rules.can_fetch(USER_AGENT, link):
            _, extra_source = fetch_page(link)
            if extra_source:
                pages[link] = extra_source
    return "ok", pages


def read_site_text(website):
    """Return (status, text) for a site: homepage text plus any linked services/about page."""
    status, pages = read_site_pages(website, EXTRA_PAGE_WORDS)
    return status, "\n\n".join(f"[PAGE {url}]\n{visible_text(source)}" for url, source in pages.items())
