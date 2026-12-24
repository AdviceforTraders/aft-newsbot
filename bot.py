#!/usr/bin/env python3
"""Trading Labs: Discord news bot.

Each run (every 15 minutes on GitHub Actions):
  1. pulls the latest crypto + stock market headlines from public RSS feeds,
  2. skips anything already posted (state.json),
  3. optionally adds a short "why it matters" line written by Claude,
  4. posts each headline to Discord as a branded card,
  5. posts a crypto price alert when BTC / ETH / SOL move a lot in 24h,
  6. once a day, posts a morning market brief,
  7. every few hours, posts a lesson or conversation starter (community.json), one channel at a time.

Run locally without posting:  python3 bot.py --dry-run
"""
import argparse
import email.utils
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

# --------------------------------------------------------------------------- settings
FEEDS = {
    "crypto": [
        ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
        ("Cointelegraph", "https://cointelegraph.com/rss"),
        ("Decrypt", "https://decrypt.co/feed"),
    ],
    "stocks": [
        ("CNBC Markets", "https://www.cnbc.com/id/20910258/device/rss/rss.html"),
        ("CNBC Finance", "https://www.cnbc.com/id/10000664/device/rss/rss.html"),
        ("MarketWatch", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
        ("Investing.com", "https://www.investing.com/rss/news_25.rss"),
    ],
}
CATEGORY_STYLE = {   # embed colour + label per channel
    "crypto": (0xF7931A, "🪙 CRYPTO"),
    "stocks": (0x2ECC71, "📈 STOCKS"),
}
COINS = {"bitcoin": "BTC", "ethereum": "ETH", "solana": "SOL"}

MAX_POSTS_PER_CATEGORY = int(os.getenv("MAX_POSTS_PER_CATEGORY", "4"))   # per run, so a busy news hour doesn't flood the channel
MAX_AGE_HOURS = float(os.getenv("MAX_AGE_HOURS", "6"))                  # ignore older stories
ALERT_PCT = float(os.getenv("ALERT_PCT", "5"))                           # 24h move that triggers a price alert
ALERT_COOLDOWN_H = 12
BRIEF_HOUR_UTC = int(os.getenv("BRIEF_HOUR_UTC", "13"))                  # 13 UTC = 8am New York
# Only headlines containing one of these words are posted (empty = post everything).
KEYWORDS = [k.strip().lower() for k in os.getenv("KEYWORDS", "").split(",") if k.strip()]

BOT_NAME = os.getenv("BOT_NAME", "Trading Labs")
LOGO_URL = os.getenv("LOGO_URL", "") or "https://raw.githubusercontent.com/AdviceforTraders/aft-newsbot/main/logo-tradinglabs.png"
ALERT_ROLE_ID = os.getenv("ALERT_ROLE_ID", "").strip()                   # Discord role pinged on price alerts (optional)
FOOTER = "Trading Labs • News only, not financial advice"
MODEL = "claude-opus-5-5"
COMMUNITY_EVERY_H = float(os.getenv("COMMUNITY_EVERY_H", "") or 3)       # hours between lessons / conversation starters
COMMUNITY_ORDER = ["learn", "general", "questions", "setups"]            # one post per slot, taking turns
FORUMS = {"questions", "setups"}                                         # forum channels: each post opens a new thread
COMMUNITY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "community.json")
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
UA = "Mozilla/5.0 (compatible; AFT-newsbot/1.0)"


def webhook_for(kind):
    """Webhook URL per channel; anything unset falls back to DISCORD_WEBHOOK."""
    default = os.getenv("DISCORD_WEBHOOK", "")
    return {
        "crypto": os.getenv("DISCORD_WEBHOOK_CRYPTO", default),
        "stocks": os.getenv("DISCORD_WEBHOOK_STOCKS", default),
        "alerts": os.getenv("DISCORD_WEBHOOK_ALERTS", os.getenv("DISCORD_WEBHOOK_CRYPTO", default)),
        "brief": os.getenv("DISCORD_WEBHOOK_BRIEF", default or os.getenv("DISCORD_WEBHOOK_STOCKS", "")),
        # community channels never fall back: without their own webhook they are skipped
        "learn": os.getenv("DISCORD_WEBHOOK_LEARN", ""),
        "general": os.getenv("DISCORD_WEBHOOK_GENERAL", ""),
        "questions": os.getenv("DISCORD_WEBHOOK_QUESTIONS", ""),
        "setups": os.getenv("DISCORD_WEBHOOK_SETUPS", ""),
    }[kind]


# --------------------------------------------------------------------------- helpers
def now():
    return datetime.now(timezone.utc)


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def clean(text, limit=400):
    text = html.unescape(re.sub(r"<[^>]+>", " ", text or ""))
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def parse_date(s):
    if not s:
        return None
    try:
        d = email.utils.parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_state(state):
    state["seen"] = state.get("seen", [])[-3000:]
    state["recent"] = [r for r in state.get("recent", []) if parse_date(r["date"]) and parse_date(r["date"]) > now() - timedelta(hours=30)]
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=1, sort_keys=True)


# --------------------------------------------------------------------------- news
def fetch_feed(source, url):
    items = []
    try:
        root = ET.fromstring(http_get(url))
    except Exception as e:  # one broken feed must not stop the others
        print(f"  ! {source}: {e}", file=sys.stderr)
        return items
    atom = "{http://www.w3.org/2005/Atom}"
    nodes = root.findall(".//item") or root.findall(f".//{atom}entry")
    for it in nodes:
        def get(tag):
            el = it.find(tag)
            if el is None:
                el = it.find(atom + tag)
            return el
        title = clean((get("title").text if get("title") is not None else ""), 250)
        link_el = get("link")
        link = (link_el.text or link_el.get("href", "")).strip() if link_el is not None else ""
        guid_el = get("guid")
        date_el = get("pubDate") if get("pubDate") is not None else get("updated")
        desc_el = get("description") if get("description") is not None else get("summary")
        if not title or not link:
            continue
        image = feed_image(it)
        items.append({
            "id": (guid_el.text.strip() if guid_el is not None and guid_el.text else link),
            "title": title,
            "link": link,
            "source": source,
            "desc": clean(desc_el.text if desc_el is not None else "", 350),
            "date": parse_date(date_el.text if date_el is not None else ""),
            "image": image,
        })
    return items


IMAGE_BASE = "https://raw.githubusercontent.com/AdviceforTraders/aft-newsbot/main/cards/"
SOURCE_CARDS = {   # our own branded picture per site (cards/ folder)
    "CoinDesk": "coindesk", "Cointelegraph": "cointelegraph", "Decrypt": "decrypt",
    "CNBC Markets": "cnbc", "CNBC Finance": "cnbc", "MarketWatch": "marketwatch", "Investing.com": "investing",
}
ALWAYS_CARD = {"MarketWatch"}   # these sites always get our card instead of their photo

MEDIA = "{http://search.yahoo.com/mrss/}"
IMG_RE = re.compile(r"\.(jpe?g|png|webp)(\?|$)", re.I)


def feed_image(it):
    """Picture the feed attaches to a story (media:content, media:thumbnail or an image enclosure)."""
    for el in it.iter():
        tag = el.tag
        url = el.get("url", "")
        if not url.startswith("http"):
            continue
        if tag in (MEDIA + "content", MEDIA + "thumbnail"):
            if el.get("medium") in (None, "image") or IMG_RE.search(url):
                return url
        if tag == "enclosure" and (el.get("type", "").startswith("image") or IMG_RE.search(url)):
            return url
    desc = it.find("description")
    m = re.search(r'<img[^>]+src=["\'](https?://[^"\']+)', desc.text or "") if desc is not None else None
    return m.group(1) if m else ""


def page_image(url):
    """The article's own preview picture (og:image), for feeds that don't include one. Best effort."""
    try:
        page = http_get(url, timeout=8)[:400000].decode("utf-8", "replace")
    except Exception:
        return ""
    for pat in (r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)',
                r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:image',
                r'<meta[^>]+name=["\']twitter:image["\'][^>]+content=["\']([^"\']+)'):
        m = re.search(pat, page)
        if m and m.group(1).startswith("http"):
            return html.unescape(m.group(1))
    return ""


def collect_news(state):
    seen = set(state.get("seen", []))
    first_run = not seen
    cutoff = now() - timedelta(hours=MAX_AGE_HOURS)
    fresh = {}
    for cat, feeds in FEEDS.items():
        items, titles = [], set()
        for source, url in feeds:
            for it in fetch_feed(source, url):
                key = re.sub(r"\W+", "", it["title"].lower())[:80]
                if it["id"] in seen or it["link"] in seen or key in titles:
                    continue
                if it["date"] and it["date"] < cutoff:
                    continue
                if KEYWORDS and not any(k in (it["title"] + " " + it["desc"]).lower() for k in KEYWORDS):
                    continue
                titles.add(key)
                it["cat"] = cat
                items.append(it)
        items.sort(key=lambda i: i["date"] or now(), reverse=True)
        limit = 3 if first_run else MAX_POSTS_PER_CATEGORY
        fresh[cat] = items[:limit]
        # everything else we saw this run is marked seen too, so a backlog never floods the channel later
        state.setdefault("seen", []).extend(i["id"] for i in items)
    return fresh


# --------------------------------------------------------------------------- Claude (optional)
def claude_client():
    if os.getenv("SUMMARIZE", "1") == "0":
        return None
    if not (os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN")):
        return None
    try:
        import anthropic
    except ImportError:
        print("  ! anthropic package not installed; posting without summaries", file=sys.stderr)
        return None
    return anthropic.Anthropic()


SYSTEM = (
    "You write for 'Trading Labs', a Discord community of retail crypto and stock traders. "
    "For each headline, write one plain-English sentence (max 30 words) saying what happened and why it matters to "
    "traders, using only the headline and description given. Stay neutral and factual: no price predictions, no buy/sell "
    "suggestions, no hype. If the snippet is too thin to say more, restate the news clearly."
)


def ask_claude(client, prompt, schema, max_tokens=4000):
    import anthropic
    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=max_tokens,
            system=SYSTEM,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",   # if the model declines, the API retries on a fallback model in the same call
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": prompt}],
        )
    except anthropic.AuthenticationError:
        print("  ! Claude: invalid API key; skipping summaries", file=sys.stderr)
        return None
    except anthropic.RateLimitError:
        print("  ! Claude: rate limited; skipping summaries this run", file=sys.stderr)
        return None
    except anthropic.APIStatusError as e:
        print(f"  ! Claude API error {e.status_code}: {e.message}", file=sys.stderr)
        return None
    except anthropic.APIConnectionError:
        print("  ! Claude: network error; skipping summaries", file=sys.stderr)
        return None
    if resp.stop_reason in ("refusal", "max_tokens"):
        print(f"  ! Claude stopped early ({resp.stop_reason}); skipping summaries", file=sys.stderr)
        return None
    text = next((b.text for b in resp.content if b.type == "text"), "")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def add_summaries(client, items):
    if not client or not items:
        return
    lines = "\n".join(f"{n}. [{i['source']}] {i['title']}\n   {i['desc']}" for n, i in enumerate(items))
    schema = {
        "type": "object",
        "properties": {"summaries": {"type": "array", "items": {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "why_it_matters": {"type": "string"}},
            "required": ["n", "why_it_matters"], "additionalProperties": False}}},
        "required": ["summaries"], "additionalProperties": False,
    }
    data = ask_claude(client, f"Headlines:\n{lines}", schema)
    for s in (data or {}).get("summaries", []):
        if 0 <= s["n"] < len(items):
            items[s["n"]]["why"] = s["why_it_matters"].strip()


# --------------------------------------------------------------------------- Discord
def post(kind, payload, dry):
    url = webhook_for(kind)
    payload.setdefault("username", BOT_NAME)
    if LOGO_URL:
        payload.setdefault("avatar_url", LOGO_URL)
    if dry or not url:
        if not dry:
            print(f"  ! no webhook set for '{kind}'; printing instead", file=sys.stderr)
        if payload.get("poll"):
            p = payload["poll"]
            print(f"\n[{kind}] POLL: {p['question']['text']}  " + " / ".join(a["poll_media"]["text"] for a in p["answers"]))
            return True
        e = payload["embeds"][0]
        if payload.get("content"):
            print(f"\n[{kind}] content: {payload['content']}", end="")
        print(f"\n[{kind}] {e.get('title', '')}\n  {e.get('description', '')[:300]}")
        pic = (e.get("image") or e.get("thumbnail") or {}).get("url")
        if pic:
            print(f"  picture: {pic[:120]}")
        return True
    body = json.dumps(payload).encode()
    for _ in range(3):
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "User-Agent": UA})
        try:
            urllib.request.urlopen(req, timeout=20).read()
            time.sleep(1.2)   # stay well under Discord's webhook rate limit
            return True
        except urllib.error.HTTPError as e:
            if e.code == 429:
                wait = float(json.loads(e.read() or b"{}").get("retry_after", 2))
                time.sleep(min(wait, 30))
                continue
            print(f"  ! Discord {e.code}: {e.read()[:200]}", file=sys.stderr)
            return False
        except urllib.error.URLError as e:
            print(f"  ! Discord network error: {e}", file=sys.stderr)
            return False
    return False


def news_embed(it):
    color, label = CATEGORY_STYLE[it["cat"]]
    desc = f"**Why it matters:** {it['why']}" if it.get("why") else it["desc"]
    e = {
        "title": it["title"][:256],
        "url": it["link"],
        "description": (desc[:1000] + f"\n\n[Read the full story →]({it['link']})").strip(),
        "color": color,
        "author": {"name": f"{label} • {it['source']}", "icon_url": LOGO_URL},
        "footer": {"text": FOOTER, "icon_url": LOGO_URL},
    }
    card = SOURCE_CARDS.get(it["source"])
    if it["source"] in ALWAYS_CARD and card:
        image = IMAGE_BASE + card + ".png"
    else:
        image = it.get("image") or page_image(it["link"]) or (IMAGE_BASE + card + ".png" if card else "")
    if image:
        e["image"] = {"url": image}       # big picture under the text
    else:
        e["thumbnail"] = {"url": LOGO_URL}
    if it["date"]:
        e["timestamp"] = it["date"].isoformat()
    return {"embeds": [e]}


# --------------------------------------------------------------------------- prices
def fetch_prices():
    ids = ",".join(COINS)
    try:
        data = json.loads(http_get(f"https://api.coingecko.com/api/v3/simple/price?ids={ids}&vs_currencies=usd&include_24hr_change=true"))
    except Exception as e:
        print(f"  ! prices: {e}", file=sys.stderr)
        return {}
    return {COINS[k]: (v["usd"], v.get("usd_24h_change") or 0.0) for k, v in data.items() if k in COINS}


def fmt_price(p):
    return f"${p:,.0f}" if p >= 1000 else f"${p:,.2f}"


def price_alerts(state, prices, dry):
    alerts = state.setdefault("alerts", {})
    for sym, (price, chg) in prices.items():
        if abs(chg) < ALERT_PCT:
            continue
        key = f"{sym}:{'up' if chg > 0 else 'down'}"
        last = parse_date(alerts.get(key))
        if last and now() - last < timedelta(hours=ALERT_COOLDOWN_H):
            continue
        up = chg > 0
        payload = {"allowed_mentions": {"parse": []}}
        if ALERT_ROLE_ID.isdigit():
            # ping only this role; never @everyone or users
            payload["content"] = f"<@&{ALERT_ROLE_ID}> {sym} just moved {'+' if up else ''}{chg:.1f}%"
            payload["allowed_mentions"] = {"parse": [], "roles": [ALERT_ROLE_ID]}
        post("alerts", {**payload, "embeds": [{
            "title": f"{'🟢' if up else '🔴'} {sym} {'+' if up else ''}{chg:.1f}% in 24h",
            "description": f"**{sym}** is trading at **{fmt_price(price)}**, {'up' if up else 'down'} {abs(chg):.1f}% over the last 24 hours.\nVolatility is up: size positions carefully and know your invalidation point.",
            "color": 0x2ECC71 if up else 0xE74C3C,
            "footer": {"text": FOOTER, "icon_url": LOGO_URL},
            "timestamp": now().isoformat(),
        }]}, dry)
        alerts[key] = now().isoformat()


# --------------------------------------------------------------------------- morning brief
def morning_brief(state, prices, client, dry, force=False):
    today = now().strftime("%Y-%m-%d")
    if not force and (now().hour != BRIEF_HOUR_UTC or state.get("last_brief") == today):
        return
    recent = state.get("recent", [])
    price_line = "  •  ".join(f"**{s}** {fmt_price(p)} ({'+' if c >= 0 else ''}{c:.1f}%)" for s, (p, c) in prices.items())
    top = {c: [r for r in recent if r["cat"] == c][:4] for c in FEEDS}
    overview = None
    if client and recent:
        lines = "\n".join(f"- [{r['cat']}] {r['title']}" for r in recent[:25])
        data = ask_claude(client, "Here are the last 24h of market headlines. Write a 3-bullet neutral overview of the main themes for traders "
                                  f"(each bullet max 25 words, no predictions or advice).\n{lines}",
                          {"type": "object", "properties": {"bullets": {"type": "array", "items": {"type": "string"}}},
                           "required": ["bullets"], "additionalProperties": False}, 1500)
        if data and data.get("bullets"):
            overview = "\n".join(f"• {b}" for b in data["bullets"][:3])
    fields = []
    for c, rows in top.items():
        if rows:
            fields.append({"name": CATEGORY_STYLE[c][1], "value": "\n".join(f"[{r['title'][:90]}]({r['link']})" for r in rows)[:1024]})
    desc = (price_line + "\n\n" if price_line else "") + (overview or "Here's what moved the markets in the last 24 hours.")
    post("brief", {"embeds": [{
        "title": f"☀️ Morning Market Brief: {now().strftime('%A, %B %-d')}",
        "description": desc[:4000],
        "color": 0xF1C40F,
        "fields": fields,
        "footer": {"text": FOOTER, "icon_url": LOGO_URL},
        "timestamp": now().isoformat(),
    }]}, dry)
    state["last_brief"] = today


# --------------------------------------------------------------------------- lessons + conversation starters
def community_payload(kind, item, number):
    if item.get("poll"):
        return {"poll": {"question": {"text": item["title"]}, "duration": 24, "allow_multiselect": False,
                         "answers": [{"poll_media": {"text": o}} for o in item["poll"]]}}
    e = {"title": item["title"], "color": 0xFFE500, "footer": {"text": "Trading Labs", "icon_url": LOGO_URL}}
    if kind == "learn":
        e["author"] = {"name": f"Lesson {number}", "icon_url": LOGO_URL}
        e["description"] = item["text"]
        e["fields"] = [{"name": "Try it", "value": item["try"]}]
        e["footer"]["text"] = "Trading Labs • Education only, not financial advice"
    elif item.get("text"):
        e["description"] = item["text"]
    payload = {"embeds": [e], "allowed_mentions": {"parse": []}}
    if kind in FORUMS:
        payload["thread_name"] = item["title"][:100]
    return payload


def community_post(state, dry, force=False):
    """One post per slot; the channels take turns and each list starts again when it runs out."""
    kinds = [k for k in COMMUNITY_ORDER if dry or webhook_for(k)]
    st = state.setdefault("community", {})
    last = parse_date(st.get("last"))
    # 10 minutes of slack, because GitHub starts scheduled runs at uneven times
    if not kinds or (not force and last and now() - last < timedelta(hours=COMMUNITY_EVERY_H, minutes=-10)):
        return
    with open(COMMUNITY_FILE, encoding="utf-8") as f:
        items = json.load(f)
    turn = st.get("turn", 0)
    kind = kinds[turn % len(kinds)]
    n = st.get(kind, 0) % len(items[kind])
    ok = post(kind, community_payload(kind, items[kind][n], n + 1), dry)
    # move on even if Discord refused the post, so one bad item can never block the rest
    st.update({"turn": turn + 1, kind: n + 1, "last": now().isoformat()})
    print(f"community: {kind} #{n + 1} {'ok' if ok else 'FAILED'}")


# --------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="print posts instead of sending them, and don't save state")
    ap.add_argument("--brief", action="store_true", help="post the morning brief now")
    ap.add_argument("--community", action="store_true", help="post the next lesson or conversation starter now")
    args = ap.parse_args()

    state = load_state()
    client = claude_client()
    print(f"{now():%Y-%m-%d %H:%M} UTC  summaries: {'on' if client else 'off'}")

    fresh = collect_news(state)
    all_new = [i for items in fresh.values() for i in items]
    add_summaries(client, all_new)
    for it in sorted(all_new, key=lambda i: i["date"] or now()):   # oldest first, so the channel reads in order
        if post(it["cat"], news_embed(it), args.dry_run):
            state.setdefault("recent", []).insert(0, {"cat": it["cat"], "title": it["title"], "link": it["link"],
                                                     "date": (it["date"] or now()).isoformat()})
    print(f"posted {len(all_new)} headlines")

    prices = fetch_prices()
    price_alerts(state, prices, args.dry_run)
    morning_brief(state, prices, client, args.dry_run, force=args.brief)
    community_post(state, args.dry_run, force=args.community)

    if not args.dry_run:
        save_state(state)


if __name__ == "__main__":
    main()
