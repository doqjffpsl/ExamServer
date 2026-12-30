# -*- coding: utf-8 -*-
"""
학생 문제풀이 서버 (Python 기본 기능만 사용, 추가 설치 없음)

  학생용   : http://localhost:8000  (Cloudflare 터널로 외부에 공개)
  관리자용 : http://localhost:8001  (이 컴퓨터에서만 접속 가능)

실행:            python server.py
개인 코드 만들기: python server.py make-codes
"""
import csv
import io
import json
import os
import re
import secrets
import shutil
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(BASE_DIR, "web")
DATA_DIR = os.path.join(BASE_DIR, "data")
BACKUP_DIR = os.path.join(DATA_DIR, "backup")
CONFIG_FILE = os.path.join(BASE_DIR, "config.json")
QUESTIONS_FILE = os.path.join(BASE_DIR, "questions.json")
IMAGES_DIR = os.path.join(BASE_DIR, "images")
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".gif": "image/gif", ".webp": "image/webp"}
ALLOWED_IMAGES = set()     # questions.json에 적힌 이미지 파일만 내보냄
STUDENTS_FILE = os.path.join(BASE_DIR, "students.csv")
STATE_FILE = os.path.join(DATA_DIR, "results.json")
RESULTS_CSV = os.path.join(DATA_DIR, "results.csv")

ONLINE_SECONDS = 40        # 이 시간 안에 신호가 온 학생을 '접속 중'으로 봄
MAX_LOGIN_FAILS = 10       # 같은 이름으로 이만큼 틀리면
LOCK_SECONDS = 600         # 이 시간(초) 동안 로그인 잠금
CODE_CHARS = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"   # 헷갈리는 0/O, 1/I/L 제외
CODE_LENGTH = 6

DEFAULT_CONFIG = {
    "student_host": "127.0.0.1",
    "student_port": 8000,
    "admin_port": 8001,
    "admin_password": "admin1234",
    "deadline": "",
    "show_result_to_student": True,
    "show_wrong_to_student": True,
}


# ---------------------------------------------------------------- 파일 읽기
def stop(msg):
    print("\n[오류] " + msg)
    print("내용을 고친 뒤 다시 실행해 주세요.")
    try:
        input("\n엔터를 누르면 창이 닫힙니다...")
    except EOFError:
        pass
    sys.exit(1)


def read_text_any(path):
    """엑셀에서 저장한 CSV는 UTF-8 또는 CP949(ANSI)일 수 있어 둘 다 시도."""
    with open(path, "rb") as f:
        raw = f.read()
    for enc in ("utf-8-sig", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    stop(f"{os.path.basename(path)} 파일의 글자 인코딩을 읽을 수 없습니다.")


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(CONFIG_FILE):
        try:
            cfg.update(json.loads(read_text_any(CONFIG_FILE)))
        except json.JSONDecodeError as e:
            stop(f"config.json 형식이 잘못되었습니다: {e}")
    return cfg


def load_questions():
    if not os.path.exists(QUESTIONS_FILE):
        stop("questions.json 파일이 없습니다.")
    try:
        data = json.loads(read_text_any(QUESTIONS_FILE))
    except json.JSONDecodeError as e:
        stop(f"questions.json 형식이 잘못되었습니다 (줄 {e.lineno}): {e.msg}")
    qs = data.get("questions") or []
    if not qs:
        stop("questions.json 안에 문제가 하나도 없습니다.")
    seen = set()
    for i, q in enumerate(qs, 1):
        where = f"questions.json의 {i}번째 문제"
        if "id" not in q:
            q["id"] = i
        q["id"] = str(q["id"])
        if q["id"] in seen:
            stop(f"{where}: id '{q['id']}'가 중복됩니다.")
        seen.add(q["id"])
        if q.get("type") not in ("choice", "short"):
            stop(f"{where}: type은 \"choice\"(객관식) 또는 \"short\"(단답형)이어야 합니다.")
        imgs = q.get("images", q.get("image", []))
        imgs = [imgs] if isinstance(imgs, str) else list(imgs or [])
        for name in imgs:
            name = str(name)
            if name != os.path.basename(name) or os.path.splitext(name)[1].lower() not in IMAGE_TYPES:
                stop(f"{where}: 이미지 '{name}'은(는) images 폴더 안의 png/jpg 파일 이름만 적어 주세요.")
            if not os.path.isfile(os.path.join(IMAGES_DIR, name)):
                stop(f"{where}: images 폴더에 '{name}' 파일이 없습니다. (대소문자와 확장자 확인)")
            ALLOWED_IMAGES.add(name)
        q["images"] = [str(n) for n in imgs]
        q["text"] = str(q.get("text") or "")
        if not q["text"] and not q["images"]:
            stop(f"{where}: text(문제 내용)나 image(문제 이미지) 중 하나는 있어야 합니다.")
        if "answer" not in q:
            stop(f"{where}: answer(정답)가 없습니다.")
        if q["type"] == "choice":
            ch = q.get("choices") or []
            if isinstance(ch, int):            # "choices": 5 → 보기는 이미지에 있고 ①~⑤만 고름
                q["compact"] = True
                ch = q["choices"] = [str(i) for i in range(1, ch + 1)]
            if len(ch) < 2:
                stop(f"{where}: 객관식은 choices(보기)가 2개 이상 필요합니다.")
            answers = q["answer"] if isinstance(q["answer"], list) else [q["answer"]]
            for a in answers:
                if not str(a).isdigit() or not 1 <= int(a) <= len(ch):
                    stop(f"{where}: 객관식 정답은 보기 번호(1~{len(ch)})로 적어야 합니다.")
        q["points"] = float(q.get("points", 1))
        if q["points"].is_integer():
            q["points"] = int(q["points"])
    return {"title": data.get("title", "문제 풀이"), "notice": data.get("notice", ""), "questions": qs}


def read_student_rows():
    if not os.path.exists(STUDENTS_FILE):
        stop("students.csv 파일이 없습니다.")
    text = read_text_any(STUDENTS_FILE)
    reader = csv.reader(io.StringIO(text))
    rows = [r for r in reader if any(c.strip() for c in r)]
    if not rows:
        stop("students.csv가 비어 있습니다.")
    header = [h.strip() for h in rows[0]]
    for col in ("번호", "이름", "코드"):
        if col not in header:
            stop("students.csv 첫 줄에 '번호,이름,코드' 칸이 있어야 합니다.")
    return header, rows[1:]


def load_students():
    header, rows = read_student_rows()
    iN, iName, iCode = header.index("번호"), header.index("이름"), header.index("코드")
    students, missing = {}, []
    for r in rows:
        r = r + [""] * (len(header) - len(r))
        num, name, code = r[iN].strip(), r[iName].strip(), r[iCode].strip().upper()
        if not num:
            continue
        if num in students:
            stop(f"students.csv에 번호 '{num}'이(가) 두 번 있습니다.")
        if not code:
            missing.append(num)
        students[num] = {"name": name, "code": code}
    if missing:
        print(f"[주의] 개인 코드가 없는 학생 {len(missing)}명: {', '.join(missing[:10])}"
              f"{' ...' if len(missing) > 10 else ''}")
        print("       make_codes.bat 을 실행하면 코드가 자동으로 채워집니다. (이 학생들은 로그인 불가)")
    return students


def make_codes():
    header, rows = read_student_rows()
    iCode = header.index("코드")
    used = {r[iCode].strip().upper() for r in rows if len(r) > iCode and r[iCode].strip()}
    made = 0
    for r in rows:
        while len(r) < len(header):
            r.append("")
        if not r[iCode].strip():
            while True:
                c = "".join(secrets.choice(CODE_CHARS) for _ in range(CODE_LENGTH))
                if c not in used:
                    break
            used.add(c)
            r[iCode] = c
            made += 1
    try:
        with open(STUDENTS_FILE, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(header)
            w.writerows(rows)
    except PermissionError:
        stop("students.csv를 저장할 수 없습니다. 엑셀에서 열려 있다면 닫고 다시 실행해 주세요.")
    print(f"개인 코드 {made}개를 새로 만들었습니다. (이미 있던 코드는 그대로 둠)")
    print("students.csv 를 열어 학생들에게 코드를 나눠 주세요.")


def parse_deadline(s):
    s = (s or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = datetime.strptime(s, fmt)
            if fmt == "%Y-%m-%d":
                d = d.replace(hour=23, minute=59, second=59)
            return d
        except ValueError:
            pass
    stop("config.json의 deadline은 \"2026-12-31 23:59\" 형식으로 적어 주세요. (없으면 \"\")")


# ---------------------------------------------------------------- 채점
def norm(s):
    return re.sub(r"\s+", "", str(s)).lower()


def is_correct(q, given):
    if given is None or str(given).strip() == "":
        return False
    answers = q["answer"] if isinstance(q["answer"], list) else [q["answer"]]
    if q["type"] == "choice":
        return str(given).strip() in [str(a).strip() for a in answers]
    return norm(given) in [norm(a) for a in answers]


def grade(questions, answers):
    score, max_score, wrong_ids, wrong_no = 0, 0, [], []
    for i, q in enumerate(questions, 1):
        max_score += q["points"]
        if is_correct(q, answers.get(q["id"])):
            score += q["points"]
        else:
            wrong_ids.append(q["id"])
            wrong_no.append(i)
    return score, max_score, wrong_ids, wrong_no


# ---------------------------------------------------------------- 저장소
class Store:
    def __init__(self, cfg, quiz, students):
        self.cfg = cfg
        self.quiz = quiz
        self.students = students
        self.deadline = parse_deadline(cfg.get("deadline"))
        self.lock = threading.Lock()
        self.tokens = {}       # token -> 번호
        self.last_seen = {}    # 번호 -> time.time()
        self.fails = {}        # 번호 -> [실패 횟수, 잠금 해제 시각]
        self.submissions = {}
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE, encoding="utf-8") as f:
                    self.submissions = json.load(f).get("submissions", {})
            except Exception as e:
                stop(f"data/results.json을 읽을 수 없습니다: {e}\n"
                     "data/backup 폴더의 최근 파일을 results.json으로 복사해 복구할 수 있습니다.")

    # -- 상태
    def closed(self):
        return self.deadline is not None and datetime.now() > self.deadline

    def save(self):
        """잠금(lock)을 잡은 상태에서 호출."""
        os.makedirs(BACKUP_DIR, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"submissions": self.submissions}, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)
        try:
            shutil.copyfile(STATE_FILE, os.path.join(
                BACKUP_DIR, "results-" + datetime.now().strftime("%Y%m%d") + ".json"))
        except OSError:
            pass
        try:
            with open(RESULTS_CSV, "w", encoding="utf-8-sig", newline="") as f:
                f.write(self.build_csv())
        except PermissionError:
            print("[주의] data/results.csv가 엑셀에서 열려 있어 갱신하지 못했습니다. "
                  "(결과는 안전하게 저장됨, 관리자 화면에서 내려받기 가능)")

    # -- 학생
    def login(self, name, code):
        # 이름은 띄어쓰기를 무시하고 비교
        name, code = norm(name), str(code).strip().upper()
        with self.lock:
            now = time.time()
            f = self.fails.get(name)
            if f and f[1] > now:
                return None, f"로그인 시도가 너무 많아요. {int((f[1] - now) // 60) + 1}분 뒤에 다시 해 주세요."
            # 동명이인이 있어도 개인 코드로 구분
            number = next((n for n, st in self.students.items()
                           if norm(st["name"]) == name and st["code"]
                           and secrets.compare_digest(st["code"].encode("utf-8"), code.encode("utf-8"))), None)
            if number is None:
                f = self.fails.setdefault(name, [0, 0])
                f[0] += 1
                if f[0] >= MAX_LOGIN_FAILS:
                    self.fails[name] = [0, now + LOCK_SECONDS]
                return None, "이름 또는 개인 코드가 맞지 않아요."
            self.fails.pop(name, None)
            token = secrets.token_urlsafe(24)
            self.tokens[token] = number
            self.last_seen[number] = now
            return token, None

    def who(self, token):
        with self.lock:
            num = self.tokens.get(token or "")
            if num and num in self.students:
                self.last_seen[num] = time.time()
                return num
            return None

    def student_result(self, num):
        sub = self.submissions.get(num)
        if not sub:
            return None
        res = {"submitted_at": sub["submitted_at"]}
        if self.cfg.get("show_result_to_student", True):
            res["score"], res["max"] = sub["score"], sub["max"]
            if self.cfg.get("show_wrong_to_student", True):
                res["wrong_no"] = sub["wrong_no"]
        return res

    def public_quiz(self, num):
        qs = []
        for q in self.quiz["questions"]:
            item = {"id": q["id"], "type": q["type"], "text": q["text"], "points": q["points"],
                    "images": q["images"]}
            if q["type"] == "choice":
                item["choices"] = q["choices"]
                item["compact"] = bool(q.get("compact"))
            qs.append(item)
        return {
            "title": self.quiz["title"],
            "notice": self.quiz["notice"],
            "name": self.students[num]["name"],
            "number": num,
            "deadline": self.deadline.strftime("%Y-%m-%d %H:%M") if self.deadline else None,
            "closed": self.closed(),
            "submitted": num in self.submissions,
            "result": self.student_result(num),
            "questions": qs,
        }

    def submit(self, num, answers):
        if not isinstance(answers, dict):
            return None, "답안 형식이 잘못되었어요."
        with self.lock:
            if num in self.submissions:
                return None, "이미 제출했어요. 한 번만 제출할 수 있어요."
            if self.closed():
                return None, "제출 마감 시간이 지났어요."
            valid = {q["id"] for q in self.quiz["questions"]}
            clean = {str(k): str(v)[:500] for k, v in answers.items() if str(k) in valid}
            score, mx, wrong_ids, wrong_no = grade(self.quiz["questions"], clean)
            self.submissions[num] = {
                "name": self.students[num]["name"],
                "score": score, "max": mx,
                "wrong_ids": wrong_ids, "wrong_no": wrong_no,
                "answers": clean,
                "submitted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            }
            self.save()
            return self.student_result(num), None

    # -- 관리자
    def status(self):
        with self.lock:
            now = time.time()
            qs = self.quiz["questions"]
            students = []
            for num, st in self.students.items():
                seen = self.last_seen.get(num)
                sub = self.submissions.get(num)
                students.append({
                    "number": num, "name": st["name"], "has_code": bool(st["code"]),
                    "online": bool(seen and now - seen <= ONLINE_SECONDS),
                    "last_seen": datetime.fromtimestamp(seen).strftime("%m-%d %H:%M") if seen else None,
                    "submitted": bool(sub),
                    "submitted_at": sub["submitted_at"] if sub else None,
                    "score": sub["score"] if sub else None,
                    "max": sub["max"] if sub else None,
                    "wrong_no": sub["wrong_no"] if sub else [],
                })
            subs = [s for n, s in self.submissions.items() if n in self.students]
            qstats = []
            for i, q in enumerate(qs, 1):
                wrong_names = [f"{n}번 {st['name']}" for n, st in self.students.items()
                               if n in self.submissions and q["id"] in self.submissions[n]["wrong_ids"]]
                qstats.append({
                    "no": i, "id": q["id"], "type": q["type"],
                    "text": q["text"] or ("[이미지] " + ", ".join(q["images"])),
                    "images": q["images"], "points": q["points"], "answered": len(subs),
                    "wrong": len(wrong_names), "wrong_names": wrong_names,
                })
            max_score = sum(q["points"] for q in qs)
            avg = round(sum(s["score"] for s in subs) / len(subs), 1) if subs else None
            return {
                "title": self.quiz["title"],
                "deadline": self.deadline.strftime("%Y-%m-%d %H:%M") if self.deadline else None,
                "closed": self.closed(),
                "total": len(self.students),
                "online": sum(1 for s in students if s["online"]),
                "submitted": len(subs),
                "avg": avg, "max_score": max_score,
                "questions": qstats, "students": students,
                "time": datetime.now().strftime("%H:%M:%S"),
            }

    def build_csv(self):
        qs = self.quiz["questions"]
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["번호", "이름", "제출", "제출시각", "점수", "만점", "틀린 문항"]
                   + [f"문제{i}" for i in range(1, len(qs) + 1)])
        for num, st in self.students.items():
            sub = self.submissions.get(num)
            if sub:
                marks = ["X" if q["id"] in sub["wrong_ids"] else "O" for q in qs]
                w.writerow([num, st["name"], "O", sub["submitted_at"], sub["score"], sub["max"],
                            " ".join(map(str, sub["wrong_no"]))] + marks)
            else:
                w.writerow([num, st["name"], "", "", "", "", ""] + [""] * len(qs))
        return out.getvalue()

    def allow_retake(self, num):
        with self.lock:
            if num in self.submissions:
                del self.submissions[num]
                self.save()
                return True
            return False

    def codes(self):
        return [{"number": n, "name": s["name"], "code": s["code"]} for n, s in self.students.items()]


STORE = None
CFG = None


class QuizHTTPServer(ThreadingHTTPServer):
    request_queue_size = 256   # 기본값 5 → 동시에 몰리는 접속(100명 이상)도 받도록
    daemon_threads = True


# ---------------------------------------------------------------- HTTP 공통
class BaseHandler(BaseHTTPRequestHandler):
    server_version = "QuizServer"
    sys_version = ""

    def log_message(self, *args):
        pass

    def send_bytes(self, body, ctype, status=200, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", (extra or {}).pop("Cache-Control", "no-store"))
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, obj, status=200):
        self.send_bytes(json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                        "application/json; charset=utf-8", status)

    def send_page(self, filename):
        with open(os.path.join(WEB_DIR, filename), "rb") as f:
            self.send_bytes(f.read(), "text/html; charset=utf-8",
                            extra={"X-Frame-Options": "DENY"})

    def read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > 1_000_000:
            return {}
        try:
            data = json.loads(self.rfile.read(n).decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except (ValueError, UnicodeDecodeError):
            return {}

    def client_ip(self):
        return self.headers.get("CF-Connecting-IP") or self.client_address[0]


# ---------------------------------------------------------------- 학생 서버
class StudentHandler(BaseHandler):
    def current(self):
        auth = self.headers.get("Authorization", "")
        return STORE.who(auth[7:] if auth.startswith("Bearer ") else "")

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self.send_page("student.html")
        if path.startswith("/img/"):
            return self.send_image(path[5:])
        if path == "/api/quiz":
            num = self.current()
            if not num:
                return self.send_json({"error": "다시 로그인해 주세요."}, 401)
            return self.send_json(STORE.public_quiz(num))
        self.send_json({"error": "없는 페이지예요."}, 404)

    def send_image(self, name):
        from urllib.parse import parse_qs, unquote
        name = unquote(name)
        token = (parse_qs(urlparse(self.path).query).get("t") or [""])[0]
        if not STORE.who(token):
            return self.send_json({"error": "로그인이 필요해요."}, 401)
        if name not in ALLOWED_IMAGES:
            return self.send_json({"error": "없는 이미지예요."}, 404)
        with open(os.path.join(IMAGES_DIR, name), "rb") as f:
            body = f.read()
        self.send_bytes(body, IMAGE_TYPES[os.path.splitext(name)[1].lower()],
                        extra={"Cache-Control": "private, max-age=86400"})

    def do_POST(self):
        path = urlparse(self.path).path
        body = self.read_json()
        if path == "/api/login":
            token, err = STORE.login(body.get("name", ""), body.get("code", ""))
            if err:
                print(f"[로그인 실패] 이름 {str(body.get('name', ''))[:10]} ({self.client_ip()})")
                return self.send_json({"error": err}, 403)
            print(f"[로그인] 이름 {str(body.get('name')).strip()}")
            return self.send_json({"token": token})
        num = self.current()
        if not num:
            return self.send_json({"error": "다시 로그인해 주세요."}, 401)
        if path == "/api/heartbeat":
            return self.send_json({"ok": True, "closed": STORE.closed()})
        if path == "/api/submit":
            res, err = STORE.submit(num, body.get("answers"))
            if err:
                return self.send_json({"error": err}, 409)
            print(f"[제출] 번호 {num} {STORE.students[num]['name']}")
            return self.send_json({"result": res})
        self.send_json({"error": "없는 주소예요."}, 404)


# ---------------------------------------------------------------- 관리자 서버
class AdminHandler(BaseHandler):
    def local_only(self):
        if self.client_address[0] not in ("127.0.0.1", "::1", "::ffff:127.0.0.1"):
            self.send_json({"error": "관리자 화면은 서버 컴퓨터에서만 열 수 있습니다."}, 403)
            return False
        return True

    def authed(self):
        pw = self.headers.get("X-Admin-Password", "")
        if secrets.compare_digest(pw.encode("utf-8"), str(CFG["admin_password"]).encode("utf-8")):
            return True
        self.send_json({"error": "비밀번호가 맞지 않습니다."}, 401)
        return False

    def do_GET(self):
        if not self.local_only():
            return
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            return self.send_page("admin.html")
        if path.startswith("/img/"):
            from urllib.parse import unquote
            name = unquote(path[5:])
            if name not in ALLOWED_IMAGES:
                return self.send_json({"error": "없는 이미지"}, 404)
            with open(os.path.join(IMAGES_DIR, name), "rb") as f:
                return self.send_bytes(f.read(), IMAGE_TYPES[os.path.splitext(name)[1].lower()])
        if not self.authed():
            return
        if path == "/api/status":
            return self.send_json(STORE.status())
        if path == "/api/codes":
            return self.send_json({"title": STORE.quiz["title"], "codes": STORE.codes()})
        if path == "/api/results.csv":
            with STORE.lock:
                body = ("\ufeff" + STORE.build_csv()).encode("utf-8")
            return self.send_bytes(body, "text/csv; charset=utf-8")
        self.send_json({"error": "없는 주소"}, 404)

    def do_POST(self):
        if not self.local_only() or not self.authed():
            return
        path = urlparse(self.path).path
        body = self.read_json()
        if path == "/api/allow-retake":
            num = str(body.get("number", "")).strip()
            ok = STORE.allow_retake(num)
            if ok:
                print(f"[재응시 허용] 번호 {num}")
            return self.send_json({"ok": ok})
        self.send_json({"error": "없는 주소"}, 404)


# ---------------------------------------------------------------- 실행
def main():
    global STORE, CFG
    if len(sys.argv) > 1 and sys.argv[1] == "make-codes":
        make_codes()
        return

    CFG = load_config()
    quiz = load_questions()
    students = load_students()
    os.makedirs(DATA_DIR, exist_ok=True)
    STORE = Store(CFG, quiz, students)

    try:
        admin = QuizHTTPServer(("127.0.0.1", int(CFG["admin_port"])), AdminHandler)
        student = QuizHTTPServer((CFG["student_host"], int(CFG["student_port"])), StudentHandler)
    except OSError as e:
        stop(f"포트를 열 수 없습니다 ({e}).\n이미 서버 창이 하나 켜져 있는지 확인하거나 config.json에서 포트를 바꿔 주세요.")
    threading.Thread(target=admin.serve_forever, daemon=True).start()

    print("=" * 56)
    print(f"  {quiz['title']}")
    print(f"  문제 {len(quiz['questions'])}개 / 학생 {len(students)}명 / 제출 {len(STORE.submissions)}명")
    if STORE.deadline:
        print(f"  마감: {STORE.deadline:%Y-%m-%d %H:%M}")
    print("-" * 56)
    print(f"  학생용   : http://localhost:{CFG['student_port']}")
    print(f"  관리자용 : http://localhost:{CFG['admin_port']}  (이 컴퓨터에서만)")
    print("-" * 56)
    if str(CFG["admin_password"]) == DEFAULT_CONFIG["admin_password"]:
        print("  [주의] 관리자 비밀번호가 기본값입니다. config.json에서 바꿔 주세요.")
    print("  이 창을 닫으면 서버가 꺼집니다.")
    print("=" * 56)
    try:
        student.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.")


if __name__ == "__main__":
    main()
