import streamlit as st
import requests
import json
import urllib.parse
import xml.etree.ElementTree as ET
import time
from google import genai

st.set_page_config(page_title="AI 주식 자동매매", page_icon="📈", layout="centered")

# ==========================================
# 1. 보안 금고(Secrets)에서 API 키 불러오기
# ==========================================
KIS_APP_KEY = st.secrets["KIS_APP_KEY"]
KIS_APP_SECRET = st.secrets["KIS_APP_SECRET"]
CANO = st.secrets["CANO"]
ACNT_PRDT_CD = "01"
GEMINI_API_KEY = st.secrets["GEMINI_API_KEY"]
ACCESS_PIN = st.secrets.get("ACCESS_PIN", "1234")

URL_BASE = "https://openapivts.koreainvestment.com:29443"

# ==========================================
# 2. 간단한 비밀번호 잠금 화면
# ==========================================
if "authenticated" not in st.session_state:
    st.session_state.authenticated = False

if not st.session_state.authenticated:
    st.title("🔒 AI 자동매매 로그인")
    pin_input = st.text_input("접속 비밀번호(PIN)를 입력하세요", type="password")
    if st.button("접속하기", use_container_width=True):
        if pin_input == ACCESS_PIN:
            st.session_state.authenticated = True
            st.rerun()
        else:
            st.error("비밀번호가 틀렸습니다.")
    st.stop()

# ==========================================
# 3. 한국투자증권 API 함수
# ==========================================
@st.cache_data(ttl=3600)
def get_access_token():
    url = f"{URL_BASE}/oauth2/tokenP"
    body = {
        "grant_type": "client_credentials",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET
    }
    res = requests.post(url, json=body).json()
    if "access_token" not in res:
        st.error(f"한투 토큰 발급 실패 (1분 후 다시 시도해 주세요): {res}")
        st.stop()
    return res["access_token"]

def get_current_price(token, stock_code):
    url = f"{URL_BASE}/uapi/domestic-stock/v1/quotations/inquire-price"
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET,
        "tr_id": "FHKST01010100"
    }
    params = {"fid_cond_mrkt_div_code": "J", "fid_input_iscd": stock_code}
    res = requests.get(url, headers=headers, params=params).json()
    return int(res["output"]["stck_prpr"])

def get_my_holdings(token):
    url = f"{URL_BASE}/uapi/domestic-stock/v1/trading/inquire-balance"
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET,
        "tr_id": "VTTC8434R"
    }
    params = {
        "CANO": CANO, "ACNT_PRDT_CD": ACNT_PRDT_CD,
        "AFHR_FLPR_YN": "N", "OFL_YN": "", "INQR_DVSN": "02",
        "UNPR_DVSN": "01", "FUND_STTL_ICLD_YN": "N",
        "FNCG_AMT_AUTO_RDPT_YN": "N", "PRCS_DVSN": "00",
        "CTX_AREA_FK100": "", "CTX_AREA_NK100": ""
    }
    res = requests.get(url, headers=headers, params=params).json()
    return res.get("output1", [])

def place_order(token, stock_code, qty, order_type="BUY"):
    url = f"{URL_BASE}/uapi/domestic-stock/v1/trading/order-cash"
    tr_id = "VTTC0802U" if order_type == "BUY" else "VTTC0801U"
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": KIS_APP_KEY,
        "appsecret": KIS_APP_SECRET,
        "tr_id": tr_id
    }
    body = {
        "CANO": CANO, "ACNT_PRDT_CD": ACNT_PRDT_CD,
        "PDNO": stock_code, "ORD_DVSN": "01",
        "ORD_QTY": str(qty), "ORD_UNPR": "0"
    }
    res = requests.post(url, headers=headers, json=body).json()
    return res.get("msg1", "결과 없음")

# ==========================================
# 4. [1단계] 코스피 + 코스닥 거래대금 상위 20개 수집
# ==========================================
def get_market_candidates(per_market=10):
    headers = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"}
    exclude = ["KODEX", "TIGER", "KBSTAR", "ACE", "SOL", "RISE", "PLUS", "HANARO", "ETN", "스팩", "우B", "인버스", "레버리지"]
    candidates = []

    for market in ["KOSPI", "KOSDAQ"]:
        # 거래대금 상위(priceTop) 우선 조회, 실패 시 거래량 상위(quantTop) 대체
        for endpoint in ["priceTop", "quantTop"]:
            url = f"https://m.stock.naver.com/api/stocks/{endpoint}/{market}?page=1&pageSize=30"
            try:
                data = requests.get(url, headers=headers, timeout=5).json()
                items = data.get("stocks", [])
                if not items:
                    continue

                count = 0
                for item in items:
                    name = item.get("stockName", "")
                    code = item.get("itemCode", "")
                    price = item.get("closePrice", "0")
                    change = item.get("fluctuationsRatio", "0")

                    if any(kw in name for kw in exclude):
                        continue

                    candidates.append({
                        "market": market,
                        "name": name,
                        "code": code,
                        "price": price,
                        "change_rate": f"{change}%"
                    })
                    count += 1
                    if count >= per_market:
                        break
                break
            except Exception:
                continue

    if not candidates:
        candidates = [
            {"market": "KOSPI", "name": "삼성전자", "code": "005930", "price": "-", "change_rate": "0%"},
            {"market": "KOSPI", "name": "SK하이닉스", "code": "000660", "price": "-", "change_rate": "0%"},
            {"market": "KOSPI", "name": "현대차", "code": "005380", "price": "-", "change_rate": "0%"}
        ]
    return candidates

def get_recent_news(stock_name):
    query = urllib.parse.quote(f"{stock_name} 주가")
    url = f"https://news.google.com/rss/search?q={query}&hl=ko&gl=KR&ceid=KR:ko"
    try:
        res = requests.get(url, timeout=5)
        root = ET.fromstring(res.content)
        titles = [item.find("title").text for item in root.findall(".//item")[:3]]
        return " / ".join(titles) if titles else "특이 뉴스 없음"
    except Exception:
        return "뉴스 수집 실패"

# ==========================================
# 5. [AI 1차 선별] 20개 중 장 상황에 맞는 3개 직접 선택
# ==========================================
def ai_pick_top_3(candidates):
    client = genai.Client(api_key=GEMINI_API_KEY)
    list_text = "\n".join([
        f"- {c['name']}({c['code']}) | {c['market']} | 현재가:{c['price']}원 | 등락률:{c['change_rate']}"
        for c in candidates
    ])

    prompt = f"""
    너는 노련한 한국 주식 펀드매니저야.
    아래는 오늘 한국 증시(코스피/코스닥)에서 거래대금이 가장 많이 몰린 상위 종목들이야.

    {list_text}

    위 종목들의 등락률을 보고 오늘 시장 분위기를 파악한 뒤,
    이미 너무 과열(+15% 이상 급등)된 추격 매수 위험 종목은 피하고,
    수급이 탄탄하면서 추가 상승 여력이 있어 보이는 **가장 유망한 3개 종목**을 골라줘.

    반드시 아래 목록에 있는 정확한 종목명과 6자리 코드만 사용해서 JSON으로 답해 줘:
    {{
        "market_comment": "오늘 시장 분위기 한 줄 요약",
        "picks": [
            {{"name": "종목명", "code": "000000", "pick_reason": "선별 이유 한 줄"}}
        ]
    }}
    """
    for attempt in range(2):
        try:
            response = client.models.generate_content(
                model="gemini-4-hydrogen",
                contents=prompt,
                config={"response_mime_type": "application/json"}
            )
            return json.loads(response.text)
        except Exception:
            if attempt == 0:
                time.sleep(2)
            else:
                return {
                    "market_comment": "AI 1차 선별 일시 지연으로 상위 3개 종목을 기본 선택했습니다.",
                    "picks": [{"name": c["name"], "code": c["code"], "pick_reason": "거래대금 상위 기본 선별"} for c in candidates[:3]]
                }

# ==========================================
# 6. [AI 2차 정밀 심사] 선별된 종목 뉴스 분석 및 점수 부여
# ==========================================
def ask_gemini_to_score(stock_name, stock_code, price, news_summary):
    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = f"""
    너는 보수적인 주식 애널리스트야. 아래 종목을 분석해 단기 매수 매력도를 0~100점으로 평가해 줘.
    - 종목명: {stock_name} ({stock_code})
    - 현재가: {price:,}원
    - 최근 이슈: {news_summary}
    반드시 JSON 형식으로만 답해 줘: {{"score": 85, "reason": "한 줄 요약"}}
    """
    for attempt in range(2):
        try:
            response = client.models.generate_content(
                model="gemini-4-hydrogen",
                contents=prompt,
                config={"response_mime_type": "application/json"}
            )
            return json.loads(response.text)
        except Exception as e:
            if attempt == 0:
                time.sleep(2)
            else:
                return {"score": 0, "reason": f"AI 서버 일시 혼잡 ({type(e).__name__})"}

# ==========================================
# 7. 모바일 웹 대시보드 UI
# ==========================================
st.title("📈 AI 주식 자동매매 리모컨")

with st.expander("⚙️ 투자 예산 및 손절/익절 규칙 설정", expanded=True):
    budget_man = st.number_input("총 투자 예산 (만 원)", min_value=100, max_value=50000, value=1000, step=100)
    max_ratio = st.slider("1종목당 최대 비중 (%)", 10, 50, 20, step=5)
    col1, col2 = st.columns(2)
    with col1:
        stop_loss = st.number_input("강제 손절 (%)", -20.0, -1.0, -3.0, step=0.5)
    with col2:
        take_profit = st.number_input("1차 익절 (%)", 1.0, 30.0, 5.0, step=0.5)
    dry_run = st.toggle("🛡️ 안전모드 (켜두면 분석만 하고 실제 주문 안 넣음)", value=True)

st.divider()

if st.button("💼 내 모의계좌 보유 종목 조회", use_container_width=True):
    with st.spinner("한국투자증권 계좌 조회 중..."):
        token = get_access_token()
        holdings = get_my_holdings(token)
        active = [h for h in holdings if int(h["hldg_qty"]) > 0]
        if not active:
            st.info("현재 보유 중인 종목이 없습니다.")
        else:
            for item in active:
                st.write(f"**{item['prdt_name']}** ({item['pdno']}) | {item['hldg_qty']}주 | 수익률: **{item['evlu_pfls_rt']}%**")

if st.button("🚀 AI 상황별 종목 선별 및 자동매매 실행", type="primary", use_container_width=True):
    token = get_access_token()
    total_budget = budget_man * 10000
    max_amount = total_budget * (max_ratio / 100)

    # 1. 보유 종목 손절/익절 점검
    st.subheader("1️⃣ 보유 종목 점검")
    holdings = get_my_holdings(token)
    holding_codes = []
    active_holdings = [h for h in holdings if int(h["hldg_qty"]) > 0]

    if not active_holdings:
        st.caption("보유 중인 종목이 없어 신규 탐색으로 넘어갑니다.")

    for item in active_holdings:
        qty = int(item["hldg_qty"])
        code, name, rate = item["pdno"], item["prdt_name"], float(item["evlu_pfls_rt"])
        holding_codes.append(code)
        if rate <= stop_loss:
            st.error(f"🚨 {name} 손절 도달({rate}%)")
            if not dry_run:
                st.write("주문 결과:", place_order(token, code, qty, "SELL"))
        elif rate >= take_profit:
            sell_qty = max(1, qty // 2)
            st.success(f"🎉 {name} 익절 도달({rate}%) -> {sell_qty}주 매도")
            if not dry_run:
                st.write("주문 결과:", place_order(token, code, sell_qty, "SELL"))

    # 2. AI 1차 선별 (코스피/코스닥 상위 20개 중 3개 선택)
    st.subheader("2️⃣ AI 시장 분석 및 1차 종목 선별")
    with st.spinner("코스피·코스닥 거래대금 상위 20개 수집 및 AI 선별 중..."):
        candidates = get_market_candidates(per_market=10)
        pick_result = ai_pick_top_3(candidates)

    st.info(f"📊 **오늘의 시장 판단:** {pick_result.get('market_comment', '')}")
    picks = pick_result.get("picks", [])

    # 3. 선별된 3개 종목 2차 정밀 심사 및 매수 판단
    st.subheader("3️⃣ 선별 종목 뉴스 정밀 심사")
    for stock in picks:
        name, code = stock["name"], stock["code"]
        pick_reason = stock.get("pick_reason", "")

        if code in holding_codes:
            st.write(f"⏭️ **{name}** - 이미 보유 중")
            continue

        with st.spinner(f"{name} 최신 뉴스 정밀 분석 중..."):
            price = get_current_price(token, code)
            news = get_recent_news(name)
            ai_res = ask_gemini_to_score(name, code, price, news)
            score, reason = ai_res["score"], ai_res["reason"]

        with st.container(border=True):
            st.markdown(f"**{name} ({code})** | 현재가: `{price:,}원` | 최종 점수: **{score}점**")
            st.caption(f"🎯 **1차 선별 이유:** {pick_reason}")
            st.caption(f"🤖 **뉴스 정밀 평가:** {reason}")
            if score >= 80:
                buy_qty = int(max_amount // price)
                if buy_qty > 0:
                    if dry_run:
                        st.warning(f"💡 [안전모드] 매수 조건 충족 ({buy_qty}주) - 실제 주문 생략")
                    else:
                        msg = place_order(token, code, buy_qty, "BUY")
                        st.success(f"🛒 {buy_qty}주 매수 주문 완료: {msg}")
        time.sleep(1)
