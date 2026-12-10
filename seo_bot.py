import os, json, re, time
import feedparser, requests

FEEDS = {
    "Google Search Status": "https://status.search.google.com/en/feed.atom",
    "Google Search Central Blog": "https://developers.google.com/search/blog/feed.xml",
    "Google Docs Updates": "https://developers.google.com/search/updates/search_docs_updates.rss",
    "Search Engine Land": "https://news.google.com/rss/search?q=site:searchengineland.com&hl=en-US&gl=US&ceid=US:en",
    "Search Engine Journal": "https://www.searchenginejournal.com/feed/",
    "Search Engine Roundtable": "https://www.seroundtable.com/index.xml",
}
HOT = ["core update", "spam update", "ranking", "algorithm", "helpful content", "reviews update"]
SEEN_FILE = "seen.json"
TG_TOKEN = os.environ["TG_TOKEN"]
TG_CHAT = os.environ["TG_CHAT_ID"]
API_KEY = os.environ["GEMINI_API_KEY"]
GEMINI_MODELS = ["gemini-3.1-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen"]   # có thể thêm model dự phòng, cách nhau bằng dấu phẩy


def load_seen():
    try:
        with open(SEEN_FILE, encoding="utf-8") as f:
            return set(json.load(f))
    except (FileNotFoundError, json.JSONDecodeError):
        return set()


def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()

def get_feed(url):
    try:
        r = requests.get(url, timeout=30, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"})
        print(f"{url} -> HTTP {r.status_code}")
        return feedparser.parse(r.content)
    except Exception as ex:
        print(f"{url} -> LỖI: {ex}")
        return feedparser.parse("")


def page_text(url, fallback):
    try:
        html = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"}).text
        html = re.sub(r"(?is)<(script|style|nav|footer|header)[^>]*>.*?</\1>", " ", html)
        text = strip_html(html)
        return text[:15000] if len(text) > 500 else fallback
    except Exception:
        return fallback


def summarize(source, title, content):
    prompt = f"""Bạn là chuyên gia SEO. Tóm tắt bài sau bằng tiếng Việt, ngắn gọn, gồm:
• 3-5 ý chính
• Ảnh hưởng tới SEO/website
• Việc nên làm (nếu có)
Chỉ dùng gạch đầu dòng "•", không dùng markdown như ** hay #.
Nếu nội dung quá ngắn (chỉ có tiêu đề), chỉ tóm tắt những gì có, không tự suy đoán thêm.

Nguồn: {source}
Tiêu đề: {title}
Nội dung:
{content}"""
    errors = []
    for model in GEMINI_MODELS:
        for attempt in range(3):
            try:
                r = requests.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": API_KEY, "content-type": "application/json"},
                    json={"contents": [{"parts": [{"text": prompt}]}]},
                    timeout=90,
                )
            except requests.RequestException as ex:
                print(f"[{model}] lần {attempt + 1}: lỗi kết nối: {ex}")
                errors.append(f"{model}: kết nối")
                time.sleep(15 * (attempt + 1))
                continue
            if r.status_code == 200:
                time.sleep(6)
                return r.json()["candidates"][0]["content"]["parts"][0]["text"]
            print(f"[{model}] lần {attempt + 1}: HTTP {r.status_code} {r.text[:300]}")
            errors.append(f"{model}: HTTP {r.status_code}")
            if r.status_code in (429, 500, 503):   # quá tải -> đợi rồi thử lại
                time.sleep(15 * (attempt + 1))
                continue
            break                                  # lỗi khác (400/403/404) -> sang model sau
    raise RuntimeError("Gemini lỗi: " + ", ".join(dict.fromkeys(errors)))

def send(text):
    requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                  data={"chat_id": TG_CHAT, "text": text[:4000],
                        "disable_web_page_preview": "true"}, timeout=20)


seen = load_seen()
first_run = not seen
new_items = []

for source, url in FEEDS.items():
    feed = get_feed(url)
    entries = feed.entries[:10]
    print(f"{source}: {len(entries)} bài")
    uids = [e.get("id") or e.get("link") for e in entries]
    new_source = not any(u in seen for u in uids if u)   # nguồn mới: chỉ ghi nhớ, không gửi
    for e, uid in zip(entries, uids):
        if not uid or uid in seen:
            continue
        seen.add(uid)
        if not first_run and not new_source:
            new_items.append((source, e))

for source, e in new_items[:15]:
    title, link = e.get("title", ""), e.get("link", "")
    fallback = strip_html(e.get("summary", ""))
    content = page_text(link, fallback) if link else fallback
    hot = source == "Google Search Status" or any(k in title.lower() for k in HOT)
    try:
        summary = summarize(source, title, content)
    except Exception as ex:
        summary = f"(Không tóm tắt được: {ex})"
    tag = "🔴 GOOGLE UPDATE" if hot else "📰 Tin SEO"
    send(f"{tag} | {source}\n{title}\n\n{summary}\n\n🔗 {link}")

with open(SEEN_FILE, "w", encoding="utf-8") as f:
    json.dump(sorted(seen), f, ensure_ascii=False)
