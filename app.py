import base64
import hashlib
import hmac
import json
import math
import os
import secrets
import sqlite3
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta

from flask import Flask, jsonify, request, Response

app = Flask(__name__)

KST = timezone(timedelta(hours=9))
CHUNK_SIZE = 100 * 1024  # 100 KB raw bytes per chunk (safe under 192 KB limit)
ADMIN_TOKEN_TTL = 30 * 24 * 60 * 60  # 관리자 로그인 기억하기: 30일

# 상단 빠른 이동 버튼 5개: 순서와 크기를 관리자 모드에서 조정한다.
QUICK_NAV_KEYS = ["notices", "quicklinks", "calendar", "weather", "meal"]
QUICK_NAV_LABELS = {
    "notices": "📋 공지",
    "quicklinks": "🔗 바로가기",
    "calendar": "📅 학사일정",
    "weather": "🌤️ 날씨",
    "meal": "🍱 급식",
}
QUICK_NAV_TARGETS = {
    "notices": "sec-notices",
    "quicklinks": "sec-quicklinks",
    "calendar": "sec-calendar",
    "weather": "sec-weather",
    "meal": "sec-meal",
}
QUICK_NAV_SIZES = ["sm", "normal", "lg", "xl"]


def default_quick_nav():
    return [
        {"key": k, "size": "xl" if k == "notices" else "normal"}
        for k in QUICK_NAV_KEYS
    ]


def parse_quick_nav(raw, base=None):
    """저장된(또는 요청으로 들어온) 순서·크기 설정을 항상 5개 항목의 정규화된 목록으로 만든다."""
    if isinstance(raw, str):
        try:
            data = json.loads(raw) if raw else []
        except Exception:
            data = []
    elif isinstance(raw, list):
        data = raw
    else:
        data = []
    base_map = {}
    for it in base or []:
        if isinstance(it, dict) and it.get("key") in QUICK_NAV_KEYS:
            base_map[it["key"]] = it.get("size")
    items = []
    seen = set()
    for it in data:
        if not isinstance(it, dict):
            continue
        key = str(it.get("key", ""))
        if key not in QUICK_NAV_KEYS or key in seen:
            continue
        size = str(it.get("size", "normal"))
        if size not in QUICK_NAV_SIZES:
            size = base_map.get(key) or ("xl" if key == "notices" else "normal")
        items.append({"key": key, "size": size})
        seen.add(key)
    for key in QUICK_NAV_KEYS:
        if key not in seen:
            size = base_map.get(key) or ("xl" if key == "notices" else "normal")
            if size not in QUICK_NAV_SIZES:
                size = "normal"
            items.append({"key": key, "size": size})
    return items


def quick_nav_payload(items):
    """프론트가 바로 그릴 수 있도록 이름·이동 위치까지 붙여서 내려준다."""
    return [
        {
            "key": it["key"],
            "size": it["size"],
            "label": QUICK_NAV_LABELS.get(it["key"], it["key"]),
            "target": QUICK_NAV_TARGETS.get(it["key"], ""),
        }
        for it in parse_quick_nav(items)
    ]

WEATHER_PROVINCES = {
    "서울특별시": {
        "서울 전체(중구)": (37.5665, 126.9780),
        "강남구·서초구": (37.4979, 127.0276),
        "송파구·강동구": (37.5145, 127.1059),
        "강서구·양천구": (37.5509, 126.8495),
        "마포구·서대문구": (37.5663, 126.9019),
        "노원구·도봉구": (37.6542, 127.0568),
        "영등포구·구로구": (37.5264, 126.8962),
        "성동구·광진구": (37.5633, 127.0371),
    },
    "경기도": {
        "수원시": (37.2636, 127.0286),
        "성남시": (37.4200, 127.1267),
        "용인시": (37.2411, 127.1775),
        "고양시": (37.6584, 126.8320),
        "화성시": (37.1995, 126.8312),
        "부천시": (37.5034, 126.7660),
        "안산시": (37.3219, 126.8309),
        "안양시": (37.3943, 126.9568),
        "남양주시": (37.6360, 127.2165),
        "평택시": (36.9921, 127.1129),
        "시흥시": (37.3800, 126.8029),
        "파주시": (37.7599, 126.7802),
        "의정부시": (37.7381, 127.0337),
        "김포시": (37.6152, 126.7156),
        "광주시": (37.4294, 127.2551),
        "광명시": (37.4786, 126.8644),
        "군포시": (37.3617, 126.9352),
        "하남시": (37.5393, 127.2149),
        "오산시": (37.1498, 127.0772),
        "이천시": (37.2720, 127.4350),
        "양주시": (37.7853, 127.0458),
        "구리시": (37.5943, 127.1296),
        "안성시": (37.0080, 127.2797),
        "포천시": (37.8949, 127.2003),
        "의왕시": (37.3449, 126.9683),
        "여주시": (37.2983, 127.6374),
        "양평군": (37.4917, 127.4876),
        "동두천시": (37.9035, 127.0605),
        "과천시": (37.4292, 126.9874),
        "가평군": (37.8315, 127.5095),
        "연천군": (38.0965, 127.0749),
    },
    "인천광역시": {
        "인천 전체(남동구)": (37.4563, 126.7052),
        "연수구(송도)": (37.4102, 126.6788),
        "서구(청라·검단)": (37.5454, 126.6760),
        "부평구": (37.5074, 126.7218),
        "중구(영종)": (37.4737, 126.6216),
        "강화군": (37.7465, 126.4881),
    },
    "강원특별자치도": {
        "춘천시": (37.8813, 127.7298),
        "원주시": (37.3422, 127.9202),
        "강릉시": (37.7519, 128.8761),
        "동해시": (37.5247, 129.1143),
        "속초시": (38.2070, 128.5918),
        "삼척시": (37.4499, 129.1653),
        "태백시": (37.1641, 128.9856),
        "홍천군": (37.6970, 127.8887),
        "평창군": (37.3705, 128.3900),
    },
    "충청북도": {
        "청주시": (36.6424, 127.4890),
        "충주시": (36.9910, 127.9259),
        "제천시": (37.1326, 128.1910),
        "음성군": (36.9403, 127.6905),
        "진천군": (36.8554, 127.4355),
    },
    "충청남도": {
        "천안시": (36.8151, 127.1139),
        "아산시": (36.7898, 127.0018),
        "서산시": (36.7845, 126.4503),
        "당진시": (36.8898, 126.6458),
        "논산시": (36.1872, 127.0987),
        "공주시": (36.4466, 127.1190),
        "보령시": (36.3335, 126.6129),
        "홍성군": (36.6013, 126.6608),
    },
    "대전광역시": {
        "대전 전체(서구)": (36.3504, 127.3845),
        "유성구": (36.3623, 127.3563),
        "동구·중구": (36.3255, 127.4214),
    },
    "세종특별자치시": {
        "세종시": (36.4801, 127.2890),
    },
    "전북특별자치도": {
        "전주시": (35.8242, 127.1480),
        "익산시": (35.9483, 126.9576),
        "군산시": (35.9677, 126.7366),
        "정읍시": (35.5699, 126.8559),
        "남원시": (35.4164, 127.3905),
        "김제시": (35.8036, 126.8807),
    },
    "전라남도": {
        "목포시": (34.8118, 126.3922),
        "여수시": (34.7604, 127.6622),
        "순천시": (34.9506, 127.4872),
        "광양시": (34.9407, 127.6959),
        "나주시": (35.0158, 126.7108),
        "무안군": (34.9905, 126.4816),
    },
    "광주광역시": {
        "광주 전체(서구)": (35.1595, 126.8526),
        "북구·광산구": (35.1741, 126.9121),
    },
    "경상북도": {
        "포항시": (36.0190, 129.3435),
        "구미시": (36.1195, 128.3446),
        "경주시": (35.8562, 129.2247),
        "경산시": (35.8250, 128.7414),
        "안동시": (36.5684, 128.7294),
        "김천시": (36.1398, 128.1136),
        "영주시": (36.8057, 128.6240),
        "상주시": (36.4109, 128.1590),
    },
    "경상남도": {
        "창원시": (35.2280, 128.6811),
        "김해시": (35.2285, 128.8894),
        "양산시": (35.3350, 129.0372),
        "진주시": (35.1800, 128.1076),
        "거제시": (34.8806, 128.6211),
        "통영시": (34.8544, 128.4332),
        "사천시": (35.0037, 128.0642),
        "밀양시": (35.5038, 128.7466),
    },
    "대구광역시": {
        "대구 전체(중구)": (35.8714, 128.6014),
        "수성구·달서구": (35.8581, 128.6306),
    },
    "부산광역시": {
        "부산 전체(연제구)": (35.1796, 129.0756),
        "해운대구·수영구": (35.1631, 129.1636),
        "사하구·강서구": (35.1045, 128.9748),
    },
    "울산광역시": {
        "울산 전체(남구)": (35.5384, 129.3114),
    },
    "제주특별자치도": {
        "제주시": (33.4996, 126.5312),
        "서귀포시": (33.2541, 126.5601),
    },
}

_weather_cache = {}
_meal_cache = {}


def get_data_dir():
    return os.environ.get("DATA_DIR") or os.path.dirname(os.path.abspath(__file__))


def get_db_path():
    return os.path.join(get_data_dir(), "homeroom.db")


def get_upload_dir():
    d = os.path.join(get_data_dir(), "uploads")
    os.makedirs(d, exist_ok=True)
    return d


def now_kst():
    return datetime.now(KST).strftime("%Y-%m-%d %H:%M")


def hash_pw(pw, salt=None):
    if not salt:
        salt = secrets.token_hex(8)
    h = hashlib.sha256((salt + ":" + pw).encode("utf-8")).hexdigest()
    return f"{salt}${h}"


def verify_pw(pw, stored):
    if not stored or "$" not in stored:
        return False
    salt, _ = stored.split("$", 1)
    return secrets.compare_digest(hash_pw(pw, salt), stored)


def _admin_token_key(conn):
    """토큰 서명 키: 서버 비밀값 + 현재 비밀번호 해시(비밀번호를 바꾸면 기존 토큰이 자동 무효)."""
    row = conn.execute("SELECT value FROM settings WHERE key = 'admin_pw_hash'").fetchone()
    pw_hash = row["value"] if row else ""
    srow = conn.execute("SELECT value FROM settings WHERE key = 'admin_token_secret'").fetchone()
    secret = srow["value"] if srow else ""
    if not secret:
        secret = secrets.token_hex(32)
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('admin_token_secret', ?)",
            (secret,),
        )
        conn.commit()
    return hashlib.sha256((secret + "|" + pw_hash).encode("utf-8")).hexdigest()


def make_admin_token(conn):
    exp = int(time.time()) + ADMIN_TOKEN_TTL
    msg = f"v1.{exp}"
    sig = hmac.new(_admin_token_key(conn).encode("utf-8"), msg.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{msg}.{sig}"


def verify_admin_token(conn, token):
    try:
        ver, exp, sig = str(token).strip().split(".")
    except (ValueError, AttributeError):
        return False
    if ver != "v1":
        return False
    try:
        exp_i = int(exp)
    except ValueError:
        return False
    if exp_i < int(time.time()):
        return False
    expected = hmac.new(
        _admin_token_key(conn).encode("utf-8"), f"{ver}.{exp}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return secrets.compare_digest(expected, sig)


def is_admin_token(value):
    return isinstance(value, str) and value.strip().startswith("v1.")


def get_db():
    db_path = get_db_path()
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS posts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL DEFAULT '',
                audience TEXT NOT NULL DEFAULT '전체',
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                is_pinned INTEGER NOT NULL DEFAULT 0,
                is_completed INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                publish_start TEXT NOT NULL DEFAULT '',
                publish_end TEXT NOT NULL DEFAULT '',
                links_json TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                is_edited INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS attachments (
                id TEXT PRIMARY KEY,
                post_id INTEGER NOT NULL,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS comments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                post_id INTEGER NOT NULL,
                author TEXT NOT NULL,
                pw_hash TEXT NOT NULL,
                content TEXT NOT NULL,
                is_secret INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS upload_sessions (
                id TEXT PRIMARY KEY,
                filename TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                total_chunks INTEGER NOT NULL,
                size_bytes INTEGER NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS calendar_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_date TEXT NOT NULL,
                title TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                color TEXT NOT NULL DEFAULT 'blue',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS quick_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS direct_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                sender_role TEXT NOT NULL DEFAULT '학생',
                student_name TEXT NOT NULL DEFAULT '',
                sender_name TEXT NOT NULL,
                sender_info TEXT NOT NULL DEFAULT '',
                pw_hash TEXT NOT NULL DEFAULT '',
                content TEXT NOT NULL,
                reply_text TEXT NOT NULL DEFAULT '',
                replied_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_rooms (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL DEFAULT '학생',
                student_name TEXT NOT NULL,
                contact_info TEXT NOT NULL DEFAULT '',
                pw_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                room_id INTEGER NOT NULL,
                sender_type TEXT NOT NULL,
                sender_label TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '',
                attachment_id TEXT NOT NULL DEFAULT '',
                attachment_name TEXT NOT NULL DEFAULT '',
                attachment_mime TEXT NOT NULL DEFAULT '',
                attachment_size INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                FOREIGN KEY (room_id) REFERENCES chat_rooms(id) ON DELETE CASCADE
            );
            """
        )

        # Safe column migrations for existing databases
        post_cols = {r["name"] for r in conn.execute("PRAGMA table_info(posts)").fetchall()}
        if "category" not in post_cols:
            conn.execute("ALTER TABLE posts ADD COLUMN category TEXT NOT NULL DEFAULT ''")
        if "audience" not in post_cols:
            conn.execute("ALTER TABLE posts ADD COLUMN audience TEXT NOT NULL DEFAULT '전체'")
        if "is_completed" not in post_cols:
            conn.execute("ALTER TABLE posts ADD COLUMN is_completed INTEGER NOT NULL DEFAULT 0")
        if "sort_order" not in post_cols:
            conn.execute("ALTER TABLE posts ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE posts SET sort_order = id WHERE sort_order = 0")
        if "publish_start" not in post_cols:
            conn.execute("ALTER TABLE posts ADD COLUMN publish_start TEXT NOT NULL DEFAULT ''")
        if "publish_end" not in post_cols:
            conn.execute("ALTER TABLE posts ADD COLUMN publish_end TEXT NOT NULL DEFAULT ''")

        cmt_cols = {r["name"] for r in conn.execute("PRAGMA table_info(comments)").fetchall()}
        if "is_secret" not in cmt_cols:
            conn.execute("ALTER TABLE comments ADD COLUMN is_secret INTEGER NOT NULL DEFAULT 0")

        dm_cols = {r["name"] for r in conn.execute("PRAGMA table_info(direct_messages)").fetchall()}
        if "sender_role" not in dm_cols:
            conn.execute("ALTER TABLE direct_messages ADD COLUMN sender_role TEXT NOT NULL DEFAULT '학생'")
        if "student_name" not in dm_cols:
            conn.execute("ALTER TABLE direct_messages ADD COLUMN student_name TEXT NOT NULL DEFAULT ''")
        if "pw_hash" not in dm_cols:
            conn.execute("ALTER TABLE direct_messages ADD COLUMN pw_hash TEXT NOT NULL DEFAULT ''")
        if "reply_text" not in dm_cols:
            conn.execute("ALTER TABLE direct_messages ADD COLUMN reply_text TEXT NOT NULL DEFAULT ''")
        if "replied_at" not in dm_cols:
            conn.execute("ALTER TABLE direct_messages ADD COLUMN replied_at TEXT NOT NULL DEFAULT ''")

        # Ensure new default settings exist
        extra_defaults = {
            "weather_province": "서울특별시",
            "weather_city": "서울 전체(중구)",
            "neis_office_code": "",
            "neis_school_code": "",
            "neis_school_name": "",
            "neis_school_addr": "",
            "popup_enabled": "1",
            "popup_title": "📢 안내",
            "popup_content": "공지부터 누르세요",
            "ql_position": "left_top",
            "ql_size": "normal",
            "quick_nav": json.dumps(default_quick_nav(), ensure_ascii=False),
        }
        for k, v in extra_defaults.items():
            conn.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v))

        cur = conn.execute("SELECT value FROM settings WHERE key = 'initialized'")
        if cur.fetchone() is None:
            ts = now_kst()
            defaults = {
                "initialized": "1",
                "school_name": "피클초등학교 (연습용)",
                "grade_class": "3학년 2반",
                "teacher_name": "담임 선생님",
                "welcome_msg": "우리 반 공지사항과 안내사항을 확인하는 공간입니다.",
                "admin_pw_hash": hash_pw("1234"),
                "admin_pw_is_default": "1",
                "last_updated": ts,
                "revision": "1",
                "weather_region": "서울",
            }
            for k, v in defaults.items():
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (k, v)
                )

            sample_links_1 = json.dumps(
                [
                    {"label": "EBS 온라인클래스 바로가기", "url": "https://oc.ebssw.kr"},
                    {"label": "국립어린이과학관 안내", "url": "https://www.csc.go.kr"},
                ],
                ensure_ascii=False,
            )
            conn.execute(
                """
                INSERT INTO posts (category, title, content, is_pinned, is_completed, links_json, created_at, updated_at, is_edited)
                VALUES ('중요', ?, ?, 1, 0, ?, ?, ?, 0)
                """,
                (
                    "온라인 담임 게시판 오픈 안내 (연습용)",
                    "안녕하세요, 우리 반 온라인 알림장입니다!\n중요한 공지사항은 상단에 고정되며, 안내문에 첨부된 사진·PDF·엑셀·한글 파일을 바로 내려받을 수 있어요.\n궁금한 점이 있으면 아래에 이름과 비밀번호를 입력해 댓글로 남겨주세요.\n\n[[버튼:EBS 온라인클래스 바로가기|https://oc.ebssw.kr]]",
                    sample_links_1,
                    ts,
                    ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO posts (category, title, content, is_pinned, is_completed, links_json, created_at, updated_at, is_edited)
                VALUES ('안내', ?, ?, 0, 0, '[]', ?, ?, 0)
                """,
                (
                    "이번 주 준비물 및 주간 안내",
                    "1. 실내화 및 개인 물통 챙겨오기\n2. 금요일 독서 시간용 책 1권 가져오기\n3. 체험학습 동의서는 관리자 모드에서 한글/PDF 파일로 올려 연습해 보세요!",
                    ts,
                    ts,
                ),
            )
            today_str = datetime.now(KST).strftime("%Y-%m-%d")
            conn.execute(
                "INSERT INTO calendar_events (event_date, title, description, color, created_at) VALUES (?, ?, ?, ?, ?)",
                (today_str, "온라인 알림장 시작!", "학사 일정을 달력에서 확인하세요.", "blue", ts),
            )
            conn.commit()
    finally:
        conn.close()


def bump_revision(conn):
    ts = now_kst()
    cur = conn.execute("SELECT value FROM settings WHERE key = 'revision'")
    row = cur.fetchone()
    rev = int(row["value"]) + 1 if row else 1
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('revision', ?)", (str(rev),)
    )
    conn.execute(
        "INSERT OR REPLACE INTO settings (key, value) VALUES ('last_updated', ?)", (ts,)
    )
    return ts, rev


def build_state(admin_pw=None):
    init_db()
    conn = get_db()
    try:
        is_admin = check_admin(conn, admin_pw) if admin_pw else False
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        s = {r["key"]: r["value"] for r in rows}
        public_settings = {
            "school_name": s.get("school_name", "우리 학교"),
            "grade_class": s.get("grade_class", "1학년 1반"),
            "teacher_name": s.get("teacher_name", "담임 선생님"),
            "welcome_msg": s.get("welcome_msg", ""),
            "last_updated": s.get("last_updated", ""),
            "revision": int(s.get("revision", "1")),
            "admin_pw_is_default": s.get("admin_pw_is_default", "1") == "1",
            "weather_province": s.get("weather_province", "서울특별시"),
            "weather_city": s.get("weather_city", "서울 전체(중구)"),
            "neis_office_code": s.get("neis_office_code", ""),
            "neis_school_code": s.get("neis_school_code", ""),
            "neis_school_name": s.get("neis_school_name", ""),
            "neis_school_addr": s.get("neis_school_addr", ""),
            "popup_enabled": s.get("popup_enabled", "1") == "1",
            "popup_title": s.get("popup_title", "📢 안내"),
            "popup_content": s.get("popup_content", "공지부터 누르세요"),
            "ql_position": s.get("ql_position", "left_top"),
            "ql_size": s.get("ql_size", "normal"),
            "quick_nav": quick_nav_payload(parse_quick_nav(s.get("quick_nav", ""))),
            "is_admin": bool(is_admin),
        }

        today_str = datetime.now(KST).strftime("%Y-%m-%d")
        expired_rows = conn.execute(
            "SELECT id FROM posts WHERE publish_end != '' AND publish_end < ? AND (is_completed = 0 OR is_pinned = 1)",
            (today_str,),
        ).fetchall()
        if expired_rows:
            conn.execute(
                "UPDATE posts SET is_completed = 1, is_pinned = 0 WHERE publish_end != '' AND publish_end < ? AND (is_completed = 0 OR is_pinned = 1)",
                (today_str,),
            )
            conn.commit()

        post_rows = conn.execute(
            "SELECT * FROM posts ORDER BY is_pinned DESC, is_completed ASC, sort_order DESC, id DESC"
        ).fetchall()
        att_rows = conn.execute(
            "SELECT id, post_id, filename, mime_type, size_bytes, created_at FROM attachments ORDER BY created_at ASC"
        ).fetchall()
        cmt_rows = conn.execute(
            "SELECT id, post_id, author, content, is_secret, created_at FROM comments ORDER BY id ASC"
        ).fetchall()

        att_by_post = {}
        for a in att_rows:
            att_by_post.setdefault(a["post_id"], []).append(
                {
                    "id": a["id"],
                    "filename": a["filename"],
                    "mime_type": a["mime_type"],
                    "size_bytes": a["size_bytes"],
                    "created_at": a["created_at"],
                }
            )

        cmt_by_post = {}
        for c in cmt_rows:
            is_sec = bool(c["is_secret"])
            cmt_by_post.setdefault(c["post_id"], []).append(
                {
                    "id": c["id"],
                    "author": c["author"],
                    "content": c["content"] if (not is_sec or is_admin) else "",
                    "is_secret": is_sec,
                    "created_at": c["created_at"],
                }
            )

        posts = []
        for p in post_rows:
            pub_start = p["publish_start"] or ""
            pub_end = p["publish_end"] or ""
            if (not is_admin) and pub_start and pub_start > today_str:
                continue
            try:
                links = json.loads(p["links_json"] or "[]")
            except Exception:
                links = []
            posts.append(
                {
                    "id": p["id"],
                    "category": p["category"] or "",
                    "audience": p["audience"] or "전체",
                    "title": p["title"],
                    "content": p["content"],
                    "is_pinned": bool(p["is_pinned"]),
                    "is_completed": bool(p["is_completed"]),
                    "sort_order": int(p["sort_order"] or 0),
                    "publish_start": pub_start,
                    "publish_end": pub_end,
                    "links": links,
                    "created_at": p["created_at"],
                    "updated_at": p["updated_at"],
                    "is_edited": bool(p["is_edited"]),
                    "attachments": att_by_post.get(p["id"], []),
                    "comments": cmt_by_post.get(p["id"], []),
                }
            )

        cal_rows = conn.execute(
            "SELECT id, event_date, title, description, color, created_at FROM calendar_events ORDER BY event_date ASC, id ASC"
        ).fetchall()
        calendar_events = [
            {
                "id": e["id"],
                "event_date": e["event_date"],
                "title": e["title"],
                "description": e["description"],
                "color": e["color"],
                "created_at": e["created_at"],
            }
            for e in cal_rows
        ]

        ql_rows = conn.execute(
            "SELECT id, title, url, sort_order, created_at FROM quick_links ORDER BY sort_order ASC, id ASC"
        ).fetchall()
        quick_links = [
            {
                "id": q["id"],
                "title": q["title"],
                "url": q["url"],
                "sort_order": int(q["sort_order"] or 0),
                "created_at": q["created_at"],
            }
            for q in ql_rows
        ]

        direct_messages = []
        chat_rooms = []
        if is_admin:
            dm_rows = conn.execute(
                "SELECT id, sender_role, student_name, sender_name, sender_info, content, reply_text, replied_at, created_at FROM direct_messages ORDER BY id DESC"
            ).fetchall()
            direct_messages = [
                {
                    "id": m["id"],
                    "sender_role": m["sender_role"] or "학생",
                    "student_name": m["student_name"] or m["sender_name"],
                    "sender_name": m["sender_name"],
                    "sender_info": m["sender_info"],
                    "content": m["content"],
                    "reply_text": m["reply_text"] or "",
                    "replied_at": m["replied_at"] or "",
                    "created_at": m["created_at"],
                }
                for m in dm_rows
            ]
            cr_rows = conn.execute(
                """
                SELECT r.id, r.role, r.student_name, r.contact_info, r.created_at, r.updated_at,
                       (SELECT COUNT(*) FROM chat_messages cm WHERE cm.room_id = r.id) AS msg_count,
                       (SELECT cm.content FROM chat_messages cm WHERE cm.room_id = r.id ORDER BY cm.id DESC LIMIT 1) AS last_msg
                FROM chat_rooms r
                ORDER BY r.updated_at DESC, r.id DESC
                """
            ).fetchall()
            chat_rooms = [
                {
                    "id": r["id"],
                    "role": r["role"],
                    "student_name": r["student_name"],
                    "contact_info": r["contact_info"],
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                    "msg_count": r["msg_count"],
                    "last_msg": r["last_msg"] or "",
                }
                for r in cr_rows
            ]

        return {
            "settings": public_settings,
            "posts": posts,
            "calendar_events": calendar_events,
            "quick_links": quick_links,
            "direct_messages": direct_messages,
            "chat_rooms": chat_rooms,
            "weather_provinces": {p: list(cities.keys()) for p, cities in WEATHER_PROVINCES.items()},
        }
    finally:
        conn.close()


def check_admin(conn, password):
    if not password:
        return False
    if is_admin_token(password):
        return verify_admin_token(conn, password)
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'admin_pw_hash'"
    ).fetchone()
    if not row:
        return False
    return verify_pw(password, row["value"])


@app.get("/api/load")
def load():
    admin_pw = request.headers.get("X-Admin-Pw", "")
    return jsonify(build_state(admin_pw=admin_pw))


@app.get("/api/data")
def get_data():
    admin_pw = request.headers.get("X-Admin-Pw", "")
    return jsonify(build_state(admin_pw=admin_pw))


@app.post("/api/admin/verify")
def admin_verify():
    init_db()
    data = request.get_json(silent=True) or {}
    pw = str(data.get("password", "")).strip()
    token_in = str(data.get("token", "")).strip()
    remember = data.get("remember")
    if isinstance(remember, str):
        remember = remember.strip().lower() not in ("0", "false", "off", "no", "")
    remember = bool(remember)
    conn = get_db()
    ok = False
    new_token = ""
    try:
        if token_in:
            ok = verify_admin_token(conn, token_in)
            credential = token_in
        else:
            ok = check_admin(conn, pw)
            credential = pw
        if ok:
            # 기억하기로 로그인했거나 이미 토큰으로 복원한 경우 만료 기간이 늘어난 토큰을 계속 쓴다.
            if remember or token_in:
                new_token = make_admin_token(conn)
    finally:
        conn.close()
    if ok:
        resp = {"ok": True, "state": build_state(admin_pw=credential)}
        if new_token:
            resp["token"] = new_token
        return jsonify(resp)
    return jsonify({"ok": False})


@app.post("/api/settings")
def update_settings():
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", ""))
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        for field in (
            "school_name",
            "grade_class",
            "teacher_name",
            "welcome_msg",
            "weather_province",
            "weather_city",
            "neis_office_code",
            "neis_school_code",
            "neis_school_name",
            "neis_school_addr",
        ):
            if field in data:
                val = str(data[field]).strip()
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (field, val),
                )

        # 접속 안내 팝업 설정
        if "popup_enabled" in data:
            raw = data.get("popup_enabled")
            if isinstance(raw, bool):
                enabled = "1" if raw else "0"
            else:
                enabled = "0" if str(raw).strip().lower() in ("0", "false", "off", "no", "") else "1"
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('popup_enabled', ?)",
                (enabled,),
            )
        if "popup_title" in data:
            title = str(data.get("popup_title", "")).strip()[:60]
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('popup_title', ?)",
                (title or "📢 안내",),
            )
        if "popup_content" in data:
            content = str(data.get("popup_content", "")).strip()[:1000]
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('popup_content', ?)",
                (content or "공지부터 누르세요",),
            )

        # 바로가기 구역 위치·크기 설정
        if "ql_position" in data:
            pos = str(data.get("ql_position", "")).strip()
            if pos in ("top", "left_top", "left_cal", "right_top"):
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES ('ql_position', ?)",
                    (pos,),
                )
        if "ql_size" in data:
            size = str(data.get("ql_size", "")).strip()
            if size in ("sm", "normal", "lg", "xl"):
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES ('ql_size', ?)",
                    (size,),
                )

        # 상단 빠른 이동 버튼 5개의 순서·크기
        if "quick_nav" in data:
            cur = conn.execute("SELECT value FROM settings WHERE key = 'quick_nav'").fetchone()
            base = parse_quick_nav(cur["value"] if cur else "")
            items = parse_quick_nav(data.get("quick_nav") or [], base=base)
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('quick_nav', ?)",
                (json.dumps(items, ensure_ascii=False),),
            )

        new_pw = str(data.get("new_admin_pw", "")).strip()
        used_token = is_admin_token(admin_pw)
        if new_pw:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('admin_pw_hash', ?)",
                (hash_pw(new_pw),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('admin_pw_is_default', '0')"
            )
            admin_pw = new_pw

        bump_revision(conn)
        conn.commit()
        # 토큰으로 입장 중이었거나 비밀번호를 바꿨으면 새 토큰을 발급한다(바뀐 해시 기준).
        new_token = make_admin_token(conn) if (used_token or bool(new_pw)) else ""
        result_state = build_state(admin_pw=new_pw if new_pw else admin_pw)
    finally:
        conn.close()
    resp = {"ok": True, "state": result_state}
    if new_token:
        resp["token"] = new_token
    return jsonify(resp)


@app.post("/api/posts")
def create_post():
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", ""))
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        raw_cat = data.get("category", "")
        if isinstance(raw_cat, list):
            cats = [str(c).strip() for c in raw_cat if str(c).strip() in ("조회", "종례", "안내", "중요")]
        else:
            cats = [c.strip() for c in str(raw_cat).split(",") if c.strip() in ("조회", "종례", "안내", "중요")]
        category = ",".join(dict.fromkeys(cats))

        raw_aud = data.get("audience", "전체")
        if isinstance(raw_aud, list):
            auds = [str(a).strip() for a in raw_aud if str(a).strip() in ("학생", "학부모")]
        else:
            s_aud = str(raw_aud).strip()
            if s_aud == "전체":
                auds = ["학생", "학부모"]
            else:
                auds = [a.strip() for a in s_aud.split(",") if a.strip() in ("학생", "학부모")]
        if not auds:
            auds = ["학생", "학부모"]
        audience = ",".join(dict.fromkeys(auds))
        title = str(data.get("title", "")).strip()
        content = str(data.get("content", "")).strip()
        if not title:
            return jsonify({"ok": False, "error": "제목을 입력해 주세요."}), 400

        is_pinned = 1 if data.get("is_pinned") else 0
        is_completed = 1 if data.get("is_completed") else 0
        publish_start = str(data.get("publish_start", "")).strip()
        publish_end = str(data.get("publish_end", "")).strip()
        today_str = datetime.now(KST).strftime("%Y-%m-%d")
        if publish_end and publish_end < today_str:
            is_completed = 1
            is_pinned = 0
        links = data.get("links") or []
        clean_links = []
        for lk in links:
            url = str(lk.get("url", "")).strip()
            label = str(lk.get("label", "")).strip()
            if url:
                if not (url.startswith("http://") or url.startswith("https://")):
                    url = "https://" + url
                clean_links.append({"label": label or url, "url": url})

        ts = now_kst()
        max_order_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS mx FROM posts").fetchone()
        next_order = int(max_order_row["mx"]) + 1
        cur = conn.execute(
            """
            INSERT INTO posts (category, audience, title, content, is_pinned, is_completed, sort_order, publish_start, publish_end, links_json, created_at, updated_at, is_edited)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (category, audience, title, content, is_pinned, is_completed, next_order, publish_start, publish_end, json.dumps(clean_links, ensure_ascii=False), ts, ts),
        )
        post_id = cur.lastrowid
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "post_id": post_id, "state": build_state(admin_pw=admin_pw)})


@app.put("/api/posts/<int:post_id>")
def update_post(post_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", ""))
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        row = conn.execute("SELECT id FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "게시글을 찾을 수 없습니다."}), 404

        raw_cat = data.get("category", "")
        if isinstance(raw_cat, list):
            cats = [str(c).strip() for c in raw_cat if str(c).strip() in ("조회", "종례", "안내", "중요")]
        else:
            cats = [c.strip() for c in str(raw_cat).split(",") if c.strip() in ("조회", "종례", "안내", "중요")]
        category = ",".join(dict.fromkeys(cats))

        raw_aud = data.get("audience", "전체")
        if isinstance(raw_aud, list):
            auds = [str(a).strip() for a in raw_aud if str(a).strip() in ("학생", "학부모")]
        else:
            s_aud = str(raw_aud).strip()
            if s_aud == "전체":
                auds = ["학생", "학부모"]
            else:
                auds = [a.strip() for a in s_aud.split(",") if a.strip() in ("학생", "학부모")]
        if not auds:
            auds = ["학생", "학부모"]
        audience = ",".join(dict.fromkeys(auds))
        title = str(data.get("title", "")).strip()
        content = str(data.get("content", "")).strip()
        if not title:
            return jsonify({"ok": False, "error": "제목을 입력해 주세요."}), 400

        is_pinned = 1 if data.get("is_pinned") else 0
        is_completed = 1 if data.get("is_completed") else 0
        publish_start = str(data.get("publish_start", "")).strip()
        publish_end = str(data.get("publish_end", "")).strip()
        today_str = datetime.now(KST).strftime("%Y-%m-%d")
        if publish_end and publish_end < today_str:
            is_completed = 1
            is_pinned = 0
        links = data.get("links") or []
        clean_links = []
        for lk in links:
            url = str(lk.get("url", "")).strip()
            label = str(lk.get("label", "")).strip()
            if url:
                if not (url.startswith("http://") or url.startswith("https://")):
                    url = "https://" + url
                clean_links.append({"label": label or url, "url": url})

        ts = now_kst()
        conn.execute(
            """
            UPDATE posts
            SET category = ?, audience = ?, title = ?, content = ?, is_pinned = ?, is_completed = ?, publish_start = ?, publish_end = ?, links_json = ?, updated_at = ?, is_edited = 1
            WHERE id = ?
            """,
            (category, audience, title, content, is_pinned, is_completed, publish_start, publish_end, json.dumps(clean_links, ensure_ascii=False), ts, post_id),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.post("/api/posts/<int:post_id>/pin")
def toggle_pin(post_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", ""))
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        row = conn.execute("SELECT is_pinned FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "게시글을 찾을 수 없습니다."}), 404

        new_pin = 0 if row["is_pinned"] else 1
        conn.execute(
            "UPDATE posts SET is_pinned = ?, updated_at = ? WHERE id = ?",
            (new_pin, now_kst(), post_id),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.post("/api/posts/<int:post_id>/complete")
def toggle_complete(post_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", ""))
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        row = conn.execute("SELECT is_completed FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "게시글을 찾을 수 없습니다."}), 404

        new_comp = 0 if row["is_completed"] else 1
        conn.execute(
            "UPDATE posts SET is_completed = ?, updated_at = ? WHERE id = ?",
            (new_comp, now_kst(), post_id),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.post("/api/posts/<int:post_id>/move")
def move_post(post_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", ""))
    direction = str(data.get("direction", "")).strip()
    if direction not in ("up", "down"):
        return jsonify({"ok": False, "error": "이동 방향이 올바르지 않습니다."}), 400
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        target = conn.execute(
            "SELECT id, is_pinned, is_completed FROM posts WHERE id = ?", (post_id,)
        ).fetchone()
        if not target:
            return jsonify({"ok": False, "error": "게시글을 찾을 수 없습니다."}), 404

        # Normalize sort_order across all posts to guarantee unique descending values
        all_rows = conn.execute(
            "SELECT id FROM posts ORDER BY sort_order DESC, id DESC"
        ).fetchall()
        total = len(all_rows)
        for idx, r in enumerate(all_rows):
            conn.execute("UPDATE posts SET sort_order = ? WHERE id = ?", (total - idx, r["id"]))

        group_rows = conn.execute(
            "SELECT id, sort_order FROM posts WHERE is_pinned = ? AND is_completed = ? ORDER BY sort_order DESC, id DESC",
            (target["is_pinned"], target["is_completed"]),
        ).fetchall()
        idx_list = [r["id"] for r in group_rows]
        if post_id not in idx_list:
            return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})

        pos = idx_list.index(post_id)
        swap_pos = pos - 1 if direction == "up" else pos + 1
        if 0 <= swap_pos < len(group_rows):
            a = group_rows[pos]
            b = group_rows[swap_pos]
            conn.execute("UPDATE posts SET sort_order = ? WHERE id = ?", (b["sort_order"], a["id"]))
            conn.execute("UPDATE posts SET sort_order = ? WHERE id = ?", (a["sort_order"], b["id"]))
            bump_revision(conn)
            conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.delete("/api/posts/<int:post_id>")
def delete_post(post_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", ""))
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        atts = conn.execute(
            "SELECT id FROM attachments WHERE post_id = ?", (post_id,)
        ).fetchall()
        upload_dir = get_upload_dir()
        for a in atts:
            p = os.path.join(upload_dir, a["id"])
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

        conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.post("/api/upload_init")
def upload_init():
    init_db()
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        if not check_admin(conn, str(data.get("admin_pw", ""))):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        filename = str(data.get("filename", "file")).strip() or "file"
        mime_type = str(data.get("mime_type", "application/octet-stream")).strip()
        total_chunks = int(data.get("total_chunks", 1))
        size_bytes = int(data.get("size_bytes", 0))
        if size_bytes > 15 * 1024 * 1024:
            return jsonify({"ok": False, "error": "파일 크기는 15MB 이하만 업로드할 수 있습니다."}), 400

        file_id = secrets.token_hex(12)
        conn.execute(
            """
            INSERT INTO upload_sessions (id, filename, mime_type, total_chunks, size_bytes, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (file_id, filename, mime_type, total_chunks, size_bytes, now_kst()),
        )
        conn.commit()
        return jsonify({"ok": True, "file_id": file_id})
    finally:
        conn.close()


@app.post("/api/upload_chunk")
def upload_chunk():
    init_db()
    data = request.get_json(silent=True) or {}
    file_id = str(data.get("file_id", "")).strip()
    chunk_index = int(data.get("chunk_index", 0))
    b64_data = str(data.get("data", ""))
    post_id = data.get("post_id")
    is_last = bool(data.get("is_last"))

    conn = get_db()
    try:
        if not check_admin(conn, str(data.get("admin_pw", ""))):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        sess = conn.execute(
            "SELECT * FROM upload_sessions WHERE id = ?", (file_id,)
        ).fetchone()
        if not sess:
            return jsonify({"ok": False, "error": "업로드 세션을 찾을 수 없습니다."}), 404

        raw = base64.b64decode(b64_data)
        upload_dir = get_upload_dir()
        part_path = os.path.join(upload_dir, f"{file_id}.part.{chunk_index}")
        with open(part_path, "wb") as f:
            f.write(raw)

        if is_last:
            final_path = os.path.join(upload_dir, file_id)
            with open(final_path, "wb") as out:
                for i in range(sess["total_chunks"]):
                    p = os.path.join(upload_dir, f"{file_id}.part.{i}")
                    if os.path.exists(p):
                        with open(p, "rb") as pf:
                            out.write(pf.read())
                        try:
                            os.remove(p)
                        except OSError:
                            pass
            if post_id:
                conn.execute(
                    """
                    INSERT INTO attachments (id, post_id, filename, mime_type, size_bytes, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        file_id,
                        int(post_id),
                        sess["filename"],
                        sess["mime_type"],
                        sess["size_bytes"],
                        now_kst(),
                    ),
                )
                conn.execute("DELETE FROM upload_sessions WHERE id = ?", (file_id,))
                bump_revision(conn)
                conn.commit()
            return jsonify({"ok": True, "done": True, "file_id": file_id, "state": build_state()})

        return jsonify({"ok": True, "done": False})
    finally:
        conn.close()


@app.delete("/api/attachments/<file_id>")
def delete_attachment(file_id):
    init_db()
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        if not check_admin(conn, str(data.get("admin_pw", ""))):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        conn.execute("DELETE FROM attachments WHERE id = ?", (file_id,))
        p = os.path.join(get_upload_dir(), file_id)
        if os.path.exists(p):
            try:
                os.remove(p)
            except OSError:
                pass
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state()})


@app.get("/api/file/<file_id>")
def get_file_raw(file_id):
    init_db()
    conn = get_db()
    try:
        att = conn.execute(
            "SELECT * FROM attachments WHERE id = ?", (file_id,)
        ).fetchone()
        if not att:
            return jsonify({"ok": False, "error": "파일을 찾을 수 없습니다."}), 404
        path = os.path.join(get_upload_dir(), file_id)
        if not os.path.exists(path):
            return jsonify({"ok": False, "error": "파일 데이터가 없습니다."}), 404

        chunk_param = request.args.get("chunk")
        if chunk_param is not None:
            idx = int(chunk_param)
            with open(path, "rb") as f:
                f.seek(idx * CHUNK_SIZE)
                chunk_bytes = f.read(CHUNK_SIZE)
            total_chunks = max(1, math.ceil(att["size_bytes"] / CHUNK_SIZE))
            return jsonify(
                {
                    "ok": True,
                    "filename": att["filename"],
                    "mime_type": att["mime_type"],
                    "size_bytes": att["size_bytes"],
                    "chunk_index": idx,
                    "total_chunks": total_chunks,
                    "data": base64.b64encode(chunk_bytes).decode("ascii"),
                }
            )

        with open(path, "rb") as f:
            raw = f.read()
        return Response(
            raw,
            mimetype=att["mime_type"] or "application/octet-stream",
            headers={
                "Content-Disposition": f'inline; filename="{att["filename"]}"'
            },
        )
    finally:
        conn.close()


@app.post("/api/posts/<int:post_id>/comments")
def add_comment(post_id):
    init_db()
    data = request.get_json(silent=True) or {}
    author = str(data.get("author", "")).strip()
    pw = str(data.get("password", "")).strip()
    content = str(data.get("content", "")).strip()
    is_secret = 1 if data.get("is_secret") else 0
    admin_pw = str(data.get("admin_pw", "")).strip()
    if not author:
        return jsonify({"ok": False, "error": "이름을 입력해 주세요."}), 400
    if not pw:
        return jsonify({"ok": False, "error": "비밀번호를 입력해 주세요."}), 400
    if not content:
        return jsonify({"ok": False, "error": "댓글 내용을 입력해 주세요."}), 400

    conn = get_db()
    try:
        post = conn.execute("SELECT id FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not post:
            return jsonify({"ok": False, "error": "게시글을 찾을 수 없습니다."}), 404

        conn.execute(
            """
            INSERT INTO comments (post_id, author, pw_hash, content, is_secret, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (post_id, author[:30], hash_pw(pw), content[:500], is_secret, now_kst()),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.post("/api/comments/<int:comment_id>/reveal")
def reveal_comment(comment_id):
    init_db()
    data = request.get_json(silent=True) or {}
    pw = str(data.get("password", "")).strip()
    admin_pw = str(data.get("admin_pw", "")).strip()

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT pw_hash, content FROM comments WHERE id = ?", (comment_id,)
        ).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "댓글을 찾을 수 없습니다."}), 404

        if check_admin(conn, admin_pw) or verify_pw(pw, row["pw_hash"]):
            return jsonify({"ok": True, "content": row["content"]})
        return jsonify({"ok": False, "error": "비밀번호가 맞지 않습니다."}), 403
    finally:
        conn.close()


@app.delete("/api/comments/<int:comment_id>")
def delete_comment(comment_id):
    init_db()
    data = request.get_json(silent=True) or {}
    pw = str(data.get("password", "")).strip()
    admin_pw = str(data.get("admin_pw", "")).strip()

    conn = get_db()
    try:
        row = conn.execute(
            "SELECT pw_hash FROM comments WHERE id = ?", (comment_id,)
        ).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "댓글을 찾을 수 없습니다."}), 404

        is_admin = check_admin(conn, admin_pw)
        if not is_admin and not verify_pw(pw, row["pw_hash"]):
            return jsonify({"ok": False, "error": "비밀번호가 맞지 않습니다."}), 403

        conn.execute("DELETE FROM comments WHERE id = ?", (comment_id,))
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


# --- Calendar (학사 일정) ---
@app.post("/api/calendar")
def add_calendar_event():
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        event_date = str(data.get("event_date", "")).strip()
        title = str(data.get("title", "")).strip()
        description = str(data.get("description", "")).strip()
        color = str(data.get("color", "blue")).strip()
        if color not in ("blue", "red", "green", "amber", "purple"):
            color = "blue"
        if not event_date or len(event_date) != 10:
            return jsonify({"ok": False, "error": "날짜를 선택해 주세요."}), 400
        if not title:
            return jsonify({"ok": False, "error": "일정 제목을 입력해 주세요."}), 400

        conn.execute(
            "INSERT INTO calendar_events (event_date, title, description, color, created_at) VALUES (?, ?, ?, ?, ?)",
            (event_date, title[:80], description[:300], color, now_kst()),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.put("/api/calendar/<int:event_id>")
def update_calendar_event(event_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        row = conn.execute("SELECT id FROM calendar_events WHERE id = ?", (event_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "일정을 찾을 수 없습니다."}), 404

        event_date = str(data.get("event_date", "")).strip()
        title = str(data.get("title", "")).strip()
        description = str(data.get("description", "")).strip()
        color = str(data.get("color", "blue")).strip()
        if color not in ("blue", "red", "green", "amber", "purple"):
            color = "blue"
        if not event_date or len(event_date) != 10:
            return jsonify({"ok": False, "error": "날짜를 선택해 주세요."}), 400
        if not title:
            return jsonify({"ok": False, "error": "일정 제목을 입력해 주세요."}), 400

        conn.execute(
            "UPDATE calendar_events SET event_date = ?, title = ?, description = ?, color = ? WHERE id = ?",
            (event_date, title[:80], description[:300], color, event_id),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.delete("/api/calendar/<int:event_id>")
def delete_calendar_event(event_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403
        conn.execute("DELETE FROM calendar_events WHERE id = ?", (event_id,))
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


# --- 빠로가기 링크 (Quick links) ---
def normalize_link_url(raw):
    url = str(raw or "").strip()
    if not url:
        return ""
    if not (url.lower().startswith("http://") or url.lower().startswith("https://")):
        url = "https://" + url
    return url[:600]


@app.post("/api/quick_links")
def create_quick_link():
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        title = str(data.get("title", "")).strip()
        url = normalize_link_url(data.get("url", ""))
        if not title:
            return jsonify({"ok": False, "error": "바로가기 이름을 입력해 주세요."}), 400
        if not url:
            return jsonify({"ok": False, "error": "주소(URL)를 입력해 주세요."}), 400

        count_row = conn.execute("SELECT COUNT(*) AS c FROM quick_links").fetchone()
        if int(count_row["c"] or 0) >= 100:
            return jsonify({"ok": False, "error": "바로가기는 100개까지 등록할 수 있습니다."}), 400

        order_row = conn.execute("SELECT COALESCE(MAX(sort_order), 0) AS m FROM quick_links").fetchone()
        next_order = int(order_row["m"] or 0) + 1
        conn.execute(
            "INSERT INTO quick_links (title, url, sort_order, created_at) VALUES (?, ?, ?, ?)",
            (title[:40], url, next_order, now_kst()),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.put("/api/quick_links/<int:link_id>")
def update_quick_link(link_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        row = conn.execute("SELECT id FROM quick_links WHERE id = ?", (link_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "바로가기를 찾을 수 없습니다."}), 404

        title = str(data.get("title", "")).strip()
        url = normalize_link_url(data.get("url", ""))
        if not title:
            return jsonify({"ok": False, "error": "바로가기 이름을 입력해 주세요."}), 400
        if not url:
            return jsonify({"ok": False, "error": "주소(URL)를 입력해 주세요."}), 400

        conn.execute(
            "UPDATE quick_links SET title = ?, url = ? WHERE id = ?",
            (title[:40], url, link_id),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.post("/api/quick_links/<int:link_id>/move")
def move_quick_link(link_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    direction = str(data.get("direction", "")).strip()
    if direction not in ("up", "down"):
        return jsonify({"ok": False, "error": "이동 방향이 올바르지 않습니다."}), 400
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        rows = conn.execute(
            "SELECT id FROM quick_links ORDER BY sort_order ASC, id ASC"
        ).fetchall()
        ids = [r["id"] for r in rows]
        if link_id not in ids:
            return jsonify({"ok": False, "error": "바로가기를 찾을 수 없습니다."}), 404

        # Normalize sort_order first so links with equal values still move correctly
        for idx, rid in enumerate(ids):
            conn.execute(
                "UPDATE quick_links SET sort_order = ? WHERE id = ?", (idx + 1, rid)
            )

        pos = ids.index(link_id)
        swap_pos = pos - 1 if direction == "up" else pos + 1
        if 0 <= swap_pos < len(ids):
            conn.execute(
                "UPDATE quick_links SET sort_order = ? WHERE id = ?", (swap_pos + 1, ids[pos])
            )
            conn.execute(
                "UPDATE quick_links SET sort_order = ? WHERE id = ?", (pos + 1, ids[swap_pos])
            )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.delete("/api/quick_links/<int:link_id>")
def delete_quick_link(link_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403
        conn.execute("DELETE FROM quick_links WHERE id = ?", (link_id,))
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


# --- 1:1 Direct Messages (담임 1:1 메시지) ---
@app.post("/api/messages")
def send_direct_message():
    init_db()
    data = request.get_json(silent=True) or {}
    sender_role = str(data.get("sender_role", "학생")).strip()
    if sender_role not in ("학생", "학부모"):
        sender_role = "학생"
    student_name = str(data.get("student_name", "") or data.get("sender_name", "")).strip()
    sender_info = str(data.get("sender_info", "")).strip()
    pw = str(data.get("password", "")).strip()
    content = str(data.get("content", "")).strip()
    if not student_name:
        return jsonify({"ok": False, "error": "학생 이름을 입력해 주세요."}), 400
    if not pw:
        return jsonify({"ok": False, "error": "확인·수정용 비밀번호를 입력해 주세요."}), 400
    if not content:
        return jsonify({"ok": False, "error": "메시지 내용을 입력해 주세요."}), 400

    conn = get_db()
    try:
        conn.execute(
            """
            INSERT INTO direct_messages (sender_role, student_name, sender_name, sender_info, pw_hash, content, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (sender_role, student_name[:30], student_name[:30], sender_info[:60], hash_pw(pw), content[:1000], now_kst()),
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.post("/api/messages/my")
def get_my_direct_messages():
    init_db()
    data = request.get_json(silent=True) or {}
    student_name = str(data.get("student_name", "")).strip()
    pw = str(data.get("password", "")).strip()
    if not student_name or not pw:
        return jsonify({"ok": False, "error": "학생 이름과 비밀번호를 입력해 주세요."}), 400

    conn = get_db()
    try:
        rows = conn.execute(
            "SELECT id, sender_role, student_name, sender_info, pw_hash, content, reply_text, replied_at, created_at FROM direct_messages WHERE student_name = ? OR sender_name = ? ORDER BY id DESC",
            (student_name, student_name),
        ).fetchall()
        matched = []
        for r in rows:
            if r["pw_hash"] and verify_pw(pw, r["pw_hash"]):
                matched.append(
                    {
                        "id": r["id"],
                        "sender_role": r["sender_role"] or "학생",
                        "student_name": r["student_name"] or student_name,
                        "sender_info": r["sender_info"] or "",
                        "content": r["content"],
                        "reply_text": r["reply_text"] or "",
                        "replied_at": r["replied_at"] or "",
                        "created_at": r["created_at"],
                    }
                )
        return jsonify({"ok": True, "messages": matched})
    finally:
        conn.close()


@app.put("/api/messages/<int:msg_id>")
def update_direct_message(msg_id):
    init_db()
    data = request.get_json(silent=True) or {}
    pw = str(data.get("password", "")).strip()
    content = str(data.get("content", "")).strip()
    if not content:
        return jsonify({"ok": False, "error": "수정할 내용을 입력해 주세요."}), 400

    conn = get_db()
    try:
        row = conn.execute("SELECT pw_hash FROM direct_messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "메시지를 찾을 수 없습니다."}), 404
        if not row["pw_hash"] or not verify_pw(pw, row["pw_hash"]):
            return jsonify({"ok": False, "error": "비밀번호가 맞지 않습니다."}), 403
        conn.execute("UPDATE direct_messages SET content = ? WHERE id = ?", (content[:1000], msg_id))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True})


@app.post("/api/messages/<int:msg_id>/reply")
def reply_direct_message(msg_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    reply_text = str(data.get("reply_text", "")).strip()
    if not reply_text:
        return jsonify({"ok": False, "error": "답장 내용을 입력해 주세요."}), 400
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403
        row = conn.execute("SELECT id FROM direct_messages WHERE id = ?", (msg_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "메시지를 찾을 수 없습니다."}), 404
        conn.execute(
            "UPDATE direct_messages SET reply_text = ?, replied_at = ? WHERE id = ?",
            (reply_text[:1000], now_kst(), msg_id),
        )
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


@app.delete("/api/messages/<int:msg_id>")
def delete_direct_message(msg_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403
        conn.execute("DELETE FROM direct_messages WHERE id = ?", (msg_id,))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


# --- 1:1 Chat Rooms (실시간 채팅 + 파일 전송) ---
def _authorize_chat(conn, room_id, password, admin_pw):
    if admin_pw and check_admin(conn, admin_pw):
        return True, True
    row = conn.execute("SELECT pw_hash FROM chat_rooms WHERE id = ?", (room_id,)).fetchone()
    if not row:
        return False, False
    if password and verify_pw(password, row["pw_hash"]):
        return True, False
    return False, False


def _get_room_payload(conn, room_id):
    r = conn.execute("SELECT id, role, student_name, contact_info, created_at, updated_at FROM chat_rooms WHERE id = ?", (room_id,)).fetchone()
    if not r:
        return None, []
    msgs = conn.execute(
        "SELECT id, sender_type, sender_label, content, attachment_id, attachment_name, attachment_mime, attachment_size, created_at FROM chat_messages WHERE room_id = ? ORDER BY id ASC",
        (room_id,),
    ).fetchall()
    return (
        {
            "id": r["id"],
            "role": r["role"],
            "student_name": r["student_name"],
            "contact_info": r["contact_info"],
            "created_at": r["created_at"],
            "updated_at": r["updated_at"],
        },
        [
            {
                "id": m["id"],
                "sender_type": m["sender_type"],
                "sender_label": m["sender_label"],
                "content": m["content"],
                "attachment_id": m["attachment_id"],
                "attachment_name": m["attachment_name"],
                "attachment_mime": m["attachment_mime"],
                "attachment_size": m["attachment_size"],
                "created_at": m["created_at"],
            }
            for m in msgs
        ],
    )


@app.post("/api/chat/enter")
def enter_chat_room():
    init_db()
    data = request.get_json(silent=True) or {}
    role = str(data.get("role", "학생")).strip()
    if role not in ("학생", "학부모"):
        role = "학생"
    student_name = str(data.get("student_name", "")).strip()
    contact_info = str(data.get("contact_info", "")).strip()
    pw = str(data.get("password", "")).strip()
    if not student_name:
        return jsonify({"ok": False, "error": "학생 이름을 입력해 주세요."}), 400
    if not pw:
        return jsonify({"ok": False, "error": "비밀번호를 입력해 주세요."}), 400

    conn = get_db()
    try:
        existing = conn.execute(
            "SELECT id, pw_hash FROM chat_rooms WHERE role = ? AND student_name = ? ORDER BY id DESC LIMIT 1",
            (role, student_name[:30]),
        ).fetchone()
        if existing:
            if not verify_pw(pw, existing["pw_hash"]):
                return jsonify({"ok": False, "error": "이미 같은 이름의 채팅방이 있습니다. 비밀번호가 맞지 않아요."}), 403
            room_id = existing["id"]
        else:
            ts = now_kst()
            cur = conn.execute(
                "INSERT INTO chat_rooms (role, student_name, contact_info, pw_hash, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (role, student_name[:30], contact_info[:60], hash_pw(pw), ts, ts),
            )
            room_id = cur.lastrowid
            conn.commit()
        room, msgs = _get_room_payload(conn, room_id)
        return jsonify({"ok": True, "room": room, "messages": msgs})
    finally:
        conn.close()


@app.get("/api/chat/rooms/<int:room_id>/messages")
def get_chat_messages(room_id):
    init_db()
    admin_pw = request.headers.get("X-Admin-Pw", "")
    chat_pw = request.headers.get("X-Chat-Pw", "")
    conn = get_db()
    try:
        ok, _ = _authorize_chat(conn, room_id, chat_pw, admin_pw)
        if not ok:
            return jsonify({"ok": False, "error": "채팅방 접근 권한이 없습니다."}), 403
        room, msgs = _get_room_payload(conn, room_id)
        if not room:
            return jsonify({"ok": False, "error": "채팅방을 찾을 수 없습니다."}), 404
        return jsonify({"ok": True, "room": room, "messages": msgs})
    finally:
        conn.close()


@app.post("/api/chat/rooms/<int:room_id>/messages")
def post_chat_message(room_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    chat_pw = str(data.get("password", "")).strip()
    content = str(data.get("content", "")).strip()
    att_id = str(data.get("attachment_id", "")).strip()
    att_name = str(data.get("attachment_name", "")).strip()
    att_mime = str(data.get("attachment_mime", "")).strip()
    att_size = int(data.get("attachment_size", 0) or 0)
    if not content and not att_id:
        return jsonify({"ok": False, "error": "메시지나 파일을 입력해 주세요."}), 400

    conn = get_db()
    try:
        ok, is_adm = _authorize_chat(conn, room_id, chat_pw, admin_pw)
        if not ok:
            return jsonify({"ok": False, "error": "채팅방 접근 권한이 없습니다."}), 403
        room, _ = _get_room_payload(conn, room_id)
        if not room:
            return jsonify({"ok": False, "error": "채팅방을 찾을 수 없습니다."}), 404

        if is_adm:
            t_row = conn.execute("SELECT value FROM settings WHERE key = 'teacher_name'").fetchone()
            sender_type = "admin"
            sender_label = (t_row["value"] if t_row else "") or "담임 선생님"
        else:
            sender_type = "user"
            sender_label = f"{room['student_name']} ({room['role']})"

        ts = now_kst()
        conn.execute(
            """
            INSERT INTO chat_messages (room_id, sender_type, sender_label, content, attachment_id, attachment_name, attachment_mime, attachment_size, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (room_id, sender_type, sender_label, content[:1500], att_id, att_name[:120], att_mime[:100], att_size, ts),
        )
        conn.execute("UPDATE chat_rooms SET updated_at = ? WHERE id = ?", (ts, room_id))
        conn.commit()
        room, msgs = _get_room_payload(conn, room_id)
        return jsonify({"ok": True, "room": room, "messages": msgs})
    finally:
        conn.close()


@app.post("/api/chat/upload_init")
def chat_upload_init():
    init_db()
    data = request.get_json(silent=True) or {}
    room_id = int(data.get("room_id", 0) or 0)
    admin_pw = str(data.get("admin_pw", "")).strip()
    chat_pw = str(data.get("password", "")).strip()
    conn = get_db()
    try:
        ok, _ = _authorize_chat(conn, room_id, chat_pw, admin_pw)
        if not ok:
            return jsonify({"ok": False, "error": "파일 업로드 권한이 없습니다."}), 403
        filename = str(data.get("filename", "file")).strip() or "file"
        mime_type = str(data.get("mime_type", "application/octet-stream")).strip()
        total_chunks = int(data.get("total_chunks", 1))
        size_bytes = int(data.get("size_bytes", 0))
        if size_bytes > 15 * 1024 * 1024:
            return jsonify({"ok": False, "error": "파일 크기는 15MB 이하만 업로드할 수 있습니다."}), 400
        file_id = "chat_" + secrets.token_hex(12)
        conn.execute(
            "INSERT INTO upload_sessions (id, filename, mime_type, total_chunks, size_bytes, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (file_id, filename, mime_type, total_chunks, size_bytes, now_kst()),
        )
        conn.commit()
        return jsonify({"ok": True, "file_id": file_id})
    finally:
        conn.close()


@app.post("/api/chat/upload_chunk")
def chat_upload_chunk():
    init_db()
    data = request.get_json(silent=True) or {}
    room_id = int(data.get("room_id", 0) or 0)
    admin_pw = str(data.get("admin_pw", "")).strip()
    chat_pw = str(data.get("password", "")).strip()
    file_id = str(data.get("file_id", "")).strip()
    chunk_index = int(data.get("chunk_index", 0))
    b64_data = str(data.get("data", ""))
    is_last = bool(data.get("is_last"))

    conn = get_db()
    try:
        ok, _ = _authorize_chat(conn, room_id, chat_pw, admin_pw)
        if not ok:
            return jsonify({"ok": False, "error": "파일 업로드 권한이 없습니다."}), 403
        sess = conn.execute("SELECT * FROM upload_sessions WHERE id = ?", (file_id,)).fetchone()
        if not sess:
            return jsonify({"ok": False, "error": "업로드 세션을 찾을 수 없습니다."}), 404
        raw = base64.b64decode(b64_data)
        upload_dir = get_upload_dir()
        part_path = os.path.join(upload_dir, f"{file_id}.part.{chunk_index}")
        with open(part_path, "wb") as f:
            f.write(raw)
        if is_last:
            final_path = os.path.join(upload_dir, file_id)
            with open(final_path, "wb") as out:
                for i in range(sess["total_chunks"]):
                    p = os.path.join(upload_dir, f"{file_id}.part.{i}")
                    if os.path.exists(p):
                        with open(p, "rb") as pf:
                            out.write(pf.read())
                        try:
                            os.remove(p)
                        except OSError:
                            pass
            conn.execute("DELETE FROM upload_sessions WHERE id = ?", (file_id,))
            conn.commit()
            return jsonify({
                "ok": True,
                "done": True,
                "file_id": file_id,
                "filename": sess["filename"],
                "mime_type": sess["mime_type"],
                "size_bytes": sess["size_bytes"],
            })
        return jsonify({"ok": True, "done": False})
    finally:
        conn.close()


@app.get("/api/chat/file/<file_id>")
def get_chat_file(file_id):
    init_db()
    conn = get_db()
    try:
        msg = conn.execute(
            "SELECT attachment_name, attachment_mime, attachment_size FROM chat_messages WHERE attachment_id = ?",
            (file_id,),
        ).fetchone()
        if not msg:
            return jsonify({"ok": False, "error": "파일을 찾을 수 없습니다."}), 404
        path = os.path.join(get_upload_dir(), file_id)
        if not os.path.exists(path):
            return jsonify({"ok": False, "error": "파일 데이터가 없습니다."}), 404

        chunk_param = request.args.get("chunk")
        if chunk_param is not None:
            idx = int(chunk_param)
            with open(path, "rb") as f:
                f.seek(idx * CHUNK_SIZE)
                chunk_bytes = f.read(CHUNK_SIZE)
            total_chunks = max(1, math.ceil((msg["attachment_size"] or 1) / CHUNK_SIZE))
            return jsonify({
                "ok": True,
                "filename": msg["attachment_name"],
                "mime_type": msg["attachment_mime"],
                "size_bytes": msg["attachment_size"],
                "chunk_index": idx,
                "total_chunks": total_chunks,
                "data": base64.b64encode(chunk_bytes).decode("ascii"),
            })

        with open(path, "rb") as f:
            raw = f.read()
        return Response(
            raw,
            mimetype=msg["attachment_mime"] or "application/octet-stream",
            headers={"Content-Disposition": f'inline; filename="{msg["attachment_name"]}"'},
        )
    finally:
        conn.close()


@app.delete("/api/chat/rooms/<int:room_id>")
def delete_chat_room(room_id):
    init_db()
    data = request.get_json(silent=True) or {}
    admin_pw = str(data.get("admin_pw", "")).strip()
    conn = get_db()
    try:
        if not check_admin(conn, admin_pw):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403
        files = conn.execute(
            "SELECT attachment_id FROM chat_messages WHERE room_id = ? AND attachment_id != ''",
            (room_id,),
        ).fetchall()
        upload_dir = get_upload_dir()
        for f in files:
            p = os.path.join(upload_dir, f["attachment_id"])
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        conn.execute("DELETE FROM chat_rooms WHERE id = ?", (room_id,))
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state(admin_pw=admin_pw)})


# --- Weather (Open-Meteo) ---
def _wmo_info(code):
    if code == 0:
        return ("맑음", "☀️")
    if code in (1, 2):
        return ("구름 조금", "⛅")
    if code == 3:
        return ("흐림", "☁️")
    if code in (45, 48):
        return ("안개", "🌫️")
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return ("비", "🌧️")
    if code in (71, 73, 75, 77, 85, 86):
        return ("눈", "❄️")
    if code in (95, 96, 99):
        return ("천둥번개", "⛈️")
    return ("맑음", "🌤️")


@app.get("/api/weather")
def get_weather():
    init_db()
    province = request.args.get("province", "").strip()
    city = request.args.get("city", "").strip()
    if not province or not city:
        conn = get_db()
        try:
            rows = conn.execute(
                "SELECT key, value FROM settings WHERE key IN ('weather_province', 'weather_city')"
            ).fetchall()
            s = {r["key"]: r["value"] for r in rows}
            if not province:
                province = s.get("weather_province", "서울특별시")
            if not city:
                city = s.get("weather_city", "")
        finally:
            conn.close()
    if province not in WEATHER_PROVINCES:
        province = "서울특별시"
    cities = WEATHER_PROVINCES[province]
    if city not in cities:
        city = next(iter(cities.keys()))

    cache_key = f"{province}:{city}"
    now_ts = time.time()
    cached = _weather_cache.get(cache_key)
    if cached and now_ts - cached["ts"] < 900:
        return jsonify(cached["data"])

    lat, lon = cities[city]
    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        "&current=temperature_2m,relative_humidity_2m,weather_code"
        "&daily=temperature_2m_max,temperature_2m_min,weather_code"
        "&timezone=Asia%2FSeoul&forecast_days=1"
    )
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "OnlineHomeroom/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        cur = payload.get("current", {})
        daily = payload.get("daily", {})
        code = int(cur.get("weather_code", 0))
        label, icon = _wmo_info(code)
        result = {
            "ok": True,
            "province": province,
            "city": city,
            "region": f"{province} {city}",
            "temp": round(float(cur.get("temperature_2m", 0)), 1),
            "humidity": cur.get("relative_humidity_2m"),
            "max_temp": round(float((daily.get("temperature_2m_max") or [0])[0]), 1),
            "min_temp": round(float((daily.get("temperature_2m_min") or [0])[0]), 1),
            "label": label,
            "icon": icon,
        }
        _weather_cache[cache_key] = {"ts": now_ts, "data": result}
        return jsonify(result)
    except Exception:
        return jsonify({"ok": False, "province": province, "city": city, "error": "날씨 정보를 불러오지 못했습니다."})


# --- NEIS School Search & Meals ---
@app.get("/api/schools/search")
def search_schools():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"ok": True, "schools": []})
    params = urllib.parse.urlencode({"Type": "json", "SCHUL_NM": q, "pSize": "20"})
    url = f"https://open.neis.go.kr/hub/schoolInfo?{params}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "OnlineHomeroom/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows = []
        if "schoolInfo" in payload and len(payload["schoolInfo"]) > 1:
            rows = payload["schoolInfo"][1].get("row", [])
        schools = [
            {
                "office_code": r.get("ATPT_OFCDC_SC_CODE", ""),
                "office_name": r.get("ATPT_OFCDC_SC_NM", ""),
                "school_code": r.get("SD_SCHUL_CODE", ""),
                "school_name": r.get("SCHUL_NM", ""),
                "kind": r.get("SCHUL_KND_SC_NM", ""),
                "addr": r.get("ORG_RDNMA", ""),
            }
            for r in rows
        ]
        return jsonify({"ok": True, "schools": schools})
    except Exception:
        return jsonify({"ok": False, "schools": [], "error": "학교 검색 중 오류가 발생했습니다."})


@app.get("/api/meals")
def get_meals():
    init_db()
    date_str = request.args.get("date", "").strip()
    if not date_str:
        date_str = datetime.now(KST).strftime("%Y-%m-%d")
    ymd = date_str.replace("-", "")

    office_code = request.args.get("office_code", "").strip()
    school_code = request.args.get("school_code", "").strip()
    school_name = request.args.get("school_name", "").strip()

    if not office_code or not school_code:
        conn = get_db()
        try:
            rows = conn.execute(
                "SELECT key, value FROM settings WHERE key IN ('neis_office_code', 'neis_school_code', 'neis_school_name')"
            ).fetchall()
            s = {r["key"]: r["value"] for r in rows}
            office_code = s.get("neis_office_code", "")
            school_code = s.get("neis_school_code", "")
            school_name = s.get("neis_school_name", "")
        finally:
            conn.close()

    if not office_code or not school_code:
        return jsonify({"ok": True, "configured": False, "date": date_str, "meals": []})

    cache_key = f"{office_code}:{school_code}:{ymd}"
    now_ts = time.time()
    cached = _meal_cache.get(cache_key)
    if cached and now_ts - cached["ts"] < 1800:
        return jsonify(cached["data"])

    params = urllib.parse.urlencode(
        {
            "Type": "json",
            "ATPT_OFCDC_SC_CODE": office_code,
            "SD_SCHUL_CODE": school_code,
            "MLSV_YMD": ymd,
        }
    )
    url = f"https://open.neis.go.kr/hub/mealServiceDietInfo?{params}"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "OnlineHomeroom/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        meals = []
        if "mealServiceDietInfo" in payload and len(payload["mealServiceDietInfo"]) > 1:
            rows = payload["mealServiceDietInfo"][1].get("row", [])
            for r in rows:
                raw_dish = r.get("DDISH_NM", "")
                dishes = [d.strip() for d in raw_dish.replace("<br/>", "\n").split("\n") if d.strip()]
                meals.append(
                    {
                        "type": r.get("MMEAL_SC_NM", "중식"),
                        "dishes": dishes,
                        "cal": r.get("CAL_INFO", ""),
                    }
                )
        result = {
            "ok": True,
            "configured": True,
            "school_name": school_name,
            "date": date_str,
            "meals": meals,
        }
        _meal_cache[cache_key] = {"ts": now_ts, "data": result}
        return jsonify(result)
    except Exception:
        return jsonify(
            {
                "ok": False,
                "configured": True,
                "school_name": school_name,
                "date": date_str,
                "meals": [],
                "error": "급식 정보를 불러오지 못했습니다.",
            }
        )


@app.get("/")
def serve_index():
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "index.html"), "r", encoding="utf-8") as f:
        return Response(f.read(), mimetype="text/html")


init_db()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
