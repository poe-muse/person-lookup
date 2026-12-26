"""GCIS proxy: responsible-person name -> companies with basic info + directors.

Data source: 經濟部商業發展署商工行政資料開放平臺 (data.gcis.nat.gov.tw),
政府資料開放授權條款第 1 版. No API key. Empty body means no rows.
"""
import json
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler

BASE = "https://data.gcis.nat.gov.tw/od/data/api"
EP_RESPONSIBLE = "4B61A0F1-458C-43F9-93F3-9FD6DA5E1B08"  # 公司負責人資料查詢
EP_BASIC = "5F64D864-61CB-4D0D-8AD9-492047CC1EA6"        # 公司登記基本資料-應用一
EP_DIRECTORS = "4E5F7653-1B91-4DDC-99D5-468530FAE396"    # 公司登記董監事資料集
MAX_COMPANIES = 20
_cache = {}  # name -> (ts, payload)


def gcis(endpoint, filt):
    url = f"{BASE}/{endpoint}?$format=json&$filter=" + urllib.parse.quote(filt)
    req = urllib.request.Request(url, headers={"User-Agent": "person-lookup/1.0"})
    body = ""
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = resp.read().decode("utf-8", "replace").strip()
            break
        except Exception:
            if attempt == 2:
                raise
            time.sleep(1)
    if not body:
        return []
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return []
    return data if isinstance(data, list) else []


def roc_to_year(roc_date):
    """'0760221' -> 1987"""
    if roc_date and len(roc_date) >= 3 and roc_date[:3].isdigit():
        return int(roc_date[:3]) + 1911
    return None


def norm_city(s):
    return (s or "").replace("臺", "台").strip()


def enrich(company, city_hint, age_max, current_year):
    ban = company.get("Business_Accounting_NO", "")
    basic_rows = gcis(EP_BASIC, f"Business_Accounting_NO eq {ban}")
    basic = basic_rows[0] if basic_rows else {}
    directors = gcis(EP_DIRECTORS, f"Business_Accounting_NO eq {ban}")
    setup_year = roc_to_year(basic.get("Company_Setup_Date", ""))
    location = basic.get("Company_Location", "")
    tags = []
    if city_hint and norm_city(city_hint) in norm_city(location):
        tags.append("地緣相符")
    if age_max and setup_year and (current_year - setup_year) > age_max:
        tags.append("設立較早（可能非本人或家族企業）")
    status = basic.get("Company_Status_Desc", "")
    return {
        "ban": ban,
        "name": basic.get("Company_Name") or company.get("Company_Name", ""),
        "status": status,
        "capital": basic.get("Capital_Stock_Amount"),
        "paid_in_capital": basic.get("Paid_In_Capital_Amount"),
        "responsible": basic.get("Responsible_Name", ""),
        "location": location,
        "setup_date_roc": basic.get("Company_Setup_Date", ""),
        "setup_year": setup_year,
        "tags": tags,
        "directors": [
            {
                "position": d.get("Person_Position_Name", ""),
                "name": d.get("Person_Name", ""),
                "juristic": d.get("Juristic_Person_Name", ""),
                "shares": d.get("Person_Shareholding"),
            }
            for d in directors
        ],
        "_sort": (0 if "地緣相符" in tags else 1, 0 if status == "核准設立" else 1),
    }


def books(name):
    """Open Library author search (free, no key). Taiwan Chinese-book coverage
    is limited; empty result does not prove no publications."""
    qs = urllib.parse.urlencode({
        "author": name,
        "fields": "key,title,author_name,first_publish_year,isbn,publisher",
        "limit": 20,
    })
    req = urllib.request.Request(
        f"https://openlibrary.org/search.json?{qs}",
        headers={"User-Agent": "person-lookup/1.0 (poe-muse-820@muse.ai)"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception:
        return None  # unknown, distinct from "none found"
    out = []
    for d in data.get("docs", []):
        authors = d.get("author_name") or []
        if name not in authors:
            continue
        out.append({
            "title": d.get("title", ""),
            "authors": authors,
            "first_publish_year": d.get("first_publish_year"),
            "isbn": (d.get("isbn") or [None])[0],
            "publisher": (d.get("publisher") or [None])[0],
            "url": "https://openlibrary.org" + d.get("key", ""),
        })
    return out


def search(name, city_hint, age_max):
    key = (name, city_hint, age_max)
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    rows = gcis(EP_RESPONSIBLE, f"Responsible_Name eq {name}")
    total = len(rows)
    rows = rows[:MAX_COMPANIES]
    current_year = time.localtime().tm_year
    with ThreadPoolExecutor(max_workers=5) as pool:
        companies = list(pool.map(
            lambda c: enrich(c, city_hint, age_max, current_year), rows))
    companies.sort(key=lambda c: c.pop("_sort"))
    payload = {
        "name": name,
        "total_found": total,
        "shown": len(companies),
        "truncated": total > len(companies),
        "companies": companies,
        "books": books(name),
        "source": "經濟部商業發展署商工行政資料開放平臺；書籍：Open Library",
    }
    _cache[key] = (time.time(), payload)
    return payload


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        name = (qs.get("name", [""])[0] or "").strip()
        city_hint = (qs.get("city_hint", [""])[0] or "").strip()
        age_raw = (qs.get("age_max", [""])[0] or "").strip()
        age_max = int(age_raw) if age_raw.isdigit() else None
        if not name or len(name) > 20:
            return self._json(400, {"error": "請輸入姓名"})
        try:
            payload = search(name, city_hint, age_max)
        except Exception:
            return self._json(502, {"error": "政府開放資料服務暫時無法連線，請稍後再試"})
        self._json(200, payload)

    def _json(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass
