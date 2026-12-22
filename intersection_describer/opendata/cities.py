"""縣市名稱與 TDX 縣市代碼對照。"""

from __future__ import annotations

CITY_CODES = {
    "臺北市": "Taipei",
    "新北市": "NewTaipei",
    "桃園市": "Taoyuan",
    "臺中市": "Taichung",
    "臺南市": "Tainan",
    "高雄市": "Kaohsiung",
    "基隆市": "Keelung",
    "新竹市": "Hsinchu",
    "新竹縣": "HsinchuCounty",
    "苗栗縣": "MiaoliCounty",
    "彰化縣": "ChanghuaCounty",
    "南投縣": "NantouCounty",
    "雲林縣": "YunlinCounty",
    "嘉義市": "Chiayi",
    "嘉義縣": "ChiayiCounty",
    "屏東縣": "PingtungCounty",
    "宜蘭縣": "YilanCounty",
    "花蓮縣": "HualienCounty",
    "臺東縣": "TaitungCounty",
    "澎湖縣": "PenghuCounty",
    "金門縣": "KinmenCounty",
    "連江縣": "LienchiangCounty",
}


def normalize(text: str) -> str:
    return text.replace("台", "臺")


def detect_city(*texts: str | None) -> str | None:
    """從路口名稱或地址找出縣市（統一為「臺」字）；取最早出現者。"""
    for text in texts:
        if not text:
            continue
        s = normalize(text)
        found = [(s.find(name), name) for name in CITY_CODES if name in s]
        if found:
            return min(found)[1]
    return None


def tdx_code(city: str | None) -> str | None:
    return CITY_CODES.get(normalize(city)) if city else None
