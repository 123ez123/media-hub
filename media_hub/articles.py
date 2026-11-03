"""选题通过之后、写稿之前，把原文抓下来。离线只读 fixtures 和本地缓存。"""

from __future__ import annotations

import hashlib
import json
import re
from urllib.parse import urlsplit

from media_hub import USER_AGENT
from media_hub import net
from media_hub.context import App
from media_hub.util import canonical_url

TEXT_LIMIT = 8000


def article_hash(url: str) -> str:
    basis = canonical_url(url) or (url or "").strip()
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def fetch_article(app: App, url: str, *, summary: str = "") -> dict:
    """返回 text、key_facts、status（ok 或 missing）。失败不抛给流水线。"""
    url = (url or "").strip()
    if not url:
        return _missing(url)
    cached = _read_cache(app, url)
    if cached:
        return cached
    if app.settings().get("offline", True):
        fixture = _read_fixture(app, url)
        if fixture:
            _write_cache(app, url, fixture)
            return fixture
        return _missing(url)
    loaded = _fetch_live(url, summary)
    _write_cache(app, url, loaded)
    return loaded


def extract_html(html: str) -> str:
    if not html or not html.strip():
        return ""
    cleaned = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", html)
    cleaned = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", cleaned)
    try:
        import trafilatura

        text = trafilatura.extract(cleaned, include_comments=False, include_tables=False) or ""
        if text.strip():
            return text.strip()
    except Exception:
        pass
    text = re.sub(r"(?s)<[^>]+>", " ", cleaned)
    return re.sub(r"\s+", " ", text).strip()


def key_facts_from(text: str, limit: int = 5) -> list[str]:
    parts = [part.strip() for part in re.split(r"[。！？\n]", text or "") if part.strip()]
    numbered = [part for part in parts if re.search(r"\d", part)]
    plain = [part for part in parts if part not in numbered]
    facts = []
    for part in numbered + plain:
        if len(part) < 6:
            continue
        facts.append(part[:80])
        if len(facts) >= limit:
            break
    return facts


def _missing(url: str) -> dict:
    return {"url": url, "status": "missing", "text": "", "key_facts": [], "via": ""}


def html_title(html: str) -> str:
    match = re.search(r"(?is)<title[^>]*>(.*?)</title>", html or "")
    if not match:
        return ""
    text = re.sub(r"<[^>]+>", " ", match.group(1))
    text = text.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
    text = re.sub(r"\s+", " ", text).strip()
    return text[:120]


def _ok(url: str, text: str, via: str, title: str = "") -> dict:
    clipped = (text or "").strip()[:TEXT_LIMIT]
    return {
        "url": url,
        "status": "ok",
        "title": (title or "").strip(),
        "text": clipped,
        "key_facts": key_facts_from(clipped),
        "via": via,
    }


def _cache_paths(app: App, url: str):
    digest = article_hash(url)
    folder = app.home / "data" / "articles"
    return digest, folder / f"{digest}.txt", folder / f"{digest}.json"


def _read_cache(app: App, url: str) -> dict | None:
    _digest, _txt, meta = _cache_paths(app, url)
    if not meta.exists():
        return None
    data = json.loads(meta.read_text(encoding="utf-8"))
    if data.get("status") not in {"ok", "missing"}:
        return None
    return data


def _read_fixture(app: App, url: str) -> dict | None:
    digest = article_hash(url)
    text_path = app.home / "fixtures" / "articles" / f"{digest}.txt"
    meta_path = app.home / "fixtures" / "articles" / f"{digest}.json"
    if meta_path.exists():
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        data.setdefault("url", url)
        data.setdefault("status", "ok")
        data.setdefault("key_facts", key_facts_from(data.get("text") or ""))
        return data
    if text_path.exists():
        return _ok(url, text_path.read_text(encoding="utf-8"), "fixture")
    return None


def _write_cache(app: App, url: str, payload: dict) -> None:
    digest, txt, meta = _cache_paths(app, url)
    folder = txt.parent
    folder.mkdir(parents=True, exist_ok=True)
    body = payload.get("text") or ""
    facts = "\n".join(f"- {fact}" for fact in payload.get("key_facts") or [])
    txt.write_text(
        f"status: {payload.get('status')}\nurl: {url}\n\n要点:\n{facts}\n\n正文:\n{body}\n",
        encoding="utf-8",
    )
    stored = dict(payload)
    stored["hash"] = digest
    meta.write_text(json.dumps(stored, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _is_x(url: str) -> bool:
    host = urlsplit(url).netloc.lower()
    return host.endswith("x.com") or host.endswith("twitter.com")


def _status_id(url: str) -> str:
    match = re.search(r"/status/(\d+)", url)
    return match.group(1) if match else ""


def _fetch_live(url: str, summary: str) -> dict:
    del summary
    if _is_x(url):
        text = _fetch_tweet(url)
        if text:
            return _ok(url, text, "fxtwitter")
        return _missing(url)
    try:
        response = net.http_exchange(
            url,
            method="GET",
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            timeout=15,
        )
    except Exception:
        return _missing(url)
    if int(response.get("status") or 0) != 200:
        return _missing(url)
    body = response.get("body") or ""
    text = extract_html(body)
    if not text:
        return _missing(url)
    return _ok(url, text, "html", title=html_title(body))


def _fetch_tweet(url: str) -> str:
    status = _status_id(url)
    if not status:
        return ""
    user = ""
    parts = [part for part in urlsplit(url).path.split("/") if part and part != "status"]
    if parts:
        user = parts[0]
    candidates = [
        f"https://api.fxtwitter.com/status/{status}",
        f"https://api.vxtwitter.com/Twitter/status/{status}",
    ]
    if user and user not in {"i", "intent"}:
        candidates.insert(0, f"https://api.fxtwitter.com/{user}/status/{status}")
    for endpoint in candidates:
        try:
            response = net.http_exchange(
                endpoint,
                method="GET",
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=15,
            )
        except Exception:
            continue
        if int(response.get("status") or 0) != 200:
            continue
        try:
            data = json.loads(response.get("body") or "{}")
        except json.JSONDecodeError:
            continue
        tweet = data.get("tweet") if isinstance(data.get("tweet"), dict) else data
        text = _tweet_text(tweet or {})
        if text:
            return text
    return ""


def _tweet_text(tweet: dict) -> str:
    text = (tweet.get("text") or tweet.get("full_text") or "").strip()
    quote = tweet.get("quote") or tweet.get("quoted_tweet") or tweet.get("quoted_status") or ""
    quoted = ""
    if isinstance(quote, dict):
        quoted = (quote.get("text") or quote.get("full_text") or "").strip()
    elif isinstance(quote, str):
        quoted = quote.strip()
    if quoted and quoted not in text:
        text = f"{text}\n引用：{quoted}".strip()
    return text
