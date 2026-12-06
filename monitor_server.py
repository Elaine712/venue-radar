#!/usr/bin/env python3
"""
3D Perception & Multi-Modal Real-Time Journal & Conference Monitor Backend
Zero third-party dependencies (Python 3 stdlib only).
Live probes:
  1. Official venue homepages / CFP pages (HTTP status, latency, title, live keywords)
  2. ccfddl GitHub/jsDelivr live YAML conference deadlines
  3. OpenAlex live journal metrics (2yr citedness ~IF, h-index, 2025-2026 3D/4D-Radar paper pulse)
"""
import concurrent.futures
import csv
import html
import io
import json
import os
import re
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(APP_DIR, "venues_data.json")
CACHE_FILE = os.path.join(APP_DIR, "live_cache.json")
HTML_FILE = os.path.join(APP_DIR, "index.html")
PORT = int(os.environ.get("VENUE_MONITOR_PORT", "8765"))

DATA_LOCK = threading.Lock()
REFRESH_LOCK = threading.Lock()
OPENALEX_SEM = threading.Semaphore(2)
IS_REFRESHING = False

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def make_ssl_ctx():
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def http_get(url: str, timeout: float = 6.5, max_bytes: int = 180000, user_agent: str = None):
    t0 = time.perf_counter()
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": user_agent or UA,
            "Accept": "text/html,application/json,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=make_ssl_ctx()) as resp:
            raw = resp.read(max_bytes)
            ms = int((time.perf_counter() - t0) * 1000)
            enc = resp.headers.get_content_charset() or "utf-8"
            text = raw.decode(enc, errors="replace")
            return resp.status, ms, text, resp.geturl(), None
    except urllib.error.HTTPError as e:
        ms = int((time.perf_counter() - t0) * 1000)
        return e.code, ms, "", url, f"HTTP {e.code}"
    except Exception as e:
        ms = int((time.perf_counter() - t0) * 1000)
        return 0, ms, "", url, str(e)[:80]


def load_data():
    with DATA_LOCK:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            return json.load(f)


def save_data(obj):
    with DATA_LOCK:
        tmp = DATA_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, DATA_FILE)


def load_cache():
    if not os.path.exists(CACHE_FILE):
        return {"last_full_refresh": None, "probes": {}}
    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {"last_full_refresh": None, "probes": {}}


def save_cache(obj):
    tmp = CACHE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CACHE_FILE)


def extract_page_signals(raw_html: str):
    if not raw_html:
        return "", []
    m_title = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
    title = ""
    if m_title:
        title = html.unescape(re.sub(r"\s+", " ", m_title.group(1))).strip()[:110]

    # Strip script/style for lightweight text signal matching
    clean = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    clean = html.unescape(re.sub(r"<[^>]+>", " ", clean))
    clean = re.sub(r"\s+", " ", clean)

    signals = []
    patterns = [
        ("CFP/截稿", r"(call for papers|submission deadline|paper submission|important dates)[^.]{0,90}"),
        ("2027动态", r"(2027)[^.]{0,70}(deadline|submission|conference|symposium|october|march|april|june|september)"),
        ("特刊/征稿", r"(special issue|open for submissions|submit your paper)[^.]{0,70}"),
        ("预警词", r"(on hold|delisted|re-evaluation|under review by clarivate)[^.]{0,70}"),
    ]
    for label, pat in patterns:
        m = re.search(pat, clean, re.I)
        if m:
            snippet = m.group(0).strip()[:95]
            signals.append(f"{label}: {snippet}")
    return title, signals[:3]


def fetch_ccfddl_yaml(ccfddl_path: str):
    if not ccfddl_path:
        return None
    urls = [
        f"https://cdn.jsdelivr.net/gh/ccfddl/ccf-deadlines@main/conference/{ccfddl_path}",
        f"https://raw.githubusercontent.com/ccfddl/ccf-deadlines/main/conference/{ccfddl_path}",
    ]
    for u in urls:
        code, _, text, _, _ = http_get(u, timeout=5.5, max_bytes=60000)
        if code == 200 and "confs:" in text:
            # Lightweight YAML extractor (no PyYAML dependency!)
            blocks = re.split(r"\n\s*-\s+year:\s*", text)
            best = None
            best_year = -1
            for b in blocks[1:]:
                my = re.match(r"(\d{4})", b.strip())
                if not my:
                    continue
                yr = int(my.group(1))
                if yr > best_year:
                    best_year = yr
                    m_ddl = re.search(r"deadline:\s*['\"]?([0-9\-:\sTBD]+)['\"]?", b)
                    m_tz = re.search(r"timezone:\s*([^\n]+)", b)
                    m_date = re.search(r"date:\s*([^\n]+)", b)
                    m_place = re.search(r"place:\s*([^\n]+)", b)
                    m_link = re.search(r"link:\s*([^\n]+)", b)
                    best = {
                        "year": yr,
                        "deadline": m_ddl.group(1).strip() if m_ddl else None,
                        "timezone": m_tz.group(1).strip().strip("'\"") if m_tz else "AoE",
                        "date": m_date.group(1).strip().strip("'\"") if m_date else "",
                        "place": m_place.group(1).strip().strip("'\"") if m_place else "",
                        "link": m_link.group(1).strip().strip("'\"") if m_link else "",
                        "source": "ccfddl",
                    }
            if best:
                return best
    return None


def fetch_openalex_batch(venues: list):
    """Fetch ALL journal metrics + 2024-2026 3D/Radar paper counts in just 2 polite OpenAlex API calls."""
    issns = [v["issn"] for v in venues if v.get("kind") == "journal" and v.get("issn")]
    if not issns:
        return {}
    issn_pipe = "|".join(issns)
    by_issn = {}
    id_to_issn = {}

    # Call 1: Batch source stats for all journals (projected fields keep payload ~50KB)
    u_src = (
        f"https://api.openalex.org/sources?filter=issn:{issn_pipe}&per-page=50"
        f"&select=id,issn,issn_l,display_name,summary_stats,works_count,counts_by_year"
    )
    code, txt = 0, ""
    for attempt in range(3):
        code, _, txt, _, _ = http_get(u_src, timeout=12.0, max_bytes=400000, user_agent="VenueRadar/1.0")
        if code == 200:
            break
        if code == 429:
            time.sleep(2.0 * (attempt + 1))
        else:
            break
    if code == 200:
        try:
            for item in (json.loads(txt).get("results") or []):
                item_issns = set(item.get("issn") or [])
                if item.get("issn_l"):
                    item_issns.add(item["issn_l"])
                matched = [x for x in issns if x in item_issns]
                if not matched:
                    continue
                stats = item.get("summary_stats") or {}
                sid = (item.get("id") or "").split("/")[-1]
                entry = {
                    "openalex_2yr_citedness": round(float(stats.get("2yr_mean_citedness") or 0), 2),
                    "openalex_h_index": int(stats.get("h_index") or 0),
                    "openalex_works_total": int(item.get("works_count") or 0),
                }
                cby = item.get("counts_by_year") or []
                if cby:
                    entry["latest_year"] = cby[0].get("year")
                    entry["latest_year_works"] = cby[0].get("works_count")
                for m_issn in matched:
                    by_issn[m_issn] = entry
                    if sid:
                        id_to_issn[sid] = m_issn
        except Exception:
            pass

    # Call 2: Single grouped query for 2024-2026 3D object detection + radar paper counts across ALL journals
    if id_to_issn:
        time.sleep(0.3)
        sid_pipe = "|".join(id_to_issn.keys())
        u_grp = (
            f"https://api.openalex.org/works?"
            f"filter=primary_location.source.id:{sid_pipe},publication_year:2024-2026"
            f"&search=3D+object+detection+radar&group_by=primary_location.source.id"
        )
        code2, _, txt2, _, _ = http_get(u_grp, timeout=10.0, max_bytes=200000, user_agent="VenueRadar/1.0")
        if code2 == 200:
            try:
                for g in (json.loads(txt2).get("group_by") or []):
                    sid = (g.get("key") or "").split("/")[-1]
                    if sid in id_to_issn:
                        by_issn[id_to_issn[sid]]["recent_3d_radar_papers"] = int(g.get("count") or 0)
            except Exception:
                pass
    return by_issn


def probe_single_venue(venue: dict, oa_batch: dict = None):
    now_str = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
    url = venue.get("website") or venue.get("submit_url") or ""
    code, ms, body, final_url, err = http_get(url, timeout=10.0) if url else (0, 0, "", "", "No URL")

    # Treat 403/405/418/429 on strict publisher WAFs (Elsevier/IEEE) as reachable-protected rather than dead
    if code in (200, 201, 202, 301, 302):
        health = "online"
        health_label = f"官网正常 ({code})"
    elif code in (401, 403, 405, 418, 429):
        health = "protected"
        health_label = f"反爬拦截 ({code}·站点存活)"
    else:
        health = "offline"
        health_label = f"访问受限 ({err or code})"

    title, signals = extract_page_signals(body) if code == 200 else ("", [])

    result = {
        "checked_at": now_str,
        "http_status": code,
        "latency_ms": ms,
        "health": health,
        "health_label": health_label,
        "page_title": title,
        "signals": signals,
        "final_url": final_url,
        "ccfddl": None,
        "openalex": None,
    }

    if venue.get("kind") == "conference" and venue.get("ccfddl_path"):
        result["ccfddl"] = fetch_ccfddl_yaml(venue["ccfddl_path"])
    elif venue.get("kind") == "journal" and venue.get("issn"):
        if oa_batch is not None and venue["issn"] in oa_batch:
            result["openalex"] = oa_batch[venue["issn"]]

    return venue["id"], result


def refresh_all_venues(target_id=None):
    global IS_REFRESHING
    data = load_data()
    cache = load_cache()
    venues = data["venues"]
    if target_id:
        venues = [v for v in venues if v["id"] == target_id]

    with REFRESH_LOCK:
        IS_REFRESHING = True
    try:
        oa_batch = fetch_openalex_batch(venues)
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
            futs = [ex.submit(probe_single_venue, v, oa_batch) for v in venues]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    vid, res = fut.result()
                    # Preserve prior OpenAlex stats if API momentarily throttled
                    prev_oa = (cache.get("probes", {}).get(vid) or {}).get("openalex")
                    if not res.get("openalex") and prev_oa:
                        res["openalex"] = prev_oa
                    cache["probes"][vid] = res
                except Exception:
                    pass
        if not target_id:
            valid_ids = {v["id"] for v in data["venues"]}
            cache["probes"] = {k: v for k, v in cache["probes"].items() if k in valid_ids}
            cache["last_full_refresh"] = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")
        save_cache(cache)
    finally:
        with REFRESH_LOCK:
            IS_REFRESHING = False
    return cache


def export_csv_bytes():
    data = load_data()
    cache = load_cache()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "类型", "优先级", "重点星标", "名称", "全称", "西电官方定级(2025/2023)", "中科院分区/西电类别", "CCF等级(2026第7版)",
        "中稿率", "中稿率来源/明细",
        "截稿/投稿方式", "审稿周期", "12月投年后收意见", "我的当前状态",
        "OpenAlex近2年均引(≈IF)", "h-index", "官网实时状态",
        "官网链接", "投稿系统直链", "模板要求", "2026最新简介", "适配策略与备注"
    ])
    for v in data["venues"]:
        p = cache.get("probes", {}).get(v["id"], {})
        oa = p.get("openalex") or {}
        writer.writerow([
            "期刊" if v["kind"] == "journal" else "会议",
            v.get("priority", ""),
            "★" if v.get("starred") else "",
            v.get("name", ""),
            v.get("full_name", ""),
            v.get("xidian_tier", ""),
            v.get("cas_tier", ""),
            v.get("ccf", ""),
            v.get("acceptance_rate", ""),
            v.get("acceptance_rate_detail", ""),
            v.get("deadline_label", ""),
            v.get("review_cycle", ""),
            "是" if v.get("dec_fast_cny") else "否",
            v.get("user_status", ""),
            oa.get("openalex_2yr_citedness", ""),
            oa.get("openalex_h_index", ""),
            p.get("health_label", "未刷新"),
            v.get("website", ""),
            v.get("submit_url", ""),
            v.get("template_note", ""),
            v.get("intro", ""),
            f"{v.get('user_note', '')} | {v.get('strategy', '')}",
        ])
    return ("\ufeff" + buf.getvalue()).encode("utf-8")


class MonitorHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # keep console clean

    def _send_json(self, obj, code=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json(self):
        n = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(n) if n > 0 else b"{}"
        return json.loads(body.decode("utf-8"))

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            with open(HTML_FILE, "rb") as f:
                raw = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        if parsed.path == "/api/state":
            data = load_data()
            cache = load_cache()
            self._send_json({
                "meta": data["meta"],
                "venues": data["venues"],
                "probes": cache.get("probes", {}),
                "last_full_refresh": cache.get("last_full_refresh"),
                "is_refreshing": IS_REFRESHING,
                "server_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            })
            return

        if parsed.path == "/api/export.csv":
            raw = export_csv_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/csv; charset=utf-8")
            self.send_header("Content-Disposition", 'attachment; filename="venues_202612_list.csv"')
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return

        self.send_error(404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/refresh":
            payload = self._read_json()
            vid = payload.get("id")
            cache = refresh_all_venues(target_id=vid)
            self._send_json({
                "ok": True,
                "last_full_refresh": cache.get("last_full_refresh"),
                "probes": cache.get("probes", {}),
            })
            return

        if parsed.path == "/api/venue/update":
            payload = self._read_json()
            vid = payload.get("id")
            data = load_data()
            found = False
            for v in data["venues"]:
                if v["id"] == vid:
                    for k in ("user_status", "starred", "user_note", "deadline", "deadline_label", "priority"):
                        if k in payload:
                            v[k] = payload[k]
                    found = True
                    break
            if found:
                save_data(data)
            self._send_json({"ok": found})
            return

        if parsed.path == "/api/venue/add":
            payload = self._read_json()
            name = (payload.get("name") or "").strip()
            if not name:
                self._send_json({"ok": False, "error": "名称不能为空"}, code=400)
                return
            vid = "custom-" + re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") + "-" + str(int(time.time()) % 10000)
            new_v = {
                "id": vid,
                "name": name,
                "full_name": (payload.get("full_name") or name).strip(),
                "kind": payload.get("kind") if payload.get("kind") in ("journal", "conference") else "journal",
                "priority": payload.get("priority") or "A",
                "starred": bool(payload.get("starred", True)),
                "cas_tier": (payload.get("cas_tier") or "待核对").strip(),
                "ccf": (payload.get("ccf") or "待核对").strip(),
                "acceptance_rate": (payload.get("acceptance_rate") or "待核对").strip(),
                "acceptance_rate_num": payload.get("acceptance_rate_num"),
                "acceptance_rate_type": (payload.get("acceptance_rate_type") or "自定义").strip(),
                "acceptance_rate_detail": (payload.get("acceptance_rate_detail") or "").strip(),
                "intro": (payload.get("intro") or "").strip(),
                "issn": (payload.get("issn") or "").strip() or None,
                "ccfddl_path": (payload.get("ccfddl_path") or "").strip() or None,
                "review_cycle": (payload.get("review_cycle") or "待定").strip(),
                "dec_fast_cny": bool(payload.get("dec_fast_cny", False)),
                "deadline": (payload.get("deadline") or "").strip() or None,
                "deadline_label": (payload.get("deadline_label") or payload.get("deadline") or "滚动投稿").strip(),
                "location": (payload.get("location") or "").strip(),
                "is_europe": bool(payload.get("is_europe", False)),
                "website": (payload.get("website") or "").strip(),
                "submit_url": (payload.get("submit_url") or payload.get("website") or "").strip(),
                "template_note": (payload.get("template_note") or "").strip(),
                "user_status": payload.get("user_status") or "重点备选",
                "user_note": (payload.get("user_note") or "").strip(),
                "strategy": (payload.get("strategy") or "自定义监控目标").strip(),
                "custom": True,
            }
            data = load_data()
            data["venues"].insert(0, new_v)
            save_data(data)
            # Immediately live-probe the newly added venue
            threading.Thread(target=refresh_all_venues, kwargs={"target_id": vid}, daemon=True).start()
            self._send_json({"ok": True, "venue": new_v})
            return

        if parsed.path == "/api/venue/delete":
            payload = self._read_json()
            vid = payload.get("id")
            data = load_data()
            before = len(data["venues"])
            data["venues"] = [v for v in data["venues"] if v["id"] != vid]
            save_data(data)
            self._send_json({"ok": len(data["venues"]) < before})
            return

        self.send_error(404)


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        return s.connect_ex(("127.0.0.1", port)) == 0


def main():
    if "--export-csv" in sys.argv:
        out_csv = os.path.join(APP_DIR, "venues_202612_list.csv")
        with open(out_csv, "wb") as f:
            f.write(export_csv_bytes())
        print(f"CSV_EXPORTED: {out_csv}")
        return

    if "--refresh-only" in sys.argv:
        c = refresh_all_venues()
        online = sum(1 for v in c["probes"].values() if v.get("health") in ("online", "protected"))
        print(f"REFRESH_OK: total={len(c['probes'])} reachable={online} at={c.get('last_full_refresh')}")
        return

    if port_in_use(PORT):
        print(f"[Venue Radar] Already running at http://127.0.0.1:{PORT}")
        return

    # Kick off a background live refresh on startup if cache is missing
    if not os.path.exists(CACHE_FILE):
        threading.Thread(target=refresh_all_venues, daemon=True).start()

    server = ThreadingHTTPServer(("127.0.0.1", PORT), MonitorHandler)
    print(f"[Venue Radar] Live dashboard running at http://127.0.0.1:{PORT}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.shutdown()


if __name__ == "__main__":
    main()
