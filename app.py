import hashlib
import hmac
import math
import os
import random
import secrets
import threading
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row
from flask import Flask, render_template, request, jsonify, redirect, session
from bldl_data import AVAILABLE_LETTERS, QUESTION_BANK

app = Flask(__name__)

# 讓 Flask 自動重新載入修改過的 HTML 模板
app.config["TEMPLATES_AUTO_RELOAD"] = True
app.jinja_env.auto_reload = True

app.secret_key = os.environ.get(
    "SESSION_SECRET",
    "guess-number-secret-change-this",
)

CHEAT_CODE = "112358132134558914423337761098715972584418167651094617711"
SUPPORTED_LEVELS = {100, 1000, 10000}
MAX_GAME_NUMBER = 2_147_483_647
MAX_USERNAME_LENGTH = 80

_schema_lock = threading.Lock()
_schema_ready = False


def _legacy_dedupe_leaderboard(conn):
    """Historical cleanup retained for reference; never run during startup."""
    conn.execute("""
        WITH ranked AS (
            SELECT
                id,
                ROW_NUMBER() OVER (
                    PARTITION BY level, LOWER(username)
                    ORDER BY
                        attempts ASC,
                        time_taken ASC,
                        created_at ASC,
                        id ASC
                ) AS rn
            FROM leaderboard
        )
        DELETE FROM leaderboard
        USING ranked
        WHERE leaderboard.id = ranked.id
          AND ranked.rn > 1
    """)
    conn.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS
            leaderboard_level_username_unique
        ON leaderboard (level, LOWER(username))
    """)


def _legacy_prune_leaderboard(conn, level):
    """Historical top-50 pruning retained for reference; never called."""
    conn.execute(
        """
        DELETE FROM leaderboard
        WHERE level = %s
          AND id NOT IN (
              SELECT id
              FROM leaderboard
              WHERE level = %s
              ORDER BY
                  attempts ASC,
                  time_taken ASC,
                  created_at ASC,
                  id ASC
              LIMIT 50
          )
        """,
        (level, level),
    )


def get_player_id():
    """
    使用 Flask session 識別目前的玩家。
    同一個瀏覽器保留 session cookie 時，個人紀錄就能持續存在。
    """
    player_id = session.get("player_id")

    if not player_id:
        player_id = secrets.token_urlsafe(32)
        session["player_id"] = player_id

    return player_id


@contextmanager
def db_connection():
    """Connect to Neon and initialize database tables and indexes."""
    global _schema_ready

    database_url = (
        os.environ.get("NEON_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
    )
    if not database_url:
        raise RuntimeError("NEON_DATABASE_URL or DATABASE_URL is not configured")

    conn = psycopg.connect(
        database_url,
        connect_timeout=10,
        row_factory=dict_row,
    )

    try:
        if not _schema_ready:
            with _schema_lock:
                if not _schema_ready:
                    conn.execute("""
                        CREATE TABLE IF NOT EXISTS personal_best_scores (
                            player_id TEXT NOT NULL,
                            level INTEGER NOT NULL
                                CHECK (level IN (100, 1000, 10000)),
                            attempts INTEGER NOT NULL
                                CHECK (attempts > 0),
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            PRIMARY KEY (player_id, level)
                        )
                    """)

                    conn.execute("""
                        CREATE TABLE IF NOT EXISTS leaderboard (
                            id BIGSERIAL PRIMARY KEY,
                            level INTEGER NOT NULL,
                            username VARCHAR(80) NOT NULL,
                            attempts INTEGER NOT NULL
                                CHECK (attempts > 0),
                            time_taken DOUBLE PRECISION NOT NULL
                                CHECK (
                                    time_taken >= 0
                                    AND time_taken <= 86400
                                ),
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                    """)

                    conn.execute("""
                        CREATE INDEX IF NOT EXISTS leaderboard_ranking_idx
                        ON leaderboard (
                            level,
                            attempts,
                            time_taken,
                            created_at,
                            id
                        )
                    """)

                    conn.execute("""
                        CREATE TABLE IF NOT EXISTS checkers_leaderboard (
                            id BIGSERIAL PRIMARY KEY,
                            player_id TEXT NOT NULL UNIQUE,
                            username VARCHAR(80) NOT NULL DEFAULT '玩家',
                            time_taken_ms INTEGER NOT NULL
                                CHECK (time_taken_ms >= 0),
                            blue_steps INTEGER NOT NULL
                                CHECK (blue_steps > 0),
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                    """)

                    conn.execute("""
                        ALTER TABLE checkers_leaderboard
                        ADD COLUMN IF NOT EXISTS username VARCHAR(80)
                        NOT NULL DEFAULT '玩家'
                    """)

                    # 跳棋排行榜：先比藍方步數，再比完成時間。
                    conn.execute("""
                        CREATE INDEX IF NOT EXISTS checkers_leaderboard_ranking_idx
                        ON checkers_leaderboard (
                            time_taken_ms,
                            blue_steps,
                            created_at,
                            id
                        )
                    """)

                    conn.execute("""
                        CREATE INDEX IF NOT EXISTS checkers_leaderboard_steps_ranking_idx
                        ON checkers_leaderboard (
                            blue_steps,
                            time_taken_ms,
                            created_at,
                            id
                        )
                    """)

                    conn.commit()
                    _schema_ready = True

        yield conn
        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def parse_integer(value):
    if type(value) is int:
        return value

    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return None

    return None


def load_best(player_id, level):
    """取得目前玩家在指定難度的個人最佳紀錄。"""
    with db_connection() as conn:
        row = conn.execute(
            """
            SELECT attempts
            FROM personal_best_scores
            WHERE player_id = %s AND level = %s
            """,
            (player_id, level),
        ).fetchone()

    return row["attempts"] if row else None


def save_best(player_id, level, attempts):
    """
    更新個人最佳紀錄。
    回傳 (是否創下新紀錄, 更新後的最佳猜測次數)。
    """
    with db_connection() as conn:
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext(%s), %s)",
            (player_id, level),
        )

        row = conn.execute(
            """
            SELECT attempts
            FROM personal_best_scores
            WHERE player_id = %s AND level = %s
            FOR UPDATE
            """,
            (player_id, level),
        ).fetchone()

        if row is None:
            conn.execute(
                """
                INSERT INTO personal_best_scores (
                    player_id, level, attempts
                )
                VALUES (%s, %s, %s)
                """,
                (player_id, level, attempts),
            )
            return True, attempts

        previous_best = row["attempts"]

        if attempts < previous_best:
            conn.execute(
                """
                UPDATE personal_best_scores
                SET attempts = %s, updated_at = NOW()
                WHERE player_id = %s AND level = %s
                """,
                (attempts, player_id, level),
            )
            return True, attempts

        return False, previous_best


def get_leaderboard(level):
    with db_connection() as conn:
        rows = conn.execute(
            """
            WITH ranked_players AS (
                SELECT
                    username,
                    attempts,
                    time_taken,
                    created_at,
                    id,
                    ROW_NUMBER() OVER (
                        PARTITION BY LOWER(BTRIM(username))
                        ORDER BY
                            attempts ASC,
                            time_taken ASC,
                            created_at ASC,
                            id ASC
                    ) AS player_rank
                FROM leaderboard
                WHERE level = %s
            )
            SELECT username, attempts, time_taken, created_at
            FROM ranked_players
            WHERE player_rank = 1
            ORDER BY
                attempts ASC,
                time_taken ASC,
                created_at ASC,
                id ASC
            LIMIT 50
            """,
            (level,),
        ).fetchall()

    return [
        {
            "username": row["username"],
            "attempts": row["attempts"],
            "time_taken": row["time_taken"],
            "created_at": row["created_at"].isoformat(),
        }
        for row in rows
    ]


def get_checkers_leaderboard():
    """回傳跳棋前 50 名（先比藍方步數，再比完成時間），不公開 session player_id。"""
    with db_connection() as conn:
        rows = conn.execute(
            """
            WITH ranked_names AS (
                SELECT
                    username,
                    time_taken_ms,
                    blue_steps,
                    created_at,
                    id,
                    ROW_NUMBER() OVER (
                        PARTITION BY LOWER(BTRIM(username))
                        ORDER BY
                            blue_steps ASC,
                            time_taken_ms ASC,
                            created_at ASC,
                            id ASC
                    ) AS name_rank
                FROM checkers_leaderboard
            )
            SELECT username, time_taken_ms, blue_steps, created_at
            FROM ranked_names
            WHERE name_rank = 1
            ORDER BY
                blue_steps ASC,
                time_taken_ms ASC,
                created_at ASC,
                id ASC
            LIMIT 50
            """
        ).fetchall()

    return [
        {
            "rank": rank,
            "player": row["username"],
            "username": row["username"],
            "time_taken_ms": row["time_taken_ms"],
            "blue_steps": row["blue_steps"],
            "created_at": row["created_at"].isoformat(),
        }
        for rank, row in enumerate(rows, start=1)
    ]


@app.route("/")
def index():
    return render_template(
        "home.html",
        bldl_unlocked=bool(session.get("bldl_unlocked")),
    )


@app.route("/guess")
def guess_game():
    return render_template("index.html")


@app.route("/checkers")
def checkers_game():
    return render_template("checkers.html")


@app.route("/bldl")
def bldl_game():
    if not session.get("bldl_unlocked"):
        return redirect("/")

    return render_template(
        "bldl.html",
        unlocked=True,
    )


@app.route("/favicon.ico")
def favicon():
    return "", 204


@app.route("/api/profile", methods=["GET", "POST"])
def profile():
    """讀取或更新兩款遊戲共用的玩家暱稱。"""
    if request.method == "GET":
        return jsonify({"username": session.get("username", "")})

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    username = data.get("username")
    if not isinstance(username, str):
        return jsonify({"error": "Username is required"}), 400

    username = username.strip()
    if not username or len(username) > MAX_USERNAME_LENGTH:
        return jsonify({"error": "暱稱不可空白，且最多 80 個字元。"}), 400

    session["username"] = username
    get_player_id()
    return jsonify({"ok": True, "username": username})


@app.route("/api/start", methods=["POST"])
def start():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    mode = data.get("mode")

    if mode not in {"casual", "competitive"}:
        return jsonify({"error": "mode must be casual or competitive"}), 400

    min_val = parse_integer(data.get("min", 1))
    max_val = parse_integer(data.get("max", data.get("level", 100)))

    if min_val is None or max_val is None:
        return jsonify({"error": "Min and Max must be whole numbers"}), 400

    if min_val < 0 or max_val > MAX_GAME_NUMBER:
        return jsonify(
            {"error": f"Numbers must be between 0 and {MAX_GAME_NUMBER}"}
        ), 400

    if min_val >= max_val:
        return jsonify({"error": "Max must be greater than Min"}), 400

    if mode == "competitive" and (min_val != 1 or max_val not in SUPPORTED_LEVELS):
        return jsonify(
            {
                "error": (
                    "Competitive levels must be 100, 1000, or 10000 with a minimum of 1"
                )
            }
        ), 400

    get_player_id()

    session["num"] = random.randint(min_val, max_val)
    session["min"] = min_val
    session["max"] = max_val
    session["count"] = 0
    session["mode"] = mode
    session["difficulty"] = max_val if mode == "competitive" else 0

    return jsonify(
        {
            "ok": True,
            "min": min_val,
            "max": max_val,
        }
    )


@app.route("/api/guess", methods=["POST"])
def guess():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    submitted_guess = data.get("guess")
    num = session.get("num")

    if num is None:
        return jsonify({"error": "No game in progress"}), 400

    if str(submitted_guess).strip() == CHEAT_CODE:
        return jsonify(
            {
                "result": "cheat",
                "answer": num,
                "count": session.get("count", 0),
            }
        )

    a = parse_integer(submitted_guess)

    if a is None:
        return jsonify({"error": "Enter a valid number"}), 400

    cur_min = session.get("min")
    cur_max = session.get("max")
    count = session.get("count", 0)
    difficulty = session.get("difficulty", 0)

    if a < cur_min or a > cur_max:
        return jsonify(
            {"error": (f"Out of range! Guess between {cur_min} and {cur_max}")}
        ), 400

    count += 1
    session["count"] = count

    if a == num:
        best = None
        new_record = False

        if difficulty in SUPPORTED_LEVELS:
            player_id = get_player_id()

            try:
                new_record, best = save_best(
                    player_id,
                    difficulty,
                    count,
                )
            except Exception:
                app.logger.exception(
                    "Could not save personal best for level %s",
                    difficulty,
                )

                try:
                    best = load_best(player_id, difficulty)
                except Exception:
                    app.logger.exception(
                        "Could not load personal best for level %s",
                        difficulty,
                    )

        return jsonify(
            {
                "result": "win",
                "count": count,
                "new_record": new_record,
                "best": best,
            }
        )

    if a > num:
        session["max"] = a - 1
        hint = "Too high! Go lower."
    else:
        session["min"] = a + 1
        hint = "Too low! Go higher."

    return jsonify(
        {
            "result": "wrong",
            "hint": hint,
            "min": session["min"],
            "max": session["max"],
            "count": count,
        }
    )


@app.route("/api/best_scores", methods=["GET"])
def best_scores():
    """只回傳目前 session 玩家自己的紀錄。"""
    player_id = get_player_id()
    scores = {}

    try:
        for level in sorted(SUPPORTED_LEVELS):
            scores[level] = load_best(player_id, level)

        return jsonify(scores)

    except Exception:
        app.logger.exception("Could not load personal best scores")
        return jsonify({"error": "Personal records are temporarily unavailable"}), 503


@app.route("/api/clear_scores", methods=["POST"])
def clear_scores():
    """
    只清除目前 session 玩家自己的個人最佳紀錄。
    不會刪除或修改全球排行榜。
    """
    player_id = get_player_id()

    try:
        with db_connection() as conn:
            conn.execute(
                """
                DELETE FROM personal_best_scores
                WHERE player_id = %s
                """,
                (player_id,),
            )

        return jsonify({"ok": True, "message": "Personal records cleared."})

    except Exception:
        app.logger.exception("Could not clear personal best scores")
        return jsonify({"error": "Could not clear personal records right now."}), 503


@app.route("/api/leaderboard", methods=["GET"])
def leaderboard():
    level = parse_integer(request.args.get("level", "100"))

    if level not in SUPPORTED_LEVELS:
        return jsonify({"error": "Invalid leaderboard level"}), 400

    try:
        return jsonify(get_leaderboard(level))

    except Exception:
        app.logger.exception("Could not load leaderboard")
        return jsonify({"error": "Leaderboard is temporarily unavailable"}), 503


@app.route("/api/score", methods=["POST"])
def submit_score():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    username = session.get("username")
    if not isinstance(username, str) or not username.strip():
        username = data.get("username")
        if not isinstance(username, str):
            return jsonify({"error": "Username is required"}), 400
        username = username.strip()
        if not username or len(username) > MAX_USERNAME_LENGTH:
            return jsonify({"error": "Invalid username"}), 400
        session["username"] = username
    else:
        username = username.strip()

    level = parse_integer(data.get("level"))
    attempts = parse_integer(data.get("attempts"))

    if level not in SUPPORTED_LEVELS:
        return jsonify({"error": "Invalid level"}), 400

    if attempts is None or attempts < 1:
        return jsonify({"error": "Invalid attempts"}), 400

    try:
        time_taken = float(data.get("time_taken"))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid game time"}), 400

    if not math.isfinite(time_taken) or not 0 <= time_taken <= 86400:
        return jsonify({"error": "Invalid game time"}), 400

    try:
        with db_connection() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(%s)",
                (level,),
            )

            existing = conn.execute(
                """
                SELECT id, attempts, time_taken
                FROM leaderboard
                WHERE level = %s
                  AND LOWER(BTRIM(username)) = LOWER(%s)
                ORDER BY
                    attempts ASC,
                    time_taken ASC,
                    created_at ASC,
                    id ASC
                LIMIT 1
                """,
                (level, username),
            ).fetchone()

            improved = existing is None

            if existing is not None:
                improved = attempts < existing["attempts"] or (
                    attempts == existing["attempts"]
                    and time_taken < existing["time_taken"]
                )

            if improved and existing is None:
                conn.execute(
                    """
                    INSERT INTO leaderboard (
                        level, username, attempts, time_taken
                    )
                    VALUES (%s, %s, %s, %s)
                    """,
                    (level, username, attempts, time_taken),
                )

            elif improved:
                conn.execute(
                    """
                    UPDATE leaderboard
                    SET attempts = %s,
                        time_taken = %s,
                        created_at = NOW()
                    WHERE id = %s
                    """,
                    (attempts, time_taken, existing["id"]),
                )

            current = conn.execute(
                """
                WITH ranked_players AS (
                    SELECT
                        LOWER(BTRIM(username)) AS normalized_username,
                        attempts,
                        time_taken,
                        created_at,
                        id,
                        ROW_NUMBER() OVER (
                            PARTITION BY LOWER(BTRIM(username))
                            ORDER BY
                                attempts ASC,
                                time_taken ASC,
                                created_at ASC,
                                id ASC
                        ) AS player_rank
                    FROM leaderboard
                    WHERE level = %s
                )
                SELECT
                    ROW_NUMBER() OVER (
                        ORDER BY
                            attempts ASC,
                            time_taken ASC,
                            created_at ASC,
                            id ASC
                    ) AS rank,
                    normalized_username
                FROM ranked_players
                WHERE player_rank = 1
                ORDER BY
                    attempts ASC,
                    time_taken ASC,
                    created_at ASC,
                    id ASC
                """,
                (level,),
            ).fetchall()

            rank = next(
                (
                    row["rank"]
                    for row in current
                    if row["normalized_username"] == username.lower()
                ),
                None,
            )
            qualifies = rank is not None and rank <= 50

        return jsonify(
            {
                "ok": True,
                "updated": improved,
                "qualified": qualifies,
                "rank": rank if qualifies else None,
            }
        ), 201

    except Exception:
        app.logger.exception("Could not save leaderboard score")
        return jsonify({"error": "Could not save score right now"}), 503


@app.route("/api/checkers/leaderboard", methods=["GET"])
def checkers_leaderboard():
    try:
        return jsonify(get_checkers_leaderboard())
    except Exception:
        app.logger.exception("Could not load checkers leaderboard")
        return jsonify(
            {"error": "Checkers leaderboard is temporarily unavailable"}
        ), 503


@app.route("/api/checkers/score", methods=["POST"])
def submit_checkers_score():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    if data.get("winner") != "blue":
        return jsonify({"error": "Only a Blue win can be submitted"}), 400

    username = session.get("username")
    if not isinstance(username, str) or not username.strip():
        return jsonify(
            {"error": "請先設定共用暱稱，再提交跳棋成績。"}
        ), 400
    username = username.strip()

    time_taken_ms = parse_integer(data.get("time_taken_ms"))
    blue_steps = parse_integer(data.get("blue_steps"))

    if time_taken_ms is None or not 0 <= time_taken_ms <= 86_400_000:
        return jsonify({"error": "Invalid completion time"}), 400

    if blue_steps is None or not 1 <= blue_steps <= 1_000_000:
        return jsonify({"error": "Invalid Blue move count"}), 400

    player_id = get_player_id()

    try:
        with db_connection() as conn:
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))",
                (player_id,),
            )
            existing = conn.execute(
                """
                SELECT time_taken_ms, blue_steps
                FROM checkers_leaderboard
                WHERE player_id = %s
                FOR UPDATE
                """,
                (player_id,),
            ).fetchone()

            # 先比藍方步數，步數相同再比完成時間。
            improved = existing is None or (
                blue_steps < existing["blue_steps"]
                or (
                    blue_steps == existing["blue_steps"]
                    and time_taken_ms < existing["time_taken_ms"]
                )
            )

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO checkers_leaderboard (
                        player_id, username, time_taken_ms, blue_steps
                    )
                    VALUES (%s, %s, %s, %s)
                    """,
                    (player_id, username, time_taken_ms, blue_steps),
                )
            elif improved:
                conn.execute(
                    """
                    UPDATE checkers_leaderboard
                    SET username = %s,
                        time_taken_ms = %s,
                        blue_steps = %s,
                        created_at = NOW()
                    WHERE player_id = %s
                    """,
                    (username, time_taken_ms, blue_steps, player_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE checkers_leaderboard
                    SET username = %s
                    WHERE player_id = %s
                    """,
                    (username, player_id),
                )

            current = conn.execute(
                """
                WITH best_per_name AS (
                    SELECT
                        id,
                        LOWER(BTRIM(username)) AS normalized_username,
                        time_taken_ms,
                        blue_steps,
                        created_at,
                        ROW_NUMBER() OVER (
                            PARTITION BY LOWER(BTRIM(username))
                            ORDER BY
                                blue_steps ASC,
                                time_taken_ms ASC,
                                created_at ASC,
                                id ASC
                        ) AS name_rank
                    FROM checkers_leaderboard
                ),
                ranked_names AS (
                    SELECT
                        normalized_username,
                        time_taken_ms,
                        blue_steps,
                        ROW_NUMBER() OVER (
                            ORDER BY
                                blue_steps ASC,
                                time_taken_ms ASC,
                                created_at ASC,
                                id ASC
                        ) AS rank
                    FROM best_per_name
                    WHERE name_rank = 1
                )
                SELECT rank, time_taken_ms, blue_steps
                FROM ranked_names
                WHERE normalized_username = LOWER(BTRIM(%s))
                """,
                (username,),
            ).fetchone()

        return jsonify(
            {
                "ok": True,
                "updated": improved,
                "rank": current["rank"] if current else None,
                "best": (
                    {
                        "time_taken_ms": current["time_taken_ms"],
                        "blue_steps": current["blue_steps"],
                    }
                    if current
                    else None
                ),
            }
        ), 201

    except Exception:
        app.logger.exception("Could not save checkers score")
        return jsonify({"error": "Could not save checkers score right now"}), 503


@app.route("/api/bldl/unlock", methods=["POST"])
def bldl_unlock():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    supplied_password = data.get("password")
    if not isinstance(supplied_password, str):
        return jsonify({"error": "請輸入密碼。"}), 400

    expected_password = os.environ.get("BLDL_ACCESS_PASSWORD")
    if not expected_password:
        app.logger.error("BLDL_ACCESS_PASSWORD is not configured")
        return jsonify({"error": "BLDL 密碼尚未完成安全設定。"}), 503

    if not hmac.compare_digest(supplied_password, expected_password):
        session.pop("bldl_unlocked", None)
        return jsonify({"error": "密碼錯誤，請再試一次。"}), 401

    session["bldl_unlocked"] = True
    return jsonify({"ok": True})


@app.route("/api/bldl/questions", methods=["GET"])
def bldl_questions():
    if not session.get("bldl_unlocked"):
        return jsonify({"error": "請先輸入密碼。"}), 401

    return jsonify(
        {
            "questions": QUESTION_BANK,
            "available_letters": AVAILABLE_LETTERS,
        }
    )


@app.route("/api/bldl/lock", methods=["POST"])
def bldl_lock():
    session.pop("bldl_unlocked", None)
    return jsonify({"ok": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(
        host="0.0.0.0",
        port=port,
        debug=False,
    )