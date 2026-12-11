import os, json, re, time, calendar
from datetime import datetime, timedelta, timezone
import feedparser, requests, trafilatura

FEEDS = {
    "Google Search Status": "https://status.search.google.com/en/feed.atom",
    "Google Search Central Blog": "https://developers.google.com/search/blog/feed.xml",
    "Google Docs Updates": "https://developers.google.com/search/updates/search_docs_updates.rss",
    # Feed gốc của SEL. Nếu log báo lỗi hoặc 0 bài, quay lại dòng Google News bên dưới
    #"Search Engine Land": "https://searchengineland.com/feed",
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
LOOKBACK_HOURS = 36        # lấy bài trong 36 giờ gần nhất, seen.json lo chống trùng
SEEN_KEEP_DAYS = 7         # xóa uid cũ hơn 7 ngày khỏi seen.json cho file khỏi phình
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


# ===== LƯU TRẠNG THÁI =====
def load_seen():
    try:
        with open(SEEN_FILE, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    if isinstance(data, list):                      # định dạng cũ (list) -> chuyển sang dict
        now = time.time()
        return {uid: now for uid in data}
    return data


def save_seen(seen):
    cutoff = time.time() - SEEN_KEEP_DAYS * 86400
    keep = {uid: t for uid, t in seen.items() if t >= cutoff}
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(keep, f, ensure_ascii=False)


# ===== LẤY DỮ LIỆU =====
def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def get_feed(url):
    try:
        r = requests.get(url, timeout=30, headers={"User-Agent": UA})
        print(f"{url} -> HTTP {r.status_code}")
        return feedparser.parse(r.content)
    except Exception as ex:
        print(f"{url} -> LỖI: {ex}")
        return feedparser.parse("")


def page_text(url, fallback):
    """Lấy phần thân bài (bỏ menu, sidebar, bài liên quan, bình luận)."""
    if not url or "news.google.com" in url:         # link Google News không crawl được
        return fallback
    try:
        html = requests.get(url, timeout=20, headers={"User-Agent": UA}).text
        text = trafilatura.extract(html, include_comments=False) or ""
        return text[:15000] if len(text) > 500 else fallback
    except Exception:
        return fallback


def entry_time(e):
    t = e.get("published_parsed") or e.get("updated_parsed")
    return calendar.timegm(t) if t else None        # feed trả giờ UTC


# ===== TÓM TẮT =====
def build_prompt(source, title, content):
    note = ""
    if len(content) < 500:
        note = "LƯU Ý: Chỉ có tiêu đề/đoạn trích, không có toàn văn bài.\n"
    return f"""Bạn là biên tập viên tin SEO/Digital Marketing. Tóm tắt bài sau bằng tiếng Việt, ngắn gọn, theo đúng mẫu:
📌 Ý chính:
• (3-5 ý)
⚠️ Ảnh hưởng:
• (1-2 ý)
✅ Việc nên làm:
• (1-2 ý)

Quy tắc bắt buộc:
- Mục "Ý chính" CHỈ chứa thông tin có trong bài. Không thêm, không phóng đại, không suy diễn.
- Giữ nguyên chi tiết cụ thể: tên tính năng, tên nút, điều kiện áp dụng, con số, ngày tháng.
- Giữ nguyên mức độ chắc chắn và nguồn của thông tin ("nghi ngờ", "theo tác giả", "có liên quan"...). Không biến suy đoán hay nhận định riêng của tác giả thành sự thật.
- Mô tả đúng bản chất số liệu: đo cái gì (tần suất dùng khác mức độ tin tưởng), tăng hay giảm (cải thiện LCP nghĩa là LCP giảm), tương quan hay nhân quả.
- Nếu bài có cảnh báo, ngoại lệ hoặc lời khuyên "không nên áp dụng", phải giữ lại trong Ý chính.
- Nếu bài là nội dung tài trợ (sponsored), ghi "(Bài tài trợ bởi ...)" ở ý đầu tiên.
- Phân biệt tin mới và tin nhắc lại. Nếu bài chỉ nhắc lại thông báo cũ thì ghi "nhắc lại", không ghi "thông báo chính thức".
- Với bài dạng danh sách ("X lỗi", "X cách"...), không viết kiểu "bài liệt kê X lỗi". Hãy nêu cụ thể 3-4 mục quan trọng hoặc mới nhất.
- Ưu tiên thông tin mới hoặc gây bất ngờ. Bỏ qua kiến thức nền mà dân SEO đã biết.
- Mục "Ảnh hưởng" và "Việc nên làm" là nhận định của bạn, chỉ viết khi có căn cứ trực tiếp từ bài. Không có căn cứ thì bỏ hẳn mục đó.
- Bài về quảng cáo trả phí (Ads, PPC) thì viết ảnh hưởng tới nhà quảng cáo, không gán thành ảnh hưởng SEO.
- Nếu chỉ có tiêu đề hoặc đoạn trích, chỉ tóm tắt những gì có (1-2 ý) và bỏ hai mục cuối.
- Chỉ dùng gạch đầu dòng "•", không dùng markdown như ** hay #.

{note}Nguồn: {source}
Tiêu đề: {title}
Nội dung:
{content}"""


def summarize(source, title, content):
    prompt = build_prompt(source, title, content)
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
                try:
                    parts = r.json()["candidates"][0]["content"]["parts"]
                    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                except (KeyError, IndexError, ValueError):
                    text = ""
                if text.strip():
                    print(f"[{model}] OK")
                    return text.strip()
                print(f"[{model}] phản hồi rỗng/bị chặn: {r.text[:300]}")
                errors.append(f"{model}: phản hồi rỗng")
                break                               # sang model sau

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


# ===== GỬI TELEGRAM =====
def send(text, tries=3):
    for _ in range(tries):
        try:
            r = requests.post(f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                              data={"chat_id": TG_CHAT, "text": text[:4000],
                                    "disable_web_page_preview": "true"}, timeout=20)
        except requests.RequestException as ex:
            print(f"Telegram lỗi: {ex}")
            time.sleep(5)
            continue
        if r.status_code == 429:                    # Telegram bắt chờ
            wait = r.json().get("parameters", {}).get("retry_after", 5)
            time.sleep(wait + 1)
            continue
        if not r.ok:
            print(f"Telegram lỗi: {r.status_code} {r.text[:200]}")
        return r.ok
    return False


# ===== CHẠY CHÍNH =====
since = time.time() - LOOKBACK_HOURS * 3600
print(f"Lấy bài từ {datetime.fromtimestamp(since, VN_TZ):%d/%m/%Y %H:%M} (giờ VN)")

seen = load_seen()
new_items = []

for source, url in FEEDS.items():
    feed = get_feed(url)
    recent = 0
    for e in feed.entries:
        uid = e.get("id") or e.get("link")
        ts = entry_time(e)
        if not uid or ts is None or ts < since:
            continue                                # không có ngày hoặc bài cũ
        recent += 1
        if uid not in seen:
            new_items.append((ts, source, uid, e))
    print(f"{source}: {len(feed.entries)} bài trong feed, {recent} bài trong {LOOKBACK_HOURS} giờ qua")

new_items.sort(key=lambda x: x[0])                  # gửi theo thứ tự thời gian
print(f"Cần gửi: {len(new_items)} bài")

sent = 0
for ts, source, uid, e in new_items[:MAX_PER_RUN]:
    title, link = e.get("title", ""), e.get("link", "")
    title = re.sub(r"\s+-\s+Search Engine Land$", "", title)
    if title.startswith("Daily Search Forum Recap"):
        seen[uid] = time.time()
        continue
    fallback = strip_html(e.get("summary", ""))
    content = page_text(link, fallback)
    print(f"{source} | {title[:60]} | nội dung {len(content)} ký tự")

    try:
        summary = summarize(source, title, content)
    except Exception as ex:
        print(f"Bỏ qua, lần sau thử lại: {title} ({ex})")
        if len(exhausted) == len(GEMINI_MODELS):
            print("Hết quota tất cả model, dừng.")
            break
        continue                                    # không gửi, không đánh dấu seen

    hot = source == "Google Search Status" or any(k in title.lower() for k in HOT)
    tag = "🔴 GOOGLE UPDATE" if hot else "📰 Tin SEO"
    when = datetime.fromtimestamp(ts, VN_TZ).strftime("%H:%M %d/%m")
    if send(f"{tag} | {source} | {when}\n{title}\n\n{summary}\n\n🔗 {link}"):
        seen[uid] = time.time()                     # chỉ đánh dấu khi gửi thành công
        save_seen(seen)                             # lưu ngay, lỡ crash giữa chừng không gửi trùng
        sent += 1
    time.sleep(1)

save_seen(seen)
print(f"Đã gửi {sent}/{len(new_items)} bài")
