import os
import json
import re
from datetime import datetime, timezone, timedelta
import requests
import feedparser
from bs4 import BeautifulSoup

# 한국 표준시(KST) 설정
KST = timezone(timedelta(hours=9))
now_kst = datetime.now(KST)
today_str = now_kst.strftime("%Y년 %m월 %d일 (%a)")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
}

# 대구 지역 신문 + 전국 일간지 사설 소스 목록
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
    paragraphs = [p.strip() for p in text.split("\n") if len(p.strip()) > 15]
    return paragraphs

def fetch_from_rss(source):
    resp = requests.get(source["url"], headers=HEADERS, timeout=15)
    resp.raise_for_status()
    feed = feedparser.parse(resp.content)
    if not feed.entries:
        return None

    target_entry = None
    for entry in feed.entries[:12]:
        if "사설" in entry.get("title", ""):
            target_entry = entry
            break
    if not target_entry:
        target_entry = feed.entries[0]

    title = re.sub(r"^\[사설\]\s*", "", target_entry.get("title", "")).strip()
    link = target_entry.get("link", "")
    raw_desc = target_entry.get("content", [{}])[0].get("value") or target_entry.get("summary", "")
    paragraphs = clean_html(raw_desc)
    if not paragraphs and raw_desc:
        paragraphs = [raw_desc.strip()]

    if title and paragraphs:
        return {
            "press": source["press"],
            "title": title,
            "link": link,
            "paragraphs": paragraphs[:4]
        }
    return None

def fetch_from_yeongnam(source):
    # 영남일보 오피니언 목록에서 최신 [사설] 기사 링크 추출 후 본문 발췌
    resp = requests.get(source["url"], headers=HEADERS, timeout=15)
    resp.encoding = resp.apparent_encoding
    soup = BeautifulSoup(resp.text, "html.parser")

    article_url = None
    article_title = None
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

    # 본문 단락 추출
    paragraphs = []
    for p in art_soup.select("div.article_body p, div#article_body p, article p"):
        t = p.get_text(strip=True)
        if len(t) > 20 and "영남일보" not in t[:10]:
            paragraphs.append(t)

    if article_title and paragraphs:
        return {
            "press": source["press"],
            "title": article_title,
            "link": article_url,
            "paragraphs": paragraphs[:4]
        }
    return None

def fetch_latest_editorial():
    # 매일 같은 언론사만 나오지 않도록 날짜(day) 기준으로 시작 언론사 순환
    offset = now_kst.day % len(SOURCES)
    rotated_sources = SOURCES[offset:] + SOURCES[:offset]

    for source in rotated_sources:
        try:
            result = fetch_from_yeongnam(source) if source["type"] == "web_yeongnam" else fetch_from_rss(source)
            if result:
                print(f"수집 성공: [{result['press']}] {result['title']}")
                return result
        except Exception as e:
            print(f"{source['press']} 수집 실패 (다음 언론사로 전환): {e}")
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
        full_text = "\n".join(editorial["paragraphs"])
        
        prompt = f"""
다음은 중학생 디지털 미디어 문해력 수업을 위해 수집한 오늘의 신문 사설 발췌문입니다.
제목: {editorial['title']}
내용:
{full_text}

위 글을 분석해서 반드시 아래 JSON 형식으로만 응답해 주세요 (마크다운 백틱 없이 순수 JSON만 출력):
{{
  "subject": "가장 관련 깊은 중학교 교과 2개 (예: 사회 · 도덕)",
  "concepts": ["#2022개정핵심개념1", "#핵심개념2", "#핵심개념3"],
  "vocabulary": {{
    "본문속어려운단어1": {{
      "dict": "표준국어대사전 수준의 명확한 뜻풀이",
      "context": "이 사설 문맥에서 중학생이 이해하기 쉬운 풀이",
      "example": "중학생 생활 밀착형 예문 1문장"
    }},
    "본문속어려운단어2": {{ "dict": "...", "context": "...", "example": "..." }},
    "본문속어려운단어3": {{ "dict": "...", "context": "...", "example": "..." }}
  }},
  "hints": {{
    "step1": "1단계(사실 확인) 중학생용 생각 힌트",
    "step2": "2단계(주장과 근거) 중학생용 생각 힌트",
    "step3": "3단계(비판적 반론) 중학생용 생각 힌트"
  }}
}}
"""
        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=prompt
        )
        cleaned = re.sub(r"^```json|```$", "", response.text.strip()).strip()
        ai_json = json.loads(cleaned)
        
        base_data["subject"] = ai_json.get("subject", base_data["subject"])
        base_data["concepts"] = ai_json.get("concepts", base_data["concepts"])
        base_data["vocabulary"] = ai_json.get("vocabulary", {})
        base_data["hints"] = ai_json.get("hints", base_data["hints"])
    except Exception as e:
        print(f"AI 가공 중 오류 발생(기본 데이터 유지): {e}")

    return base_data

if __name__ == "__main__":
    editorial = fetch_latest_editorial()
    if editorial:
        final_payload = enrich_with_gemini(editorial)
        with open("today_editorial.json", "w", encoding="utf-8") as f:
            json.dump(final_payload, f, ensure_ascii=False, indent=2)
        print("today_editorial.json 업데이트 성공!")
    else:
        print("수집된 사설이 없어 기존 파일을 유지합니다.")
        exit(1)
