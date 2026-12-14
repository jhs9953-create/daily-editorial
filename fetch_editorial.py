import os
import json
import re
from datetime import datetime, timezone, timedelta
import feedparser
from bs4 import BeautifulSoup

# 한국 표준시(KST) 설정
KST = timezone(timedelta(hours=9))
today_str = datetime.now(KST).strftime("%Y년 %m월 %d일 (%a)")

# 주요 언론사 사설 RSS 목록 (우선순위 순)
RSS_FEEDS = [
    {"press": "한겨레", "url": "https://www.hani.co.kr/rss/editorial/"},
    {"press": "경향신문", "url": "https://www.khan.co.kr/rss/rssdata/kh_editorial.xml"},
    {"press": "동아일보", "url": "https://rss.donga.com/editorial.xml"},
]

def clean_html(raw_html):
    soup = BeautifulSoup(raw_html or "", "html.parser")
    text = soup.get_text(separator="\n").strip()
    paragraphs = [p.strip() for p in text.split("\n") if len(p.strip()) > 20]
    return paragraphs

def fetch_latest_editorial():
    for feed_info in RSS_FEEDS:
        try:
            feed = feedparser.parse(feed_info["url"])
            if feed.entries:
                entry = feed.entries[0]
                title = entry.get("title", "").replace("[사설]", "").strip()
                link = entry.get("link", "")
                raw_desc = entry.get("content", [{}])[0].get("value") or entry.get("summary", "")
                paragraphs = clean_html(raw_desc)
                
                # RSS에 요약만 제공되는 경우 저작권 안전 발췌 모드로 구성
                if not paragraphs:
                    paragraphs = [raw_desc.strip()]
                
                return {
                    "press": feed_info["press"],
                    "title": title,
                    "link": link,
                    "paragraphs": paragraphs[:4]  # 저작권 준수를 위해 핵심 4문단 발췌
                }
        except Exception as e:
            print(f"{feed_info['press']} RSS 수집 실패: {e}")
    return None

def enrich_with_gemini(editorial):
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    base_data = {
        "updated_at": datetime.now(KST).strftime("%Y-%m-%d %H:%M KST"),
        "date_label": today_str,
        "press": editorial["press"],
        "subject": "사회 · 국어 융합",
        "concepts": ["#비판적사고", "#사회적쟁점", "#공정과균형"],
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
        print("GEMINI_API_KEY 미설정: 기본 사설 데이터만 저장합니다.")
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
    "본문속어려운단어3": {{ "dict": "...", "context": "...", "example": "..." }},
    "본문속어려운단어4": {{ "dict": "...", "context": "...", "example": "..." }}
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
        print("Gemini AI 어휘 및 문해력 힌트 생성 완료!")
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