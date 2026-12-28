import os
import json
import re
from datetime import datetime, timezone, timedelta
from urllib.parse import urljoin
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
    # opinion.php 기본 화면은 대표 칼럼만 보여 사설 링크가 없을 수 있다.
    # ncid=N10_01이 사설 목록 화면이다.
    {"press": "영남일보", "type": "web_yeongnam", "url": "https://www.yeongnam.com/web/opinion.php?ncid=N10_01"},
    {"press": "경향신문", "type": "rss", "url": "https://www.khan.co.kr/rss/rssdata/opinion_news.xml"},
    {"press": "한겨레", "type": "rss", "url": "https://www.hani.co.kr/rss/opinion/"},
    {"press": "동아일보", "type": "rss", "url": "https://rss.donga.com/editorials.xml"},
]

# 언론사별 원문 웹페이지 본문 영역 CSS 선택자
BODY_SELECTORS = [
    # 동아일보 본문 영역 (section.news_view / div.article_txt)
    "section.news_view", "div.article_txt", "div.news_view",
    "div.article_body", "div#article_body", "div#articlecontent",
    "div.article-text", "div.art_body", "div.news_cnt_detail_wrap",
    "div.article_view", "section.article-body", "article"
]

SKIP_KEYWORDS = ["무단 전재", "재배포 금지", "저작권자", "기자 ="]


def _is_body_paragraph(text):
    """본문 단락으로 채택할지 판단한다. 짧은 ◆ 소제목도 유지한다."""
    if any(skip in text for skip in SKIP_KEYWORDS):
        return False
    return len(text) > 20 or text.startswith("◆")


def _dedupe_paragraphs(paragraphs):
    """중복 단락과, 다른 단락 여러 개를 통째로 품은 덩어리 단락을 제거한다.

    매일신문처럼 바깥 <p> 안에 단락별 <p>가 중첩된 구조에서는
    전체 덩어리와 단락 분리본이 함께 잡혀 본문이 두 번 나올 수 있다.
    공백을 제거한 뒤 포함 관계를 검사해 덩어리 쪽을 버리고
    단락이 나뉜 쪽을 남긴다.
    """
    normalized = [re.sub(r"\s+", "", p) for p in paragraphs]
    kept = []
    seen = set()
    for i, paragraph in enumerate(paragraphs):
        if normalized[i] in seen:
            continue
        contained = sum(
            1 for j, other in enumerate(normalized)
            if j != i and other and other != normalized[i] and other in normalized[i]
        )
        if contained >= 2:
            continue
        seen.add(normalized[i])
        kept.append(paragraph)
    return kept


def _split_long_chunk(text):
    """한 덩어리로 붙어 있는 긴 본문을 소제목·문장 기준으로 나눈다."""
    parts = [p.strip() for p in re.split(r"(?=◆)", text) if p.strip()]
    if len(parts) >= 2:
        return parts
    sentences = [s.strip() for s in re.split(r"(?<=[.!?。])\s+", text) if s.strip()]
    if len(sentences) < 4:
        return [text]
    # 문장 3개씩 묶어 읽기 좋은 단락으로 만든다.
    return [" ".join(sentences[i:i + 3]) for i in range(0, len(sentences), 3)]


def _paragraphs_from_text(text):
    """줄바꿈으로 구분된 본문 텍스트를 단락 목록으로 바꾼다."""
    paragraphs = [
        line.strip() for line in re.split(r"\n+", text)
        if _is_body_paragraph(line.strip())
    ]
    paragraphs = _dedupe_paragraphs(paragraphs)
    if len(paragraphs) == 1 and len(paragraphs[0]) >= 300:
        paragraphs = _split_long_chunk(paragraphs[0])
    return paragraphs


def _extract_json_ld_paragraphs(soup):
    """JSON-LD의 articleBody에서 본문 전문을 가져온다(동아일보 등)."""
    bodies = []

    def collect(node):
        if isinstance(node, dict):
            body = node.get("articleBody")
            if isinstance(body, str) and body.strip():
                bodies.append(body)
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for item in node:
                collect(item)

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            collect(json.loads(script.string or ""))
        except (ValueError, TypeError):
            continue

    if not bodies:
        return []
    paragraphs = _paragraphs_from_text(max(bodies, key=len))
    # 짧은 articleBody는 요약일 수 있으므로 기존 추출 경로에 맡긴다.
    if sum(len(p) for p in paragraphs) < 300:
        return []
    return paragraphs


def _paragraphs_from_container(container):
    """본문 컨테이너 하나에서 단락 목록을 뽑는다. 실패하면 빈 목록."""
    # 내부에 <p>를 품은 바깥 <p>는 덩어리이므로 잎 단락만 채택
    p_tags = [p for p in container.find_all("p") if not p.find("p")]
    if p_tags:
        paragraphs = [
            p.get_text(" ", strip=True) for p in p_tags
            if _is_body_paragraph(p.get_text(" ", strip=True))
        ]
        paragraphs = _dedupe_paragraphs(paragraphs)
        if len(paragraphs) >= 2:
            return paragraphs

    # <p> 태그 없이 <br>로 구분된 본문 처리 (동아일보 등)
    raw_lines = [
        line.strip() for line in container.get_text(separator="\n").split("\n")
        if len(line.strip()) > 25 or line.strip().startswith("◆")
    ]
    filtered = [
        line for line in raw_lines
        if not any(skip in line for skip in [
            "무단 전재", "재배포 금지", "저작권자", "입력 :", "수정 :",
            "통신사진기자단", "사진기자단",
        ])
    ]
    filtered = _dedupe_paragraphs(filtered)
    if len(filtered) >= 2:
        return filtered
    # 본문 전체가 한 줄 덩어리로 잡혀도 충분히 길면 나눠서 채택
    if len(filtered) == 1 and len(filtered[0]) >= 300:
        return _split_long_chunk(filtered[0])
    return []


def _extract_best_container(soup):
    """선택자로 못 찾았을 때 본문으로 보이는 컨테이너를 점수로 고른다.

    긴 단락 텍스트가 많고 링크 비중이 낮은 div/section/article/main 중
    가장 작은(본문에 가장 가까운) 컨테이너를 택한다. 선택자 추출이
    실패한 경우에만 쓰이므로 기존에 잘 되던 언론사에는 영향이 없다.
    """
    best, best_score = None, 0
    for container in soup.find_all(["div", "section", "article", "main"]):
        lines = [
            line.strip() for line in container.get_text(separator="\n").split("\n")
            if len(line.strip()) > 25
        ]
        if len(lines) < 3:
            continue
        text_len = sum(len(line) for line in lines)
        if text_len < 500:
            continue
        link_len = sum(len(a.get_text(strip=True)) for a in container.find_all("a"))
        if link_len > text_len * 0.3:
            continue
        # 본문 길이가 비슷하면 더 작은 컨테이너(본문에 가까운 쪽)를 선호
        score = text_len - len(container.get_text()) * 0.1
        if score > best_score:
            best, best_score = container, score
    if best is None:
        return []
    return _paragraphs_from_container(best)


def extract_full_paragraphs(url, fallback_html=""):
    try:
        resp = requests.get(url, headers=HEADERS, timeout=15)
        resp.encoding = resp.apparent_encoding
        soup = BeautifulSoup(resp.text, "html.parser")

        # JSON-LD 전문이 있으면 셀렉터 추출보다 먼저 사용한다.
        # (스크립트 태그를 지우기 전에 읽어야 한다.)
        json_ld_paragraphs = _extract_json_ld_paragraphs(soup)
        if len(json_ld_paragraphs) >= 2:
            return json_ld_paragraphs

        # 불필요한 광고, 기자 정보, 스크립트 태그 제거
        for tag in soup(["script", "style", "aside", "figure", "figcaption", "iframe", "button"]):
            tag.decompose()

        # 사진 캡션이 본문 첫 단락으로 섞이지 않도록 캡션 요소 제거
        for tag in soup.select('[class*="caption"], [class*="figcaption"]'):
            tag.decompose()

        for selector in BODY_SELECTORS:
            container = soup.select_one(selector)
            if container:
                paragraphs = _paragraphs_from_container(container)
                if len(paragraphs) >= 2:
                    return paragraphs

        # 선택자가 모두 실패하면 본문으로 보이는 컨테이너를 점수로 탐색
        paragraphs = _extract_best_container(soup)
        if len(paragraphs) >= 2:
            print(f"본문 컨테이너 자동 탐색으로 추출 성공: {url} ({len(paragraphs)}문단)")
            return paragraphs
    except Exception as e:
        print(f"원문 전체 추출 실패({url}): {e}")

    # 원문 접속 실패 시 RSS 요약문으로 대체
    # 요약은 문장 중간에서 잘릴 수 있으므로 조용히 배포되지 않게 경고를 남긴다.
    print(f"⚠️ 경고: 전문 추출에 실패해 RSS 요약으로 대체합니다({url}). 본문이 중간에서 잘렸을 수 있습니다.")
    soup = BeautifulSoup(fallback_html or "", "html.parser")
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

    paragraphs = extract_full_paragraphs(link, raw_desc)
    if title and paragraphs:
        return {"press": source["press"], "title": title, "link": link, "paragraphs": paragraphs}
    return None


def fetch_from_yeongnam(source):
    # 사설 목록(ncid=N10_01)을 먼저 보고, 실패하면 기본 의견 화면도 본다.
    list_urls = [source["url"]]
    if "ncid=" not in source["url"]:
        list_urls.insert(0, "https://www.yeongnam.com/web/opinion.php?ncid=N10_01")
    list_urls.append("https://www.yeongnam.com/web/opinion.php")

    article_url, article_title = None, None
    for list_url in dict.fromkeys(list_urls):
        resp = requests.get(list_url, headers=HEADERS, timeout=15)
        resp.encoding = resp.apparent_encoding
        soup = BeautifulSoup(resp.text, "html.parser")

        for a in soup.find_all("a", href=True):
            text = a.get_text(" ", strip=True) or a.get("title", "").strip()
            if "[사설]" in text and "view.php" in a["href"]:
                article_title = re.sub(r"^\[사설\]\s*", "", text).strip()
                article_url = urljoin(list_url, a["href"])
                break
        if article_url:
            break
        print(f"⚠️ 경고: 영남일보 사설 링크를 찾지 못했습니다({list_url}).")

    if not article_url:
        return None

    paragraphs = extract_full_paragraphs(article_url)
    if article_title and paragraphs:
        return {"press": source["press"], "title": article_title, "link": article_url, "paragraphs": paragraphs}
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
        prompt = f"""다음 신문 사설 전문을 중학생 문해력 수업용 JSON으로만 분석하세요(백틱 금지):
제목: {editorial['title']}
내용: {" ".join(editorial['paragraphs'])}
형식: {{"subject":"교과 2개","concepts":["#개념1","#개념2"],"vocabulary":{{"단어1":{{"dict":"사전뜻","context":"쉬운풀이","example":"예문"}},"단어2":{{"dict":"...","context":"...","example":"..."}},"단어3":{{"dict":"...","context":"...","example":"..."}},"단어4":{{"dict":"...","context":"...","example":"..."}}}},"hints":{{"step1":"힌트1","step2":"힌트2","step3":"힌트3"}}}}"""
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
                print(f"전문 수집 완료: {src['press']} ({len(item['paragraphs'])}문단)")
        except Exception as e:
            print(f"수집 실패({src['press']}): {e}")

    if collected:
        payload = {
            "updated_at": now_kst.strftime("%Y-%m-%d %H:%M KST"),
            "items": collected
        }
        with open("today_editorial.json", "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"총 {len(collected)}개 사설 전문 저장 완료!")
