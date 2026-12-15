import os
import json
import re
from datetime import datetime, timezone, timedelta
import requests
import feedparser
from bs4 import BeautifulSoup

KST = timezone(timedelta(hours=9))
now_kst = datetime.now(KST)
today_str = now_kst.strftime("%Y년 %m월 %d일 (%a)")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}

SOURCES = [
    {"press": "매일신문", "type": "rss", "url": "https://www.imaeil.com/rss?cate=opinion"},
    {"press": "영남일보", "type": "web_yeongnam", "url": "https://www.yeongnam.com/web/opinion.php"},
    {"press": "경향신문", "type": "rss", "url": "https://www.khan.co.kr/rss/rssdata/opinion_news.xml"},
    {"press": "한겨레", "type": "rss", "url": "https://www.hani.co.kr/rss/opinion/"},
    {"press": "동아일보", "type": "rss", "url": "https://rss.donga.com/editorials.xml"},
]

def clean_html(raw_html):
    soup = BeautifulSoup(raw_html or "", "html.parser")
    text = soup.get_text(separator="\n").strip()
    return [p.strip() for p in text.split("\n") if len(p.strip()) > 15]

def fetch_from_rss(source):
    resp = requests.get(source["url"], headers=HEADERS, timeout=15)
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)
    if not feed.entries:
        return None
    target_entry = next((e for e in feed.entries[:12] if "사설" in e.get("title", "")), feed.entries[0])
    title = re.sub(r"^\[사설\]\s*", "", target_entry.get("title", "")).strip()
    link = target_entry.get("link", "")
    raw_desc = target_entry.get("content", [{}])[0].get("value") or target_entry.get("summary", "")
    paragraphs = clean_html(raw_desc) or ([raw_desc.strip()] if raw_desc else [])
    if title and paragraphs:
        return {"press": source["press"], "title": title, "link": link, "paragraphs": paragraphs[:4]}
    return None

def fetch_from_yeongnam(source):
    resp = requests.get(source["url"], headers=HEADERS, timeout=15)
    resp.encoding = resp.apparent_encoding
    soup = BeautifulSoup(resp.text, "html.parser")
    article_url, article_title = None, None
    for a in soup.find_all("a", href=True):
        text = a.get_text(strip=True)
        if "[사설]" in text and "view.php" in a["href"]:
            article_title = re.sub(r"^\[사설\]\s*", "", text).strip()
            href = a["href"]
            article_url = href if href.startswith("http") else f"https://www.yeongnam.com/web/{href.lstrip('/')}"
            break
    if not article_url:
        return None
    art_resp = requests.get(article_url, headers=HEADERS, timeout=15)
    art_resp.encoding = art_resp.apparent_encoding
    art_soup = BeautifulSoup(art_resp.text, "html.parser")
    paragraphs = [p.get_text(strip=True) for p in art_soup.select("div.article_body p, div#article_body p, article p") if len(p.get_text(strip=True)) > 20]
    if article_title and paragraphs:
        return {"press": source["press"], "title": article_title, "link": article_url, "paragraphs": paragraphs[:4]}
    return None

def enrich_with_gemini(editorial):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    base_data = {
        "updated_at": now_kst.strftime("%Y-%m-%d %H:%M KST"),
        "date_label": today_str,
        "press": editorial["press"],
        "subject": "사회 · 국어 융합",
        "concepts": ["#비판적사고", "#지역과세계", "#공정과균형"],
        "title": editorial["title"],
        "original_url": editorial["link"],
        "paragraphs": editorial["paragraphs"],
        "vocabulary": {},
        "hints": {
            "step1": "글의 첫 문단과 마지막 문단에서 반복되는 핵심 사건을 찾아보세요.",
            "step2": "글쓴이가 무엇을 주장하고 있으며, 그 근거로 어떤 사례를 들었나요?",
            "step3": "이 주장에 반대하는 사람은 어떤 입장에서 반론을 펼칠까요?"
        }
    }
    if not api_key:
        return base_data
    try:
        from google import genai
        client = genai.Client(api_key=api_key)
        prompt = f"""다음 신문 사설 발췌문을 중학생 문해력 수업용 JSON으로만 분석하세요(백틱 금지):
제목: {editorial['title']}
내용: {" ".join(editorial['paragraphs'])}
형식: {{"subject":"교과 2개","concepts":["#개념1","#개념2"],"vocabulary":{{"단어1":{{"dict":"사전뜻","context":"쉬운풀이","example":"예문"}},"단어2":{{"dict":"...","context":"...","example":"..."}}}},"hints":{{"step1":"힌트1","step2":"힌트2","step3":"힌트3"}}}}"""
        res = client.models.generate_content(model="gemini-2.5-flash", contents=prompt)
        ai_json = json.loads(re.sub(r"^```json|```$", "", res.text.strip()).strip())
        base_data.update({k: ai_json[k] for k in ["subject", "concepts", "vocabulary", "hints"] if k in ai_json})
    except Exception as e:
        print(f"AI 분석 생략({editorial['press']}): {e}")
    return base_data

if __name__ == "__main__":
    collected = []
    for src in SOURCES:
        try:
            item = fetch_from_yeongnam(src) if src["type"] == "web_yeongnam" else fetch_from_rss(src)
            if item:
                collected.append(enrich_with_gemini(item))
                print(f"수집 완료: {src['press']}")
        except Exception as e:
            print(f"수집 실패({src['press']}): {e}")

    if collected:
        payload = {
            "updated_at": now_kst.strftime("%Y-%m-%d %H:%M KST"),
            "items": collected
        }
        with open("today_editorial.json", "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"총 {len(collected)}개 사설 저장 완료!")
