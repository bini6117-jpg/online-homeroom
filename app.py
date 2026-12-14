import base64
import hashlib
import math
import os
import secrets
import sqlite3
from datetime import datetime, timezone, timedelta

from flask import Flask, jsonify, request, Response

app = Flask(__name__)

KST = timezone(timedelta(hours=9))
CHUNK_SIZE = 100 * 1024  # 100 KB raw bytes per chunk (safe under 192 KB limit)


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
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                is_pinned INTEGER NOT NULL DEFAULT 0,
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
            """
        )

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
            }
            for k, v in defaults.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v)
                )

            import json

            sample_links_1 = json.dumps(
                [
                    {"label": "EBS 온라인클래스 바로가기", "url": "https://oc.ebssw.kr"},
                    {"label": "국립어린이과학관 안내", "url": "https://www.csc.go.kr"},
                ],
                ensure_ascii=False,
            )
            conn.execute(
                """
                INSERT INTO posts (title, content, is_pinned, links_json, created_at, updated_at, is_edited)
                VALUES (?, ?, 1, ?, ?, ?, 0)
                """,
                (
                    "온라인 담임 게시판 오픈 안내 (연습용)",
                    "안녕하세요, 우리 반 온라인 알림장입니다!\n중요한 공지사항은 상단에 고정되며, 안내문에 첨부된 사진·PDF·엑셀·한글 파일을 바로 내려받을 수 있어요.\n궁금한 점이 있으면 아래에 이름과 비밀번호를 입력해 댓글로 남겨주세요.",
                    sample_links_1,
                    ts,
                    ts,
                ),
            )
            conn.execute(
                """
                INSERT INTO posts (title, content, is_pinned, links_json, created_at, updated_at, is_edited)
                VALUES (?, ?, 0, '[]', ?, ?, 0)
                """,
                (
                    "이번 주 준비물 및 주간 안내",
                    "1. 실내화 및 개인 물통 챙겨오기\n2. 금요일 독서 시간용 책 1권 가져오기\n3. 체험학습 동의서는 관리자 모드에서 한글/PDF 파일로 올려 연습해 보세요!",
                    ts,
                    ts,
                ),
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


def build_state():
    import json

    init_db()
    conn = get_db()
    try:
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
        }

        post_rows = conn.execute(
            "SELECT * FROM posts ORDER BY is_pinned DESC, id DESC"
        ).fetchall()
        att_rows = conn.execute(
            "SELECT id, post_id, filename, mime_type, size_bytes, created_at FROM attachments ORDER BY created_at ASC"
        ).fetchall()
        cmt_rows = conn.execute(
            "SELECT id, post_id, author, content, created_at FROM comments ORDER BY id ASC"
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
            cmt_by_post.setdefault(c["post_id"], []).append(
                {
                    "id": c["id"],
                    "author": c["author"],
                    "content": c["content"],
                    "created_at": c["created_at"],
                }
            )

        posts = []
        for p in post_rows:
            try:
                links = json.loads(p["links_json"] or "[]")
            except Exception:
                links = []
            posts.append(
                {
                    "id": p["id"],
                    "title": p["title"],
                    "content": p["content"],
                    "is_pinned": bool(p["is_pinned"]),
                    "links": links,
                    "created_at": p["created_at"],
                    "updated_at": p["updated_at"],
                    "is_edited": bool(p["is_edited"]),
                    "attachments": att_by_post.get(p["id"], []),
                    "comments": cmt_by_post.get(p["id"], []),
                }
            )

        return {"settings": public_settings, "posts": posts}
    finally:
        conn.close()


def check_admin(conn, password):
    if not password:
        return False
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'admin_pw_hash'"
    ).fetchone()
    if not row:
        return False
    return verify_pw(password, row["value"])


@app.get("/api/load")
def load():
    return jsonify(build_state())


@app.get("/api/data")
def get_data():
    return jsonify(build_state())


@app.post("/api/admin/verify")
def admin_verify():
    init_db()
    data = request.get_json(silent=True) or {}
    pw = str(data.get("password", ""))
    conn = get_db()
    try:
        ok = check_admin(conn, pw)
        return jsonify({"ok": ok})
    finally:
        conn.close()


@app.post("/api/settings")
def update_settings():
    init_db()
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        if not check_admin(conn, str(data.get("admin_pw", ""))):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        for field in ("school_name", "grade_class", "teacher_name", "welcome_msg"):
            if field in data:
                val = str(data[field]).strip()
                conn.execute(
                    "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                    (field, val),
                )

        new_pw = str(data.get("new_admin_pw", "")).strip()
        if new_pw:
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('admin_pw_hash', ?)",
                (hash_pw(new_pw),),
            )
            conn.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES ('admin_pw_is_default', '0')"
            )

        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state()})


@app.post("/api/posts")
def create_post():
    import json

    init_db()
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        if not check_admin(conn, str(data.get("admin_pw", ""))):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        title = str(data.get("title", "")).strip()
        content = str(data.get("content", "")).strip()
        if not title:
            return jsonify({"ok": False, "error": "제목을 입력해 주세요."}), 400

        is_pinned = 1 if data.get("is_pinned") else 0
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
        cur = conn.execute(
            """
            INSERT INTO posts (title, content, is_pinned, links_json, created_at, updated_at, is_edited)
            VALUES (?, ?, ?, ?, ?, ?, 0)
            """,
            (title, content, is_pinned, json.dumps(clean_links, ensure_ascii=False), ts, ts),
        )
        post_id = cur.lastrowid
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "post_id": post_id, "state": build_state()})


@app.put("/api/posts/<int:post_id>")
def update_post(post_id):
    import json

    init_db()
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        if not check_admin(conn, str(data.get("admin_pw", ""))):
            return jsonify({"ok": False, "error": "관리자 비밀번호가 맞지 않습니다."}), 403

        row = conn.execute("SELECT id FROM posts WHERE id = ?", (post_id,)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "게시글을 찾을 수 없습니다."}), 404

        title = str(data.get("title", "")).strip()
        content = str(data.get("content", "")).strip()
        if not title:
            return jsonify({"ok": False, "error": "제목을 입력해 주세요."}), 400

        is_pinned = 1 if data.get("is_pinned") else 0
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
            SET title = ?, content = ?, is_pinned = ?, links_json = ?, updated_at = ?, is_edited = 1
            WHERE id = ?
            """,
            (title, content, is_pinned, json.dumps(clean_links, ensure_ascii=False), ts, post_id),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state()})


@app.post("/api/posts/<int:post_id>/pin")
def toggle_pin(post_id):
    init_db()
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        if not check_admin(conn, str(data.get("admin_pw", ""))):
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
    return jsonify({"ok": True, "state": build_state()})


@app.delete("/api/posts/<int:post_id>")
def delete_post(post_id):
    init_db()
    data = request.get_json(silent=True) or {}
    conn = get_db()
    try:
        if not check_admin(conn, str(data.get("admin_pw", ""))):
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
    return jsonify({"ok": True, "state": build_state()})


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
            INSERT INTO comments (post_id, author, pw_hash, content, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (post_id, author[:30], hash_pw(pw), content[:500], now_kst()),
        )
        bump_revision(conn)
        conn.commit()
    finally:
        conn.close()
    return jsonify({"ok": True, "state": build_state()})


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
    return jsonify({"ok": True, "state": build_state()})


if __name__ == "__main__":
    @app.get("/")
    def serve_index():
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "index.html"), "r", encoding="utf-8") as f:
            return Response(f.read(), mimetype="text/html")

    init_db()
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="0.0.0.0", port=port)
