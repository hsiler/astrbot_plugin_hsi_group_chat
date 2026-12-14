"""Zero-key live hot-topic and custom RSS/Atom feed fetcher for proactive chat."""

import asyncio
import json
import random
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass

USER_AGENT = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36'

BUILTIN_FEEDS = {
    'bilibili': ('B站热搜', 'https://s.search.bilibili.com/main/hotword'),
    'tieba': ('贴吧热议', 'https://tieba.baidu.com/hottopic/browse/topicList'),
    'zhihu': ('知乎热榜', 'https://api.zhihu.com/topstory/hot-lists/total?limit=15'),
}

# Lightweight filter to avoid dumping heavy politics, tragedies, or official notices into casual group chat.
_SKIP_RE = re.compile(
    r'(?:总书记|国家主席|国务院|外交部|国防部|政协|人大常委会|中央军委|领导人|政治局|党中央|'
    r'遇难|身亡|坠亡|自杀|凶杀|立案侦查|刑事拘留|判处死刑|一审宣判|法律责任|恐怖袭击|地震预警)',
    re.I,
)
_HTML_TAG_RE = re.compile(r'<[^>]+>')


@dataclass(frozen=True)
class FeedItem:
    source: str
    title: str
    summary: str = ''

    def format(self):
        title = ' '.join(self.title.split())[:72]
        summary = ' '.join(self.summary.split())[:70]
        if summary and summary != title:
            return f'[{self.source}] {title} —— {summary}'
        return f'[{self.source}] {title}'


def is_casual_topic(title, summary='', *, exclude_keywords=()):
    combined = f'{title} {summary}'
    if not title.strip() or _SKIP_RE.search(combined) is not None:
        return False
    lower = combined.casefold()
    for word in exclude_keywords:
        clean = str(word or '').strip().casefold()
        if clean and clean in lower:
            return False
    return True


def matches_prefer_keywords(title, summary='', prefer_keywords=()):
    if not prefer_keywords:
        return False
    lower = f'{title} {summary}'.casefold()
    return any(str(word or '').strip().casefold() in lower for word in prefer_keywords if str(word or '').strip())


def parse_bilibili(data):
    items = []
    for entry in (data.get('list') or ()):
        if not isinstance(entry, dict):
            continue
        title = str(entry.get('show_name') or entry.get('keyword') or '').strip()
        if title:
            items.append(FeedItem('B站热搜', title))
    return items


def parse_tieba(data):
    items = []
    topics = ((data.get('data') or {}).get('bang_topic') or {}).get('topic_list') or ()
    for entry in topics:
        if not isinstance(entry, dict):
            continue
        title = str(entry.get('topic_name') or '').strip()
        desc = str(entry.get('topic_desc') or '').strip()
        if title:
            items.append(FeedItem('贴吧热议', title, desc))
    return items


def parse_zhihu(data):
    items = []
    for entry in (data.get('data') or ()):
        target = entry.get('target') if isinstance(entry, dict) else None
        if not isinstance(target, dict):
            continue
        title = str(target.get('title') or '').strip()
        excerpt = str(target.get('excerpt') or '').strip()
        if title:
            items.append(FeedItem('知乎热榜', title, excerpt))
    return items


def _strip_ns(tag):
    return tag.rsplit('}', 1)[-1].lower() if isinstance(tag, str) else ''


def _child_text(node, names):
    for child in node:
        if _strip_ns(child.tag) in names:
            raw = ''.join(child.itertext())
            clean = _HTML_TAG_RE.sub(' ', raw)
            clean = ' '.join(clean.split()).strip()
            if clean:
                return clean
    return ''


def parse_rss_xml(xml_text, source_label='RSS订阅'):
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    label = source_label
    items = []
    root_name = _strip_ns(root.tag)
    if root_name == 'feed':
        feed_title = _child_text(root, {'title'})
        if feed_title:
            label = feed_title[:16]
        for entry in root:
            if _strip_ns(entry.tag) != 'entry':
                continue
            title = _child_text(entry, {'title'})
            summary = _child_text(entry, {'summary', 'content'})
            if title or summary:
                items.append(FeedItem(label, title or summary[:60], summary if title else ''))
    else:
        channel = next((child for child in root if _strip_ns(child.tag) == 'channel'), root)
        chan_title = _child_text(channel, {'title'})
        if chan_title:
            label = chan_title[:16]
        for node in channel:
            if _strip_ns(node.tag) != 'item':
                continue
            title = _child_text(node, {'title'})
            desc = _child_text(node, {'description', 'encoded'})
            if title or desc:
                items.append(FeedItem(label, title or desc[:60], desc if title else ''))
    return items[:15]


_PARSERS = {
    'bilibili': parse_bilibili,
    'tieba': parse_tieba,
    'zhihu': parse_zhihu,
}


def _http_get(url, timeout):
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/json, application/xml, text/xml, */*'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode('utf-8', 'ignore')


class TopicFeedFetcher:
    def __init__(self, *, cache_ttl=1800.0):
        self.cache_ttl = cache_ttl
        self._cache = {}

    def _fetch_sync(self, key, url, parser, timeout):
        now = time.monotonic()
        cached = self._cache.get(key)
        if cached is not None and now - cached[0] < self.cache_ttl:
            return cached[1]
        raw = _http_get(url, timeout)
        items = parser(raw)
        if items:
            self._cache[key] = (now, items)
        return items

    async def fetch_candidates(self, sources=(), custom_rss_urls=(), *, limit=5, exclude_titles=(),
                               prefer_keywords=(), exclude_keywords=(), timeout=4.0, rng=None):
        rng = rng if rng is not None else random
        tasks = []
        for name in sources:
            key = str(name or '').strip().lower()
            if key in BUILTIN_FEEDS:
                _, url = BUILTIN_FEEDS[key]
                parser = _PARSERS[key]
                tasks.append(asyncio.to_thread(self._fetch_sync, f'builtin:{key}', url, lambda raw, p=parser: p(json.loads(raw)), timeout))
        for url in custom_rss_urls:
            clean = str(url or '').strip()
            if clean.startswith(('http://', 'https://')):
                tasks.append(asyncio.to_thread(self._fetch_sync, f'rss:{clean}', clean, parse_rss_xml, timeout))
        if not tasks:
            return []
        results = await asyncio.gather(*tasks, return_exceptions=True)
        excluded = {t.strip().casefold() for t in exclude_titles if isinstance(t, str) and t.strip()}
        buckets = []
        for batch in results:
            if isinstance(batch, Exception) or not batch:
                continue
            filtered = [
                item for item in batch
                if is_casual_topic(item.title, item.summary, exclude_keywords=exclude_keywords)
                and item.title.strip().casefold() not in excluded
            ]
            if filtered:
                preferred = [item for item in filtered if matches_prefer_keywords(item.title, item.summary, prefer_keywords)]
                others = [item for item in filtered if item not in preferred]
                rng.shuffle(preferred)
                rng.shuffle(others)
                # Pop takes from the tail, so preferred items come first in round-robin selection.
                buckets.append([*others, *preferred])
        # Round-robin across sources so the LLM gets diverse options (e.g. Bilibili + Tieba + Zhihu + X RSS).
        picked = []
        seen = set()
        while buckets and len(picked) < limit:
            next_buckets = []
            for bucket in buckets:
                while bucket:
                    item = bucket.pop()
                    sig = item.title.strip().casefold()
                    if sig not in seen:
                        seen.add(sig)
                        picked.append(item)
                        break
                if bucket:
                    next_buckets.append(bucket)
                if len(picked) >= limit:
                    break
            buckets = next_buckets
        return picked


def format_feed_items(items):
    return [item.format() for item in items if isinstance(item, FeedItem)]
