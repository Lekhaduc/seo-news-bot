import os, json, re, time, calendar
from datetime import datetime, timedelta, timezone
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

GEMINI_MODELS = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3.8-flash"]
exhausted = set()          # model đã hết quota ngày trong lần chạy này

VN_TZ = timezone(timedelta(hours=7))
MAX_PER_RUN = 60           # số bài tối đa mỗi lần chạy, dư thì gửi lần sau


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
    prompt = f"""Bạn là chuyên gia SEO. Tóm tắt bài sau bằng tiếng Việt, ngắn gọn, theo đúng mẫu:
📌 Ý chính:
• (3-5 ý)
⚠️ Ảnh hưởng SEO:
• (1-2 ý)
✅ Việc nên làm:
• (1-2 ý, bỏ mục này nếu không có)
Chỉ dùng gạch đầu dòng "•", không dùng markdown như ** hay #.
Nếu nội dung quá ngắn (chỉ có tiêu đề), chỉ tóm tắt những gì có, không tự suy đoán thêm.

Nguồn: {source}
Tiêu đề: {title}
Nội dung:
{content}"""
    errors = []
    for model in GEMINI_MODELS:
        if model in exhausted:
            continue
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
                time.sleep(6)                       # giữ dưới 15 request/phút
                return r.json()["candidates"][0]["content"]["parts"][0]["text"]
            print(f"[{model}] lần {attempt + 1}: HTTP {r.status_code} {r.text[:300]}")
            if r.status_code == 429 and "PerDay" in r.text:
                exhausted.add(model)                # hết quota ngày -> bỏ model này
                errors.append(f"{model}: hết quota ngày")
                break
            errors.append(f"{model}: HTTP {r.status_code}")
            if r.status_code in (429, 500, 503):    # quá tải theo phút -> chờ rồi thử lại
                time.sleep(20 * (attempt + 1))
                continue
            break                                   # 400/403/404 -> sang model sau
    raise RuntimeError("Gemini lỗi: " + ", ".join(dict.fromkeys(errors)))


def send(text):
    try:
        r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                          data={"chat_id": TG_CHAT, "text": text[:4000],
                                "disable_web_page_preview": "true"}, timeout=20)
        if r.status_code == 429:                    # Telegram bắt chờ
            wait = r.json().get("parameters", {}).get("retry_after", 5)
            time.sleep(wait + 1)
            return send(text)
        if not r.ok:
            print(f"Telegram lỗi: {r.status_code} {r.text[:200]}")
        return r.ok
    except requests.RequestException as ex:
        print(f"Telegram lỗi: {ex}")
        return False


def entry_time(e):
    t = e.get("published_parsed") or e.get("updated_parsed")
    return calendar.timegm(t) if t else None        # feed trả giờ UTC


# ===== CHẠY CHÍNH =====
start_of_day = datetime.now(VN_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
since = start_of_day.timestamp()
print(f"Lấy bài từ {start_of_day:%d/%m/%Y %H:%M} (giờ VN)")

seen = load_seen()
new_items = []

for source, url in FEEDS.items():
    feed = get_feed(url)
    today = 0
    for e in feed.entries:
        uid = e.get("id") or e.get("link")
        ts = entry_time(e)
        if not uid or ts is None or ts < since:
            continue                                # không có ngày hoặc bài cũ
        today += 1
        if uid not in seen:
            new_items.append((ts, source, uid, e))
    print(f"{source}: {len(feed.entries)} bài trong feed, {today} bài hôm nay")

new_items.sort(key=lambda x: x[0])                  # gửi theo thứ tự thời gian
print(f"Cần gửi: {len(new_items)} bài")

for ts, source, uid, e in new_items[:MAX_PER_RUN]:
    title, link = e.get("title", ""), e.get("link", "")
    title = re.sub(r"\s+-\s+Search Engine Land$", "", title)
    fallback = strip_html(e.get("summary", ""))
    content = page_text(link, fallback) if link else fallback
    hot = source == "Google Search Status" or any(k in title.lower() for k in HOT)
    try:
        summary = summarize(source, title, content)
    except Exception as ex:
        summary = f"(Không tóm tắt được: {ex})"
    tag = "🔴 GOOGLE UPDATE" if hot else "📰 Tin SEO"
    when = datetime.fromtimestamp(ts, VN_TZ).strftime("%H:%M %d/%m")
    if send(f"{tag} | {source} | {when}\n{title}\n\n{summary}\n\n🔗 {link}"):
        seen.add(uid)                               # chỉ đánh dấu khi gửi thành công
    time.sleep(1)

with open(SEEN_FILE, "w", encoding="utf-8") as f:
    json.dump(sorted(seen), f, ensure_ascii=False)
