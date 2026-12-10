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
# 4. 시장 데이터 및 뉴스 수집
# ==========================================
def get_market_candidates(per_market=10):
    headers = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)"}
    exclude = ["KODEX", "TIGER", "KBSTAR", "ACE", "SOL", "RISE", "PLUS", "HANARO", "ETN", "스팩", "우B", "인버스", "레버리지"]
    candidates = []

    for market in ["KOSPI", "KOSDAQ"]:
        for endpoint in ["priceTop", "quantTop"]:
            url = f"
