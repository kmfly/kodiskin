# -*- coding: utf-8 -*-
"""PlexKM 자막 도우미: TV 가 보고 있는 자리부터 소리를 받아 한국어 자막을 만들어 돌려준다. (PC · NAS 공통)

  python plexkm_subtitle.py [--port 8951] [--threads 0] [--device auto] [--data 폴더]

TV 와 주고받는 것
  UDP 8952  "PLEXKM_SUBTITLE?"  ->  {"name","port","v"}           같은 집 안에서 찾기
  POST /do     잠근 글           ->  잠근 글                         아이디와 비밀번호가 맞는 TV 만 읽고 쓸 수 있다 (비밀번호는 오가지 않는다)
     {"do":"start","id","url","headers","size","duration","pos"}   만들기 시작 (이미 하던 영상이면 자리만 옮긴다)
     {"do":"get","id","pos","since","still"}  -> {"ver","cues","done","state","speed"}   새 자막과 만들어 둔 구간
     {"do":"stop","id"}
아이디와 비밀번호는 데이터 폴더의 account.txt 에 있다. 처음 켤 때 만들어지고, 고쳐 적으면 바로 바뀐다. 만든 자막도 데이터 폴더에 둔다. 영상 주소는 메모리에만 둔다. 만든 자막 말고는 아무것도 밖으로 보내지 않는다.
"""
import argparse, base64, hashlib, hmac, http.client, io, json, os, queue, re, secrets, socket, sys, threading, time, zlib
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

V = 1
ENGINE = "R0146"                     # 엔진을 고칠 때마다 올린다. 켤 때와 실패했을 때 로그에 찍힌다
PORT, FIND = 8951, 8952
MODEL = "Zoont/faster-whisper-large-v3-turbo-int8-ct2"
RATE = 16000


# ---------------------------------------------------------------- 잠그기 (TV 의 pkm_live_sub_r930 과 같은 방법)
def _stream(key, nonce, n):
    out = b""
    i = 0
    while len(out) < n:
        out += hmac.new(key, b"s" + nonce + i.to_bytes(4, "big"), hashlib.sha256).digest()
        i += 1
    return out[:n]


def seal(key, obj):
    data = json.dumps(dict(obj, t=int(time.time())), ensure_ascii=False).encode("utf-8")
    nonce = secrets.token_bytes(16)
    body = bytes(a ^ b for a, b in zip(data, _stream(key, nonce, len(data))))
    return nonce + hmac.new(key, b"m" + nonce + body, hashlib.sha256).digest() + body


def key_of(name, password):
    """아이디와 비밀번호로 만든 열쇠. TV 도 같은 방법으로 만든다."""
    return hashlib.pbkdf2_hmac("sha256", password.strip().encode("utf-8"), b"PlexKM-subtitle:" + name.strip().lower().encode("utf-8"), 60000)


def unseal(key, blob):
    nonce, mac, body = blob[:16], blob[16:48], blob[48:]
    if not hmac.compare_digest(mac, hmac.new(key, b"m" + nonce + body, hashlib.sha256).digest()):
        raise ValueError("열쇠가 다릅니다")
    return json.loads(bytes(a ^ b for a, b in zip(body, _stream(key, nonce, len(body)))).decode("utf-8"))


# ------------------------------------------------------------ TV 를 비밀번호 하나로 연결하기 (TV 의 pkm_pair_r930.py 와 짝이다)
# 비밀번호는 처음 연결할 때만 쓴다: SRP-6a, RFC 5054 의 2048비트. 엿들어도 혼자 맞혀 볼 수 없어 숫자 4자리도 된다.
# 맞으면 그 TV 에만 무작위 열쇠를 주고, 그 뒤 /do 는 그 열쇠로 잠근다.
N = int("AC6BDB41324A9A9BF166DE5E1389582FAF72B6651987EE07FC3192943DB56050A37329CBB4A099ED8193E0757767A13DD52312AB4B03310DCD7F48A9DA04FD50"
        "E8083969EDB767B0CF6095179A163AB3661A05FBD5FAAAE82918A9962F0B93B855F97993EC975EEAA80D740ADBF4FF747359D041D5C33EA71D281E446B14773B"
        "CA97B43A23FB801676BD207A436C6481F1D2B9078717461A5B9D32E688F87748544523B524B0D57D5EA77A2775D2ECFA032CFBDBF52FB3786160279004E57AE6"
        "AF874E7303CE53299CCC041C7BC308D82A5698F3A8D0C38271AE35F8E9DBFBB694B5C803D89F7AE435DE236D525F54759B65E372FCD68EF20FA7111F9E4AFF73", 16)
G = 2
WHO = b"plexkm"                     # 아이디는 묻지 않는다. 늘 이것이다


def _h(*parts):
    return hashlib.sha256(b"".join(parts)).digest()


def _pad(n):
    return n.to_bytes((N.bit_length() + 7) // 8, "big")


def _num(*parts):
    return int.from_bytes(_h(*parts), "big")


def _x(salt, word):
    return _num(salt, _h(WHO, b":", unicodedata.normalize("NFKC", word).strip().encode("utf-8")))


def _k():
    return _num(_pad(N), _pad(G))


def _door_secret(b, A, B, v):
    return pow(A * pow(v, _num(_pad(A), _pad(B)), N) % N, b, N)


def _proofs(S, salt, A, B):
    """(함께 갖게 된 열쇠, TV 가 낼 증거, 도우미가 낼 증거)"""
    K = _h(b"PlexKM pair 1", _pad(S))
    M = hmac.new(K, b"tv" + salt + _pad(A) + _pad(B), hashlib.sha256).digest()
    return K, M, hmac.new(K, b"door" + _pad(A) + M, hashlib.sha256).digest()


class Door:
    """비밀번호를 확인하고 TV 마다 열쇠를 준다. 여러 스레드에서 불러도 된다."""
    TRIES, REST_S = 5, 60.0             # 1분에 틀려도 되는 횟수
    MANY, LONG_S = 30, 600.0            # 한 번도 맞지 않고 이만큼 틀리면 10분에 한 번만 (4자리 만 개를 다 해 보는 데 두 달)
    KEEP = 30                           # 열쇠를 줄 수 있는 TV 수. 넘으면 가장 오래 쓰지 않은 것부터 지운다

    def __init__(self, path, name):
        self.path, self.name, self.lock = path, name, threading.Lock()
        self.word, self.salt, self.v, self.open, self.fails = "", b"", 0, {}, []
        try:
            with open(path, encoding="utf-8") as fh:
                got = json.load(fh)
            self.mark, self.tvs = got["mark"], {str(k): [bytes.fromhex(v[0]).hex(), float(v[1])] for k, v in got["tvs"].items()}
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            self.mark, self.tvs = "", {}

    def _save(self):
        fd = os.open(self.path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"mark": self.mark, "tvs": self.tvs}, fh)
        os.replace(self.path + ".new", self.path)

    def password(self, word):
        """지금 비밀번호를 알린다 (부탁이 올 때마다 불러도 된다). 전과 다르면 준 열쇠를 모두 없앤다. 빈 글이면 아무도 받지 않는다."""
        word = word.strip()
        with self.lock:
            if word == self.word:
                return
            self.word, self.open = word, {}
            if not word:
                return
            self.salt = secrets.token_bytes(16)
            self.v = pow(G, _x(self.salt, word), N)
            salt = self.mark[:32]
            if not salt or not hmac.compare_digest(self.mark, self._mark(salt)):
                self.mark, self.tvs, self.fails = self._mark(secrets.token_hex(16)), {}, []
                self._save()

    def _mark(self, salt):
        """비밀번호가 그대로인지 다시 켠 뒤에도 알아보는 표시."""
        return salt + hashlib.pbkdf2_hmac("sha256", self.word.encode("utf-8"), bytes.fromhex(salt), 60000).hex()

    def key(self, tv):
        """이 TV 에 준 열쇠. 모르는 TV 면 b""."""
        with self.lock:
            got = self.tvs.get(str(tv or "")) if self.word else None
            if got and time.time() - got[1] > 86400:        # 하루에 한 번만 적는다
                got[1] = time.time()
                self._save()
            return bytes.fromhex(got[0]) if got else b""

    def _wait(self):
        """지금 받지 않는다면 몇 초 뒤에 받나."""
        now, n = time.time(), len(self.fails)
        until = self.fails[-1] + self.LONG_S if n >= self.MANY else self.fails[-self.TRIES] + self.REST_S if n >= self.TRIES else 0
        return min(int(self.LONG_S), int(until - now) + 1) if until > now else 0

    def pair(self, data):
        """/pair 로 온 글 -> (HTTP 번호, 보낼 글)."""
        try:
            got = json.loads(data.decode("ascii"))
            A, turn, proof = int(got.get("A") or "0", 16), str(got.get("n") or ""), bytes.fromhex(got.get("M") or "")
        except (ValueError, TypeError, AttributeError):
            return 400, b""
        with self.lock:
            now = time.time()
            self.open = {k: o for k, o in self.open.items() if now - o[0] < 60}
            if not self.word:
                return 403, b""
            wait = self._wait()
            if wait:
                return 429, json.dumps({"wait": wait}).encode("ascii")
            if turn:
                was = self.open.pop(turn, None)         # 한 번 연 것은 한 번만 쓴다
                if was is None:
                    return 403, b""
                self.fails.append(now)                  # 먼저 틀린 것으로 세어 둔다. 한꺼번에 여럿을 보내도 다섯 번이다
            elif not 0 < A < N:
                return 400, b""
            salt, v = self.salt, self.v
        if not turn:
            b = secrets.randbits(256) | 1 << 255
            B, turn = (_k() * v + pow(G, b, N)) % N, secrets.token_hex(8)
            with self.lock:
                while len(self.open) >= 32:
                    self.open.pop(next(iter(self.open)))
                self.open[turn] = (now, A, b, B, salt, v)
            return 200, json.dumps({"n": turn, "s": salt.hex(), "B": "%x" % B}).encode("ascii")
        _at, A, b, B, salt, v = was
        K, theirs, mine = _proofs(_door_secret(b, A, B, v), salt, A, B)
        if not hmac.compare_digest(proof, theirs):
            return 403, b""
        with self.lock:
            if v != self.v or not self.word:            # 그 사이 비밀번호가 바뀌었다
                return 403, b""
            self.fails, tv, key = [], secrets.token_hex(8), secrets.token_hex(32)
            while len(self.tvs) >= self.KEEP:
                self.tvs.pop(min(self.tvs, key=lambda k: self.tvs[k][1]))
            self.tvs[tv] = [key, time.time()]
            self._save()
        return 200, json.dumps({"M": mine.hex(), "box": seal(K, {"id": tv, "key": key, "name": self.name}).hex()}).encode("ascii")


# ---------------------------------------------------------------- 영상을 필요한 자리만 읽기
class Remote(io.RawIOBase):
    """인터넷의 영상을 파일처럼 읽는다.

    TV 도 같은 영상을 받고 있다. 클라우드에 있는 4K 영상은 둘이 나눠 받으면 재생 속도밖에 안 나오지만, TV 가 이미 받아 간 자리는
    서버가 바로 답한다. 그래서 TV 의 뒤를 따라가며 필요한 조각만 부탁하고(4K mp4 에서 소리는 화면의 1/20), 답이 느려지면
    TV 를 앞지른 것이므로 자막이 넉넉히 앞서 있는 동안(ahead) 기다린다. 넉넉하지 않으면 이어서 받는다."""
    SMALL, SKIP, SLOW_S, ENOUGH_S = 96 << 10, 3 << 20, 0.35, 12.0

    def __init__(self, url, headers, size, alive, ahead=lambda: 0.0):
        self.u, self.h, self.size, self.alive, self.ahead = urlsplit(url), dict(headers or {}), int(size), alive, ahead
        self.at, self.got = 0, 0
        self.conn = self.flow = self.resp = None        # 조금씩 부탁하는 연결 / 이어서 받는 연결과 그 답
        self.flow_at, self.buf, self.base = 0, b"", 0
        self.slow, self.pour = 0, 0.0                   # 느린 답이 이어진 횟수 / 이때까지는 조각내지 않고 이어서 받는다

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, off, whence=0):
        self.at = off if whence == 0 else self.at + off if whence == 1 else self.size + off
        return self.at

    def _drop(self):
        for name in ("conn", "flow"):
            if getattr(self, name) is not None:
                getattr(self, name).close()
                setattr(self, name, None)
        self.resp = None

    def _request(self, conn, span):
        if conn is None:
            conn = (http.client.HTTPSConnection if self.u.scheme == "https" else http.client.HTTPConnection)(self.u.hostname, self.u.port, timeout=20)
        conn.request("GET", self.u.path + ("?" + self.u.query if self.u.query else ""), headers=dict(self.h, Range="bytes=" + span))
        resp = conn.getresponse()
        if resp.status != 206:
            conn.close()
            raise OSError("영상 서버가 %d 로 답함" % resp.status)
        return conn, resp

    def _piece(self, at, n):
        """at 자리의 조각 하나."""
        gap, t0 = at - self.flow_at, time.time()
        if self.SMALL < at - self.base <= self.SKIP and at != self.base + len(self.buf) and t0 > self.pour:
            end = min(self.size, at + max(n, self.SMALL))
            self.conn, resp = self._request(self.conn, "%d-%d" % (at, end - 1))
            data = resp.read()
            if len(data) != end - at:
                raise OSError("덜 받음")
            if resp.will_close:
                self.conn.close()
                self.conn = None
            self._pace(time.time() - t0 > self.SLOW_S)
            return data
        if self.resp is None or not 0 <= gap <= self.SKIP:
            if self.flow is not None:
                self.flow.close()
            self.flow, self.resp = self._request(None, "%d-" % at)
            self.flow_at, gap = at, 0
        while gap > 0:
            part = self.resp.read(min(gap, 262144))
            if not part:
                raise OSError("끊김")
            self.got += len(part)
            gap -= len(part)
        data = self.resp.read(max(n, 65536))
        if not data:
            raise OSError("끊김")
        self.flow_at = at + len(data)
        self._pace(time.time() - t0 > self.SLOW_S)
        return data

    def _pace(self, slow):
        """답이 거듭 느리면: 자막이 넉넉하면 TV 가 앞서가게 3초 쉬고, 아니면 6초 동안 이어서 받는다."""
        self.slow = self.slow + 1 if slow else 0
        if self.slow < 2:
            return
        self.slow = 0
        if self.ahead() <= self.ENOUGH_S:
            self.pour = time.time() + 6.0
            return
        end = time.time() + 3.0
        while time.time() < end and self.alive():
            time.sleep(0.2)

    def read(self, n=-1):
        if self.at >= self.size:
            return b""
        n = min(n if n and n > 0 else 1 << 20, self.size - self.at)
        k = self.at - self.base
        if not 0 <= k < len(self.buf):
            for turn in range(4):
                if not self.alive():
                    return b""
                try:
                    data = self._piece(self.at, n)
                    break
                except (OSError, http.client.HTTPException):
                    self._drop()
                    if turn == 3:
                        raise
                    time.sleep(0.5 * (turn + 1))
            self.buf, self.base, k = data, self.at, 0
            self.got += len(data)
        data = self.buf[k:k + n]
        self.at += len(data)
        return data

    def readinto(self, buf):
        data = self.read(len(buf))
        buf[:len(data)] = data
        return len(data)

    def close(self):
        self._drop()
        super().close()


def lyric(words):
    """한글이 섞인 도막에서 영어 낱말만 넷 넘게 잇달아 나오는 곳을 뺀다 (대사 뒤로 깔린 노래). 한두 낱말짜리 영어는 그대로 둔다."""
    out, run = [], []
    for w in list(words) + [None]:
        if w is not None and re.search("[A-Za-z]", w.word) and not re.search("[가-힣]", w.word):
            run.append(w)
            continue
        if len(run) < 4:
            out += run
        run = []
        if w is not None:
            out.append(w)
    return out


def song(text):
    """한국어 영상에서 영어 낱말만 셋 넘게 이어지는 도막: 거의 배경 노래의 가사다. 한국어 문장 속 영어는 그대로 둔다."""
    return not re.search("[가-힣]", text) and len(re.findall("[A-Za-z]{2,}", text)) >= 3


def picture_hole(src, at, size):
    """소리가 at 초부터 size 초 빈 자리에서 화면도 비었나: 화면이 비어 있는 초. 아니면 0."""
    import av
    box = av.open(src, mode="r", buffer_size=32768)
    try:
        zero = max(0.0, (box.start_time or 0) / 1e6)
        track, last = box.streams.video[0], None
        box.seek(int(max(0.0, at + zero - 1.0) * 1e6), backward=True, any_frame=False)
        for packet in box.demux(track):
            if packet.dts is None:
                continue
            t = float(packet.dts * packet.time_base) - zero
            if last is not None and t - last >= 1.0:
                return min(size, t - last)
            if t > at + size + 1.0:
                break
            last = t
    finally:
        box.close()
    return 0.0


def sounds(src, start, skipped=lambda what: None):
    """start 초부터 (시각, 16kHz 소리) 를 차례로. 바꾸지 못하는 토막은 건너뛰고 skipped 로 알린다 (빠진 자리는 받는 쪽이 빈 소리로 채운다)."""
    import av
    import numpy as np
    box = av.open(src, mode="r", buffer_size=32768)
    try:
        tracks = box.streams.audio
        if not tracks:
            raise ValueError("소리가 없는 영상입니다")
        track = next((t for t in tracks if (t.metadata.get("language") or "").lower() in ("kor", "ko")), tracks[0])
        track.thread_type = "AUTO"
        zero = max(0.0, (box.start_time or 0) / 1e6)                # TS 녹화 파일은 시각이 0 부터가 아니다. 재생기는 0 부터 센다
        if start > 0:
            box.seek(int((start + zero) * 1e6), backward=True, any_frame=False)     # 소리에는 색인이 없는 mkv 가 많다. 화면의 색인으로 옮긴다
        for other in box.streams:
            if other is not track:
                other.discard = av.stream.Discard["all"]           # 화면 데이터는 건너뛴다 (mp4 는 아예 받지 않는다)
        flat, middle, shape = None, None, None

        def fit(frame):
            """이 소리 설정에 맞는 변환기. 방송 녹화나 광고를 이어 붙인 파일은 도중에 채널 수나 샘플레이트가 바뀐다."""
            names = [c.name for c in frame.layout.channels]
            middle = names.index("FC") if "FC" in names and len(names) > 2 else None
            return av.AudioResampler(format="fltp" if middle is not None else "s16", layout=frame.layout.name if middle is not None else "mono", rate=RATE), middle

        def mono(out, middle):
            pcm = out.to_ndarray()
            if middle is None:
                return pcm.reshape(-1).astype(np.float32) / 32768.0
            # 5.1: 말은 가운데에 있다. 양옆은 조금만 섞는다 (말이 옆에만 있는 파일도 있다)
            return np.clip(pcm[middle] + 0.35 * (pcm[0] + pcm[1]), -1.0, 1.0).astype(np.float32)

        def turn(frame):
            """토막 하나를 바꾼 것들. frame 이 None 이면 변환기에 남은 몇 천분의 1초."""
            return [mono(out, middle) for out in flat.resample(frame) if out is not None]
        first, good = None, False
        for packet in box.demux(track):
            try:
                frames = packet.decode()
            except av.error.InvalidDataError:
                continue
            for frame in frames:
                t, now = frame.time, None
                try:
                    if t is None or t - zero + frame.samples / frame.sample_rate <= start:
                        continue
                    now = frame.format.name, frame.layout.name, frame.sample_rate
                    parts = []
                    if now != shape:
                        if flat is not None:
                            try:
                                parts = turn(None)
                            except Exception:                   # 남은 것은 버려도 된다
                                pass
                        (flat, middle), shape = fit(frame), now
                    try:
                        parts += turn(frame)
                    except Exception:                           # 새로 만들어 한 번 더
                        flat, middle = fit(frame)
                        parts += turn(frame)
                except Exception as exc:                        # 이 토막만 버린다. 다음 토막은 변환기를 새로 만들어 본다
                    flat = shape = None
                    skipped("%s %s: %s" % (now, type(exc).__name__, str(exc)[:80]))
                    first = t if first is None else first
                    if not good and t is not None and t - first > 300:
                        raise                                   # 5분 내내 하나도 못 바꿨다. 까닭을 알린다
                    continue
                good = good or bool(parts)
                for part in parts:
                    yield t - zero, part
        if first is not None and not good:
            raise ValueError("소리를 하나도 바꾸지 못했습니다")
    finally:
        box.close()


# ---------------------------------------------------------------- CPU 에서 빠르게 듣기
# 듣는 시간은 거의 다 "창"(한 번에 계산하는 소리 길이)에 든다. 원래는 늘 30초 창이라 짧은 말도 30초만큼 걸린다.
# 그래서 말소리만 이어 붙여 창을 꽉 채운다. 말이 짧으면 앞뒤를 몰라 엉뚱하게 듣는다: 한 드라마에서 사람이 바로잡은 일곱 군데를
# 말 26초 창은 여섯, 14초 창은 둘, 1.4배로 누른 12초 창은 둘 맞혔다. 그래서 누르지 않고, 짧은 창도 쓰지 않는다.
# 창 끝에 빈 자리(TAIL)가 모자라면 같은 말을 되풀이하므로 줄이지 않는다.
WIN, TAIL, JOIN, BEAM = 26.0, 3.0, 0.3, 1        # 답을 여러 갈래로 찾아도(beam 5) 더 맞지 않고 느리기만 했다
TRIES = ((1.0, TAIL), (1.2, TAIL + 3.0))      # (누르는 배수, 빈 자리). 되풀이하거나 놓치면 조금 눌러 한 번 더
QUIET = 250                         # CPU: 말 앞뒤로 남겨 둘 쉼(1000분의 1초). 다 지우면 두 사람 말이 붙어 들리고, 많이 남기면 창에 말이 덜 든다
ROOM = 29.0                             # CPU: 창 하나에 넣을 말(말 앞뒤 0.4초까지, 30초를 넘으면 두 번 계산한다)
HEAR = 0.35                         # 말소리로 볼 문턱. 보통의 0.5 는 작은 말을 놓치고, 0.25 는 없는 말("안녕하세요", "음..")을 지어냈다
POOR = 1.5                          # 말 1초에 글이 이보다 적으면 놓친 것으로 보고 한 번 더 듣는다
FIRST_S, PAST_S = 12.0, 10.0        # 그래픽카드: 첫 자막에 쓸 소리, 그다음부터 앞에 겹쳐 들려줄 소리 (새 자막은 겹친 뒤의 것만)


def speech(audio, longest, pad=200):
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    got = get_speech_timestamps(audio, VadOptions(threshold=HEAR, min_silence_duration_ms=400, max_speech_duration_s=longest, speech_pad_ms=pad))
    return [(s["start"], s["end"]) for s in got]


def thin(segs, audio):
    """노래나 웅성거림에서 지어낸 줄을 뺀다. 그런 곳은 말소리로는 오래 잡히는데 적힌 글자가 드물다 (말은 1초에 대여섯 자, 지어낸 것은 한두 자).
    그 둘레가 드물고, 모델도 자신이 없었던 줄만 버린다."""
    unsure = [s for s in segs if s.words and s.avg_logprob < -0.3 and sum(w.probability for w in s.words) < 0.7 * len(s.words)]
    if not unsure:
        return segs
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    voice = [(v["start"] / RATE, v["end"] / RATE) for v in
             get_speech_timestamps(audio, VadOptions(threshold=HEAR, min_silence_duration_ms=400, speech_pad_ms=0))]
    lines, drop = [(s.words[0].start, s.words[-1].end, len(re.findall(r"\w", s.text))) for s in segs if s.words], set()
    for s in unsure:
        a, b = s.words[0].start - 8.0, s.words[-1].end + 8.0
        secs = sum(max(0.0, min(b, y) - max(a, x)) for x, y in voice)
        size = sum(n * max(0.0, min(b, y) - max(a, x)) / max(0.1, y - x) for x, y, n in lines)
        if size < 2.5 * max(1.0, secs):
            drop.add(id(s))
    return [s for s in segs if id(s) not in drop]


def pick(parts, size, last, win):
    """창 하나에 넣을 말소리들과, 여기까지 들었다고 할 자리(표본). 창이 찼는지도 알려 준다. last: 끝에 걸린 말도 넣는다."""
    room, used, n = int(win * RATE), [], 0
    for a, b in parts:
        more = b - a + (int(JOIN * RATE) if used else 0)
        if used and n + more > room:
            return used, a, True
        if not last and b >= size - RATE * 0.3 and b - a < room * 0.9:      # 아직 말하는 중이면 다음에 처음부터 듣는다
            return used, a, False
        used.append((a, b))
        n += more
    end = size if last else max(used[-1][1] if used else 0, size - int(RATE * 0.3))
    return used, end, n >= room * 0.8


def pack(parts, size, last):
    """CPU 창 하나를 꽉 채운다. (넣을 말소리들, 여기까지 들었다고 할 자리, 창이 찼나, 토막 가운데서 자른 자리: 없으면 None)"""
    room, used, n = int(ROOM * RATE), [], 0
    for a, b in parts:
        if n + b - a > room:
            if used and room - n < 4 * RATE:                # 남은 자리가 좁으면 다음 창에서 처음부터 듣는다
                return used, a, True, None
            used.append((a, a + room - n))
            return used, a + room - n, True, a
        if not last and b >= size - RATE * 0.3 and b - a < room * 0.9:      # 아직 말하는 중이면 다음에 처음부터 듣는다
            return used, a, False, None
        used.append((a, b))
        n += b - a
    return used, size if last else max(used[-1][1] if used else 0, size - int(RATE * 0.3)), n >= room * 0.9, None


def whole(words, a, cut, first):
    """토막 가운데(cut)서 잘랐을 때 (쓸 낱말들, 여기부터 다시 들을 자리). 토막의 시작(a) 뒤에서 말이 끊긴 마지막 자리까지만 쓴다.
    first: 이 창에 그 토막뿐이다. 아무것도 못 쓰면 같은 자리를 끝없이 다시 듣게 되므로 자른 데까지 쓴다."""
    at = max([y for i, (x, y, w) in enumerate(words[:-1]) if a + 1.0 < y < cut - 0.8 and
              (w.rstrip().endswith((".", "?", "!")) or words[i + 1][0] - y > 0.5)], default=None)
    if at is None:                              # 끊긴 데가 없다. 끝의 두 낱말만 다시 듣는다
        late = [x for x, y, w in words if x > a + 4.0]
        at = late[-2] - 0.01 if len(late) > 5 else cut if first else a
    return [w for w in words if w[1] <= at + 0.01], at


LOOP = re.compile(r"(.{1,12}?)\1{4,}")


def repeats(text):
    """같은 말을 되풀이한 글인가 (없는 말을 지어낼 때 이렇게 된다)."""
    raw = text.encode("utf-8")
    return len(raw) > 60 and len(raw) / len(zlib.compress(raw)) > 2.2 or bool(LOOP.search(text))


def tidy_text(text):
    """되풀이가 시작된 자리부터 버린 글. 끝에서 앞 문장을 한 번 더 말한 것도 버린다."""
    m = LOOP.search(text)
    if m:
        text = text[:m.start() + len(m.group(1))]
    size = len(text)
    for gap in range(11, min(size - 9, 90)):            # 끝의 글이 gap 글자 앞의 글과 똑같나: "…한 문장. 한 문" 의 꼴
        n = 0
        while n < gap and n + gap < size and text[size - 1 - n] == text[size - 1 - n - gap]:
            n += 1
        while n >= 10 and text[size - n - 1] != " ":    # 낱말 가운데가 아니라 낱말 앞에서 자른다
            n -= 1
        if n >= 10 and len(re.findall("[.?!]", text[size - n - gap:size - n])) <= 1:
            return text[:size - n].rstrip()
    return text


def home(places, y):
    """이어 붙인 소리에서 y 초에 끝나는 낱말이 어느 말소리의 것인가. 쉰 뒤의 첫 낱말은 앞의 빈 소리까지 제 길이로 잡혀서
    시작이나 가운데로 보면 앞 말에 붙는다 ("뭘 | 봐" 로 갈라진다). 끝은 제자리에 있다."""
    return [p for p in places if p[0] <= y - 0.05 or p is places[0]][-1]


def holes(used, words, shortest):
    """말소리는 있는데 글이 거의 없는 자리들 (모델이 문장 하나를 통째로 건너뛰는 일이 있다)."""
    out, run = [], []
    for a, b in list(used) + [(0, 0)]:
        x, y = a / RATE, b / RATE
        if y - x >= 0.7 and sum(max(0.0, min(w[1], y, w[0] + 1.5) - max(w[0], x)) for w in words) < 0.2 * (y - x):
            run.append((a, b))                  # 짧은 말이 여럿 이어서 빠지기도 한다
            continue
        if sum(q - p for p, q in run) >= shortest * RATE:
            out += run
        run = []
    return out


# ---------------------------------------------------------------- 낱말을 자막 한 장씩으로
MAX_CHARS, LINE, MAX_S, MIN_S = 34, 18, 6.0, 1.3
STOP_S = 0.5                        # 한 문장이라도 이만큼 쉬면 새 장 ("사실은 … 그게": 뒷말이 먼저 보이지 않게)
LONG_S, REST_IN = 3.5, 0.25         # 한 장에는 한 문장만. 한 문장도 이보다 길고 가운데 이만큼 쉬면 나눈다
GAP_S = 6.0                         # CPU: 말소리 찾기가 이보다 길게 버린 자리는 다시 듣는다
NEAR_S, BITE_S, BITE_CPU = 20.0, 6.0, 20.0          # 자막이 보는 자리보다 이만큼 앞서기 전에는, 소리가 천천히 오면 이만큼씩만 모아 바로 내보낸다
LATE_S, LEAD_S = 40.0, 20.0         # 보는 자리보다 이만큼 늦으면 이만큼 앞으로 건너간다 (느린 컴퓨터)


# 없는 말을 지어낸 문구 거르기: SubWyrhta (착한유령 good-ghost, MIT, https://github.com/good-ghost/SubWyrhta) src/postprocess/noise_filter.py 의 생각과 한국어 문구
MADE_UP = {"시청해주셔서감사합니다", "구독과좋아요부탁드립니다"}


# 줄이나 장을 나눌 자리 고르기. 뒷말을 꾸미는 말 뒤에서는 끊지 않고, 조사나 이어 주는 말 뒤에서 끊는다.
STICK = set("그 이 저 내 네 제 니 한 두 세 네 다섯 몇 첫 더 덜 좀 안 못 잘 다 참 꼭 막 왜 뭘 뭐 날 널 난 넌 걸 수 것 거 줄 때 또 그런 이런 저런 어떤 무슨 어느 아무 모든 다른 새 별 맨 약 정말 진짜 아주 너무 제일 가장 바로 자꾸 계속 이번 다음 지난 주 박 김 최 윤 강 정 장 조 서".split())
TITLE = re.compile(r"^(씨|님|대표|팀장|실장|비서|기사|기자|과장|부장|차장|대리|사장|이사|회장|선생|교수|박사|의원|검사|형사|감독|작가|때문|수 |거|것|줄|적|뿐|만큼|대로|동안|정도|있|없|싶)")
EASY = re.compile(r"(고|며|면|서|데|지만|니까|는데|은데|려고|도록|라도|에게|한테|에서|부터|까지|으로|하고|랑|에|을|를|은|는|이|가|와|과|도|로)$")
MODIFY = re.compile(r"(하는|되는|있는|없는|같은|않는|했던|하던|았던|었던|[할될갈올볼줄]|려는|라는|다는|자는|[가-힣]의)$")


def bond(a, b):
    """낱말 a 와 b 사이를 끊으면 얼마나 어색한가 (0 = 끊기 좋다)."""
    a, b = a.strip(), b.strip()
    if a[-1:] in ".?!,":
        return 0
    if a in STICK or MODIFY.search(a) or TITLE.match(b) or a[-1:].isdigit():
        return 9
    return 2 if EASY.search(a) else 5


def split_at(texts, limit):
    """둘로 나눌 자리 (앞쪽 낱말 수). 둘의 길이가 비슷하고 끊기 좋은 곳. limit: 한쪽의 가장 긴 글자 수."""
    best, whole = None, len("".join(texts).strip())
    for k in range(1, len(texts)):
        if not texts[k].startswith(" "):        # 띄어 쓰지 않은 자리에서는 끊지 않는다
            continue
        left = len("".join(texts[:k]).strip())
        right = whole - left - 1
        cost = bond(texts[k - 1], texts[k]) + abs(left - right) * 0.5 + 4 * max(0, left - limit) + 4 * max(0, right - limit)
        if best is None or cost < best[0]:
            best = cost, k
    return best[1] if best else 0


# 말하다 잠깐 쉰 자리에 찍힌 마침표. 이렇게 끝나는 문장은 거의 없다.
PAUSE = re.compile(r"(근데|그런데|그래서|그러니까|그리고|그럼|하지만|한번|[가-힣](은|는|을|를|에서|한테|려면|으면|이랑|하고|부터|까지는))\.$")


def on_voice(cards, voice, lag=0.1, far=1.5, until=1e9):
    """장을 말이 시작되고 lag 초 뒤에 띄운다. voice: [(시작, 끝)] 말소리. 말하는 중간에 시작하는 장(앞말과 이어진 것)은 그대로 둔다.
    until: 이 조각의 끝. 넘겨 밀면 다음 조각을 넣을 때 그 장이 지워진다."""
    for i, c in enumerate(cards):
        at = next((a for a, b in voice if a - 0.05 <= c[0] < b), None)
        if at is None:
            at = min((a for a, b in voice if a > c[0]), default=None)
        if at is None or at - c[0] > far or c[0] >= at + lag or at + lag > until - 0.25:
            continue                            # 너무 떨어진 말소리는 이 장의 것이 아닐 수 있다
        at += lag
        end = max(c[1], at + 0.4)
        if i + 1 < len(cards):
            end = min(end, cards[i + 1][0] - 0.05)
        if end - at >= 0.3:
            c[0], c[1] = at, end
    return cards


def voices(audio, base):
    """말소리만 빠듯하게 (앞뒤로 늘리지 않고). 영상의 시각으로."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    got = get_speech_timestamps(audio, VadOptions(threshold=0.5, min_speech_duration_ms=100, min_silence_duration_ms=300, speech_pad_ms=0))
    return [(base + s["start"] / RATE, base + s["end"] / RATE) for s in got]


# 마침표를 적지 않고 넘어간 말의 끝. 여기서 다른 사람이 받아치는 일이 많다 ("…꿰고 계시겠구만 | 숟가락뿐이요?"). 뒤로 이어지는 말끝(니까, 고, 는데, 지만)은 넣지 않는다
OVER = re.compile(r"(?<![필중주동수개])요$|[습입합됩갑깁봅랍답]니[다까]$|죠$|구만$|구먼$|거든$|잖아$|구나$|겠[네지]$|[갔겠겼꼈꿨났녔됐뒀떴랐렸몄봤뺐샀섰셨썼았었였왔웠있잤졌줬쳤췄컸켰탔텼폈했혔][다어]$|없[다어]$|거[야지]$")
CALLED = re.compile(r"(씨|님)[.?!]*$")          # "들어요 강영훈씨." 는 한 말이다


def over(word, after):
    """word 에서 말이 끝났다고 볼까. after: 바로 뒤 낱말."""
    word = word.strip()
    return len(word) > 1 and after[:1] == " " and bool(OVER.search(word)) and not CALLED.search(after.strip())


def group(words):
    out, cur = [], []

    def emit(part):
        """한 장. 길고 가운데 쉬는 곳이 있으면 거기서 둘로 (뒷말이 말하기 전에 보이지 않게)."""
        text = "".join(w[2] for w in part).strip()
        if not text:
            return
        if part[-1][1] - part[0][0] > LONG_S:
            rests = [(part[k][0] - part[k - 1][1] - 0.03 * bond(part[k - 1][2], part[k][2]), k) for k in range(1, len(part)) if part[k][0] - part[k - 1][1] >= REST_IN]
            if rests and max(rests)[0] > 0:
                k = max(rests)[1]
                emit(part[:k])
                return emit(part[k:])
        out.append([part[0][0], part[-1][1], text])

    def flush():
        emit(cur)
        cur.clear()
    words = list(words)
    for i in range(len(words) - 2, -1, -1):     # 쉬기 전에 홀로 떨어진 첫 낱말("대상 | 받은 거")은 뒷말의 것이다
        a, b, w = words[i]
        if words[i + 1][0] - b > 0.8 and w.rstrip()[-1:] not in ".?!," and (i == 0 or words[i - 1][2].rstrip()[-1:] in ".?!"):
            b = words[i + 1][0]
            words[i] = (b - min(0.4, words[i][1] - a), b, w)
    for i, w in enumerate(words):
        if cur and (w[0] - cur[-1][1] >= STOP_S or over(cur[-1][2], w[2])):
            flush()
        while cur and (w[1] - cur[0][0] > MAX_S or len("".join(x[2] for x in cur) + w[2]) > MAX_CHARS):
            rest = cur + [w]                    # 넘치면 넘친 자리가 아니라 말이 끊기는 자리에서 나눈다
            k = split_at([x[2] for x in rest], MAX_CHARS)
            if not 0 < k <= len(cur):
                k = len(cur)
            cur, keep = cur[:k], cur[k:]
            emit(cur)
            cur = keep
        cur.append(w)
        if w[2].rstrip().endswith((".", "?", "!")) and not (PAUSE.search("".join(x[2] for x in cur).strip()) and i + 1 < len(words) and words[i + 1][0] - w[1] < STOP_S):
            flush()
    if cur:
        flush()
    joined = []
    for c in out:
        if PAUSE.search(c[2]):
            c[2] = c[2][:-1]
        c[2] = re.sub(r"(?<=[가-힣])\. (?=[가-힣])", lambda m: " " if PAUSE.search(m.string[:m.start() + 1]) else ". ", c[2])
        p = joined[-1] if joined else None
        if p and p[2][-1:] not in ".?!" and not over(p[2].split()[-1], " " + c[2].split()[0]) and c[1] - p[0] <= LONG_S and c[0] - p[1] < STOP_S and len(p[2]) + len(c[2]) < 26 and min(len(p[2]), len(c[2])) <= 9:
            p[1], p[2] = c[1], p[2] + " " + c[2]        # 한 문장이 쉬는 바람에 토막 난 것
        else:
            joined.append(list(c))
    joined = [c for c in joined if re.sub(r"[\s.,!?…]", "", c[2]) not in MADE_UP]
    for i, c in enumerate(joined):
        end = joined[i + 1][0] - 0.05 if i + 1 < len(joined) else c[1] + 1
        c[1] = max(c[0] + 0.3, min(end, max(c[1] + 0.4, c[0] + MIN_S, c[0] + 0.5 + len(c[2]) / 9.0)))    # 뒤가 비었으면 읽을 만큼 띄우고, 다음 자막과 겹치지 않게
        if "\n" not in c[2] and len(c[2]) > LINE:
            parts = re.findall(r" ?[^ ]+", c[2])
            k = split_at(parts, LINE)
            if k:
                c[2] = "".join(parts[:k]) + "\n" + "".join(parts[k:]).strip()
    return joined


# ---------------------------------------------------------------- 구간 셈
def add_span(spans, a, b):
    out = []
    for x, y in sorted(spans + [(a, b)]):
        if out and x <= out[-1][1] + 0.05:
            out[-1] = (out[-1][0], max(out[-1][1], y))
        else:
            out.append((x, y))
    return out


def next_gap(spans, pos, total):
    """pos 부터 아직 안 만든 첫 자리와 그 끝. 뒤가 다 차 있으면 앞쪽의 빈 곳. 다 됐으면 None."""
    for begin in (pos, 0.0):
        at = begin
        for a, b in spans:
            if b <= at:
                continue
            if a > at + 0.5:
                return at, a
            at = max(at, b)
        if at < total - 0.5:
            return at, total
    return None


def stay_awake(on):
    """만드는 동안 PC 가 절전에 들어가지 않게 한다. 켠 스레드에서 꺼야 한다."""
    if os.name == "nt":
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


class Foreign(Exception):
    """한국어가 아닌 영상."""


MADE = 11                            # 듣는 방법이 좋아지면 올린다. 저장해 둔 자막을 다시 만든다


# ---- 배역 이름을 하나로
NAME_SAME = {1: 1, 5: 1, 7: 1, 3: 1, 10: 10, 11: 10, 15: 10}         # ㅐ ㅔ ㅖ ㅒ / ㅙ ㅚ ㅞ
NAME_MOVE = {1: 0, 4: 2, 7: 3, 8: 5, 16: 6, 17: 7, 19: 9, 22: 12, 23: 14, 24: 15, 25: 16, 26: 17}      # 받침 -> 첫소리
NAME_TWO = ("남궁", "황보", "독고", "제갈", "선우", "사공", "서문")
# 이름 뒤에 올 수 있는 것
NAME_TAIL = re.compile(r"(이)?(야|아|가|는|은|를|을|이|랑|한테|한테는|한테도|네|네가|라|라고|라는|라니|랬나|랑은|랑도|씨|씨가|씨는|씨를|씨도|씨한테|님|양|군|까지|만|만큼|도|의|에게|하고|하고는|와|과|보다|부터|처럼|밖에|고|였어|였지|인데|입니다|예요|에요|요|지|구나|잖아|냐)?$")
# 이름의 끝소리가 이런 글자로 적히면 이름이 아니라 흔한 말일 때가 많다 (신에, 인해, 정해)
NAME_LOOSE = "에게데네해세대내개애얘예혜게께제레"


def _key(s, move=True):
    out = []
    for c in s:
        n = ord(c) - 0xAC00
        if not 0 <= n < 11172:
            return None
        out.append([n // 588, n % 588 // 28, n % 28])
    for a, b in zip(out, out[1:]):
        if move and b[0] == 11 and a[2] in NAME_MOVE:       # 성까지 붙은 이름에만 (살아 -> 사라 를 막는다)
            b[0], a[2] = NAME_MOVE[a[2]], 0
    for a, b in zip(out, out[1:]):
        if move and b[1] == 19:                 # 성까지 붙은 이름의 ㅢ 는 ㅣ 로 들린다
            b[1] = 20
        if move and b[0] == 18 and b[1] == 20 and not a[2]:      # 도도희 -> 도도이, 도도히 (받침 뒤의 김희선/김이선은 다른 이름)
            b[0] = 11
    return tuple((a, NAME_SAME.get(b, b), c) for a, b, c in out)


def one_name(names):
    names = [n for n in names if re.match(r"[가-힣]{2,4}$", n)]
    known, full, given = set(names), {}, {}
    for n in names:
        k = 2 if n[:2] in NAME_TWO and len(n) > 3 else 1
        full.setdefault(_key(n), set()).add(n)
        if len(n) - k == 2:
            known.add(n[k:])
            given.setdefault(_key(n[k:], False), set()).add(n[k:])
        elif len(n) == 2:
            given.setdefault(_key(n, False), set()).add(n)

    def word(m):
        w = m.group(0)
        for table, sizes in ((full, (4, 3)), (given, (2,))):
            for n in sizes:
                head, tail = w[:n], w[n:]
                if len(head) < n or head in known or not NAME_TAIL.match(tail):
                    continue
                to = table.get(_key(head, table is full), ())
                if len(to) == 1 and not (n == 2 and head[-1] in NAME_LOOSE) and not (head[-1] == "히" and not tail):       # "도도히 흐른다"
                    return next(iter(to)) + tail
        return w
    return lambda text: re.sub(r"(?<![가-힣])[가-힣]{2,}", word, text) if names else text


def cast(hint):
    """TV 가 준 이름 목록. 이상한 것이 와도 자막은 만든다."""
    if isinstance(hint, str):
        hint = hint.split(",")
    return [x.strip() for x in hint if isinstance(x, str)][:40] if isinstance(hint, (list, tuple)) else []


def dropped(audio, used, cut, loud):
    """말소리 찾기가 버린 긴 자리 가운데 조용하지 않은 곳들. loud: 이 작품 말소리의 크기."""
    import numpy as np
    out, at = [], 0
    for a, b in [u for u in used if u[0] < cut] + [(cut, cut)]:
        if a - at >= GAP_S * RATE:
            x = audio[at:a]
            size = np.sqrt([np.mean(x[i:i + RATE] ** 2) for i in range(0, len(x) - RATE // 2, RATE)])
            on = np.flatnonzero(size >= (loud / 4 if loud else 0.003))      # 조용한 앞뒤는 떼고, 거의 다 조용하면 듣지 않는다
            if len(on) >= min(3, GAP_S / 2):
                out.append((at + int(on[0]) * RATE, min(a, at + (int(on[-1]) + 1) * RATE)))
        at = max(at, b)
    return out


PATTER = re.compile("영상에서만나|시청해주|구독|좋아요|자막제공|한글자막|^감사합니다$")      # 말이 없는 자리에서 모델이 버릇처럼 적는 문구


def new_line(line, at, near):
    """다시 들은 문장이 지금 자막에 없는 말인가. 낱말마다 따지면 이미 있는 말의 반쪽("계속 네가")이 한 번 더 들어간다."""
    import difflib
    a, b, text = at + line[0][0], at + line[-1][1], re.sub(r"\W", "", "".join(w[2] for w in line))
    if sum(max(0.0, min(b, c[1]) - max(a, c[0])) for c in near) > 0.3 * max(0.3, b - a):
        return False
    old = re.sub(r"\W", "", "".join(c[2] for c in near if c[0] < b + 4 and c[1] > a - 4))
    same = sum(m.size for m in difflib.SequenceMatcher(None, text, old, False).get_matching_blocks() if m.size > 1)
    return len(text) > 1 and same < 0.6 * len(text)


def sure(segs, loose):
    """다시 들은 것 가운데 쓸 줄. loose: 말소리 찾기가 버린 자리라 지어내기 쉽다.
    자신·되풀이 값은 창 전체의 것이라, 같은 창의 "아아.." 때문에 진짜 말까지 버리지 않게 줄마다 낱말로 따진다."""
    out, said = [], [re.sub(r"\W", "", s.text) for s in segs]
    for s in segs:
        text, secs = re.sub(r"\W", "", s.text), max(0.3, s.end - s.start)
        if not s.words or s.avg_logprob < -0.8 or said.count(text) > 2 or repeats(s.text) or song(s.text) or text in MADE_UP or PATTER.search(text):
            continue
        if sum(w.probability for w in s.words) < 0.4 * len(s.words):
            continue
        if loose and len(text) < 1.5 * secs:            # 노래나 웅성거림: 자리는 긴데 글이 드물다
            continue
        out.append(s)
    return out


class Job:
    """영상 하나. 만든 자막과 구간을 들고 있고, 보는 자리가 바뀌면 그 자리부터 다시 한다."""

    def __init__(self, box, ask):
        self.box, self.id = box, ask["id"]
        self.fix = one_name(cast(ask.get("hint")))
        self.lock = threading.Lock()
        self.cues, self.spans, self.ver, self.state, self.why = [], [], 0, "준비", ""
        self.holes = []                         # [빈 자리의 시작, 길이]
        self.lost, self.loud = [], 0.0          # 다시 들을 자리 [시작, 끝, 버려진 자리인가(None: 두 번째), 조각의 시작, 조각의 소리], 말소리의 크기
        self.seen, self.heard, self.spent = time.time(), 0.0, 0.0
        self.lang, self.odd = "ko" if ask.get("lang") == "ko" else "", 0.0     # 확인한 언어, 한국어가 아닌 듯한 말을 들은 시간(초)
        self._load()
        self.refresh(ask)
        self.still = bool(ask.get("still"))
        self.pos, self.turn, self.on = float(ask.get("pos") or 0), 0, True
        self.aim, self.at, self.moved_at = self.pos, self.pos, time.time()      # at 도 여기서: 일을 시작하기 전에 TV 가 물으면 "늦었다"고 보고 건너뛴다
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _path(self):
        return os.path.join(self.box.data, "made", hashlib.sha256(self.id.encode()).hexdigest()[:24] + ".json")

    def _load(self):
        try:
            with open(self._path(), encoding="utf-8") as fh:
                old = json.load(fh)
            if old.get("made") == MADE:         # 전 판이 만든 것은 쓰지 않는다
                self.cues, self.spans, self.ver = old["cues"], [tuple(s) for s in old["spans"]], 1
                self.holes = old.get("holes") or []
            self.lang = self.lang or old.get("lang", "")
        except (OSError, ValueError, KeyError):
            pass

    def _save(self):
        self.saved = time.time()
        os.makedirs(os.path.dirname(self._path()), exist_ok=True)
        with self.lock:
            text = json.dumps({"cues": self.cues, "spans": self.spans, "holes": self.holes, "lang": self.lang, "made": MADE}, ensure_ascii=False)
        new = "%s.%x.new" % (self._path(), id(self))        # 막 끈 일과 다시 켠 일이 함께 적을 수 있다
        try:
            with open(new, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(new, self._path())
        except OSError as exc:                  # 못 적어도 보는 데는 지장이 없다
            self.box.say("  자막을 저장하지 못함: %s" % exc)
            if os.path.exists(new):
                try:
                    os.remove(new)
                except OSError:
                    pass
        self.box.tidy()

    def refresh(self, ask):
        self.url, self.headers = ask["url"], ask.get("headers") or {}
        self.size, self.total = int(ask["size"]), float(ask["duration"])

    def covered(self, pos):
        return any(a - 0.6 <= pos < b for a, b in self.spans)

    still = False                               # TV 가 영상을 멈추고 자막이 모이기를 기다린다

    def _pos(self):
        """지금 보고 있을 자리."""
        return self.pos + (0.0 if self.still else min(20.0, time.time() - self.seen))

    def look(self, pos, still=False):
        """TV 가 보고 있는 자리. 지금 만드는 곳에서 이어질 자리가 아니면 그리로 옮긴다."""
        now = time.time()
        with self.lock:
            moved = abs(pos - self.pos - (now - self.seen)) > 6 and abs(pos - self.pos) > 3     # 사람이 옮긴 것 (그냥 흐른 것이 아니라)
            stop, self.still = still and not self.still, still
            self.seen, self.pos = now, pos
            gap = next_gap(self.spans, pos, self.total)
            if gap is None:
                return
            if stop and not moved and gap[0] <= pos + 1 and self.at > gap[0] + 1:       # 보다가 멈췄다. 앞서 만들던 것을 두고 보는 자리부터 다시 한다
                self.aim, self.at, self.moved_at = pos, gap[0], now
                self.turn += 1
                return
            if moved:
                self.aim = pos
                if not (gap[0] - 1.0 <= self.at <= gap[0] + 25.0):
                    self.turn += 1
                    self.at, self.moved_at = gap[0], now      # 새 자리로 갔다고 적어 둔다. 안 그러면 바로 다음 물음에 "늦었다"고 보고 20초를 더 건너뛴다
            elif not still and self.at < pos - LATE_S and not self.covered(pos + 1):
                self.aim = self.at = pos + max(LEAD_S, self.box.lead)         # 만드는 것이 보는 것보다 늦다. 조금 앞으로 건너가 따라잡는다
                self.turn += 1
    at, moved_at, saved = -1e9, 0.0, time.time()

    def ahead(self):
        """만든 자막이 지금 보는 자리보다 몇 초 앞서 있나."""
        pos = self._pos()
        return max([b for a, b in list(self.spans) if a - max(21, self.box.lead + 10) <= pos < b] or [pos]) - pos      # 첫 자막은 보는 자리보다 lead 초쯤 앞에서 시작한다

    def _alive(self, turn):
        return self.on and turn == self.turn and time.time() - self.seen < 90

    def quit(self, why):
        """다른 일에 자리를 내준다. TV 는 다음에 물을 때 까닭을 듣는다."""
        self.on, self.state, self.why = False, "못 함", why

    def _korean(self, got, talk):
        """들은 말이 한국어인가. got: (한국어일 확률, 가장 그럴듯한 다른 말, 그 확률), talk: 말 길이(초).
        아니라고 하기 전에 두 번 듣고 멀리 떨어진 자리도 들어 본다 (외국어 노래나 장면으로 시작하는 드라마가 있다)."""
        if got[0] >= got[2]:
            if talk >= 2:
                self._is_korean()
            return True
        self.odd += talk
        if self.odd >= 10 and self.far is None:         # 먼 자리는 따로 듣는다. 회선이 느리면 오래 걸리는데 그동안 여기서 멈춰 있지 않는다
            self.far = []
            threading.Thread(target=self._far, args=((self.pos + self.total / 3) % max(1.0, self.total - 90),), daemon=True).start()
        return False
    far = None

    def _far(self, at):
        got = None
        try:
            got = self._listen_at(at)
        except Exception as exc:
            self.box.say("  먼 자리를 듣지 못함: %s: %s" % (type(exc).__name__, str(exc)[:80]))
        self.far = [got] if got else None               # 못 들었으면 다음에 다시

    def _judge(self):
        """따로 들어 본 먼 자리가 어느 말인지 나왔으면 정한다."""
        if self.lang or not self.far:
            return
        far, self.far = self.far[0], None
        if far[0] >= far[2]:
            self._is_korean()
        else:
            self.lang = far[1]
            raise Foreign(far[1])

    def _is_korean(self):
        self.lang = "ko"
        if self.odd:                            # 모르는 동안 비워 둔 자리를 처음부터 다시 만든다
            with self.lock:
                self.cues, self.spans, self.odd, self.aim, self.moved_at = [], [], 0.0, self.pos, time.time()
                self.turn += 1
            raise EOFError

    skips = 0

    def _skipped(self, what):
        """바꾸지 못해 건너뛴 소리 토막. 처음 한 번만 적고, 모두 몇 개인지는 끝날 때 적는다."""
        self.skips += 1
        if self.skips == 1:
            self.box.say("  바꾸지 못하는 소리 토막을 건너뜁니다: %s" % what)

    def _listen_at(self, at):
        """at 초부터 말이 6초 넘게 나올 때까지(길어야 90초) 듣고 어느 말인지 본다."""
        import numpy as np
        src, buf, have, mark = Remote(self.url, self.headers, self.size, lambda: self._alive(self.turn)), [], 0.0, 8.0
        try:
            for _, part in sounds(src, at, self._skipped):
                buf.append(part)
                have += len(part) / RATE
                if have >= mark:
                    mark += 8.0
                    audio = np.concatenate(buf)
                    used = pick(speech(audio, 20.0), len(audio), True, 12.0)[0]
                    if have >= 90 or sum(b - a for a, b in used) >= 6 * RATE:
                        return self.box.tongue(audio, used) if used else None
        finally:
            src.close()
        return None

    def _run(self):
        stay_awake(True)
        self.box.status(True)
        try:
            if self.lang not in ("", "ko"):
                raise Foreign(self.lang)
            while self.on and time.time() - self.seen < 90:
                with self.lock:
                    if self.moved_at:           # 하던 것을 마치는 동안에도 영상은 흘렀다. 이미 지나간 자리는 만들지 않는다
                        self.aim, self.moved_at = max(self.aim, self._pos()) + (0.0 if self.still else self.box.lead + self.box.fetch), 0.0
                    turn, gap = self.turn, next_gap(self.spans, min(self.aim, self.total - 2), self.total)
                    self.at = gap[0] if gap else self.total
                if gap is None:
                    if self.far is not None and not self.lang:      # 어느 말인지 아직 듣는 중이다. 비워 둔 채 끝내지 않는다
                        time.sleep(0.2)
                        try:
                            self._judge()
                        except EOFError:
                            pass
                        continue
                    if self.lost:               # 다 만들었다. 빠뜨린 것이 남았으면 마저 듣는다
                        try:
                            self._again(turn)
                        except EOFError:
                            pass
                        continue
                    self.state = "끝"
                    break
                self.state = "만드는 중"
                try:
                    self._make(turn, *gap)
                    self.fails = 0
                except EOFError:
                    pass
                except Foreign:
                    raise
                except Exception as exc:
                    self.fails += 1
                    self.box.say("  잠깐 멈춤: %s: %s" % (type(exc).__name__, str(exc)[:120]))
                    if self.fails >= 4:
                        raise
                    time.sleep(1.5 * self.fails)
            else:
                self.state = self.state if self.why else "쉼"
        except Foreign as exc:
            self.cues, self.spans, self.ver, self.state, self.why = [], [], self.ver + 1, "못 함", "다른 언어"
            self.box.say("  한국어가 아닌 영상입니다 (%s)" % exc)
        except Exception as exc:
            self.state, self.why = "못 함", "%s: %s (%s)" % (type(exc).__name__, str(exc)[:160], ENGINE)
        finally:
            stay_awake(False)
            self.box.status(any(j is not self and j.thread.is_alive() for j in list(self.box.jobs.values())))
            self._save()
            self.box.say("  %s: 자막 %d장%s%s" % (self.state, len(self.cues), "  " + self.why if self.why else "", "  걸러낸 소리 토막 %d개" % self.skips if self.skips else ""))
    fails = 0

    def _hole(self, at, size):
        """소리가 size 초 비었다. 화면도 함께 비었으면 TV(Kodi)는 그 자리를 건너뛰어 그 뒤를 그만큼 일찍 보여 준다. TV 가 자막을 맞추게 적어 둔다."""
        if any(abs(a - at) < 2 for a, _n in self.holes):
            return
        src = Remote(self.url, self.headers, self.size, lambda: self._alive(self.turn))
        try:
            size = picture_hole(src, at, size)
        except Exception as exc:
            self.box.say("  빈 자리를 확인하지 못함: %s" % type(exc).__name__)
            return
        finally:
            src.close()
        if size:
            with self.lock:
                self.holes = sorted(self.holes + [[round(at, 2), round(size, 2)]])
                self.ver += 1
            self.box.say("  %s 에서 화면과 소리가 %.1f초 비어 있음" % (clock(at), size))
            self._save()

    def _lose(self, base, audio, used, words, cut):
        """이 조각에서 글이 되지 못한 자리를 적어 둔다: 글 없이 지나간 말소리, 말소리 찾기가 버린 시끄러운 자리."""
        import numpy as np
        mine = [(a, min(b, cut)) for a, b in used if a < cut]
        if mine:
            now = float(np.sqrt(np.mean(np.concatenate([audio[a:b] for a, b in mine]) ** 2)))
            self.loud = now if not self.loud else self.loud * 0.7 + now * 0.3
        gone = [(x * RATE, y * RATE) for x, y in self.box.gone]             # 지어낸 줄로 보고 버린 자리는 되살리지 않는다
        spots = [(a, b, False) for a, b in holes(mine, words, 1.6) if not any(x < b and a < y for x, y in gone)] + [(a, b, True) for a, b in dropped(audio, used, cut, self.loud)]
        voice = None
        for a, b, loose in sorted(spots):
            for x in range(a, b, 27 * RATE):    # 앞뒤 0.5초까지 창 하나에 들어가게
                if loose:                       # 말소리 값이 조금도 오르지 않는 곳은 음악이나 소음뿐이다 (고칠 때 본 41곳에서 진짜 말은 모두 0.1 넘는 곳에서 나왔다)
                    if voice is None:
                        from faster_whisper.vad import get_vad_model
                        voice = get_vad_model()(np.pad(audio, (0, -len(audio) % 512))).reshape(-1)
                    if max(voice[x // 512:min(b, x + 27 * RATE) // 512 + 1], default=0.0) < 0.1:
                        continue
                if min(b, x + 27 * RATE) - x >= RATE // 2:
                    self.lost.append([base + x / RATE, base + min(b, x + 27 * RATE) / RATE, loose, base, audio])

    def _again(self, turn):
        """덤으로 하는 일이라, 여기서 무엇이 잘못돼도 자막 만들기는 멈추지 않는다."""
        try:
            self._listen_again(turn)
        except EOFError:
            raise
        except Exception as exc:
            self.lost = []
            self.box.say("  다시 듣기를 그만둠: %s: %s" % (type(exc).__name__, str(exc)[:80]))

    def _listen_again(self, turn):
        """적어 둔 자리 하나를 말소리 찾기 없이 다시 듣고, 비어 있던 데만 채운다."""
        pos = self._pos()
        soon = [x for x in self.lost if x[0] > pos + 30] or self.lost   # 곧 볼 자리부터. 이미 지나간 자리는 맨 나중
        head = min(soon, key=lambda x: x[0])
        base, audio, at = head[3], head[4], max(head[3], head[0] - 0.5)
        take = [x for x in self.lost if x is head or x[4] is audio and x[0] >= head[0] and x[1] <= at + 27.5 and (x[2] is None) == (head[2] is None)]    # 가까운 것은 한 창에
        end = max(x[1] for x in take) + 0.5
        got = self.box.hear_again(audio[int((at - base) * RATE):int((end - base) * RATE)], any(x[2] is not False for x in take), lambda: self._alive(turn))
        more = [[x[0] + 3.0, x[1], None, base, audio] for x in take if got and x[2] and x[1] - x[0] > GAP_S]     # 말이 나온 자리는 시작을 조금만 달리해도 다르게 들린다. 3초 뒤에서 한 번 더 듣고 합친다
        self.lost = [x for x in self.lost if not any(x is y for y in take)] + more
        while sum({id(x[4]): len(x[4]) for x in self.lost}.values()) > 900 * RATE:       # 기억 60MB 까지
            self.lost = [x for x in self.lost if x[4] is not self.lost[0][4]]
        with self.lock:
            if turn != self.turn:
                raise EOFError
            near = [c for c in self.cues if c[1] > at - 1 and c[0] < end + 1]
            free = [w for line in got if new_line(line, at, near) for w in line]
            made = group([(at + x, at + y, w) for x, y, w in free]) if free else []
            made = on_voice(made, voices(audio, at), until=end) if made else made
            old = "".join(re.sub(r"\W", "", c[2]) for c in near)
            made = [c for c in made if len(re.sub(r"\W", "", c[2])) > 1 and re.sub(r"\W", "", c[2]) not in old]      # 옆 장에 이미 있는 말
            if not made:
                return
            for c in made:
                c[2] = self.fix(c[2])
            self.cues = sorted(self.cues + made)
            for c, d in zip(self.cues, self.cues[1:]):
                if c[1] > d[0] - 0.05:
                    c[1] = max(c[0] + 0.05, d[0] - 0.05) if d[0] - c[0] > 0.1 else d[0]
            self.ver += 1
        self.box.say("  %s 에서 빠뜨린 말 %d장을 채움" % (clock(at), len(made)))

    def _make(self, turn, start, stop):
        """start 부터 stop 까지. 처음엔 짧게 듣고 바로 내보내고, 앞서가기 시작하면 길게 듣는다(그게 빠르고 정확하다)."""
        import numpy as np
        t0, past = time.time(), np.zeros(0, np.float32)
        src = Remote(self.url, self.headers, self.size, lambda: self._alive(turn), self.ahead)
        line, bad = queue.Queue(maxsize=400), []

        def pull():
            try:
                for item in sounds(src, start, self._skipped):
                    while True:
                        if not self._alive(turn):
                            return
                        try:
                            line.put(item, timeout=0.5)
                            break
                        except queue.Full:
                            pass
            except Exception as exc:
                bad.append(exc)
            finally:
                while self._alive(turn):
                    try:
                        line.put(None, timeout=0.5)
                        break
                    except queue.Full:
                        pass
        threading.Thread(target=pull, daemon=True).start()
        quick = self.box.device == "CPU"
        bite = BITE_CPU if quick else BITE_S
        held = 0.0                              # 한 번 들어 보고 모자라 더 모으는 중인 길이
        buf, base, want, first, over, end = [], None, self.box.first_s, True, False, False      # over: 받을 소리가 더 없다, end: 다 들었다
        have, spent, turns, rush = 0.0, 0.0, 0, False
        try:
            while not end:
                self._judge()
                rush = first and not self.still                    # 말이 끊기지 않아도 지금 내보낼까
                while have < want and not over:
                    if not self._alive(turn):
                        raise EOFError
                    try:
                        item = line.get(timeout=0.3)
                    except queue.Empty:
                        self._judge()
                        if bad:
                            raise bad[0]
                        if have >= max(bite, held + 3.0) and self.ahead() < NEAR_S:
                            rush = True         # 소리가 천천히 온다. 모일 때까지 기다리지 않는다
                            break
                        continue
                    if item is None:
                        if bad:
                            raise bad[0]
                        over = True
                        break
                    if base is None:
                        base = max(start, item[0])
                    hole = item[0] - base - have            # 중간에 소리가 빠진 파일: 빈 소리로 채워야 뒤가 당겨지지 않는다
                    if hole >= 1.0:
                        threading.Thread(target=self._hole, args=(base + have, hole), daemon=True).start()
                    if hole > 0.2:
                        buf.append(np.zeros(int(min(hole, stop - base - have + 1.0) * RATE), np.float32))
                        have += len(buf[-1]) / RATE
                    buf.append(item[1])
                    have += len(item[1]) / RATE
                    if base + have >= stop:
                        over = True
                end, held = over, 0.0
                if base is None:
                    break
                if first:
                    self.box.fetch = min(8.0, (self.box.fetch + time.time() - t0) / 2)
                audio = np.concatenate(buf) if buf else np.zeros(0, np.float32)
                t1, keep = time.time(), len(audio) / RATE
                if quick:                       # 말이 끊긴 자리까지만 들으므로 같은 소리를 두 번 듣지 않는다
                    parts = speech(audio, 600.0, QUIET)
                    used, cut, full, part = pack(parts, len(audio), over)
                    if rush and not full and cut < len(audio) * 0.5:        # 서두를 때도 말이 끊긴 자리에서 자르되, 그런 자리가 너무 앞이면 있는 대로 듣는다
                        used, cut, full, part = pack(parts, len(audio), True)
                    if not over and not full and not rush and (cut < RATE or used and have < 100):
                        want, held = have + 10.0, have      # 창이 덜 찼다. 소리를 받는 것은 듣는 것보다 훨씬 빠르다
                        spent += time.time() - t1
                        continue
                    words, tongue = self.box.hear_quick(audio, used, not self.lang, lambda: self._alive(turn)) if used else ([], None)
                    if used:
                        self.box.paid(time.time() - t1)
                    if not over and rush and cut >= len(audio) - 1:     # 서둘러 내보낸 것: 끝에 걸린 낱말과 말의 앞머리일 수 있는 끝 0.3초는 다음 몫
                        if used and used[-1][1] >= len(audio) - RATE * 0.3 and len(words) > 1:
                            cut = int(words.pop()[0] * RATE)
                        elif not used:
                            cut = max(0, len(audio) - int(RATE * 0.3))
                    if part is not None:        # 토막 가운데서 잘랐다: 말이 끊긴 데까지만 쓰고 거기서 이어 듣는다
                        words, at = whole(words, part / RATE, cut / RATE, len(used) == 1)
                        cut = int(at * RATE)
                    talk = sum(y - x for x, y in used) / RATE
                    turns += bool(used)
                    end, keep = over and cut >= len(audio) - 1, cut / RATE
                else:
                    words, voice = self.box.hear(np.concatenate([past, audio]), lambda: self._alive(turn)) if len(audio) > RATE // 2 else ([], 0.0)
                    back = len(past) / RATE
                    words = [(max(0.0, x - back), y - back, w) for x, y, w in words if (x + y) / 2 > back]
                    if words and self.lang == "ko":
                        words = self.box.fill(audio, speech(audio, 20.0), words, lambda: self._alive(turn))
                    used = pick(speech(audio, 20.0), len(audio), True, 12.0)[0] if words and not self.lang else []
                    tongue, talk = self.box.tongue(audio, used) if used else None, sum(y - x for x, y in used) / RATE
                if tongue and not self._korean(tongue, talk):
                    words = []                  # 아직 모르면 엉뚱한 한국어를 내보내지 않는다
                spent += time.time() - t1
                if not end and not quick:       # 끝에 걸린 말은 다음에 이어서 다시 듣는다
                    if words:
                        ends = [w[1] for i, w in enumerate(words) if w[1] < keep - 0.8 and
                                (w[2].rstrip().endswith((".", "?", "!")) or (i + 1 < len(words) and words[i + 1][0] - w[1] > 0.5))]
                        if ends:
                            keep = ends[-1] + 0.05
                        elif rush and len(words) > 2:
                            keep = words[-2][1] + 0.01          # 먼저 내보내는 것이 낫다. 마지막 낱말만 다시 듣는다
                        elif keep > 45:
                            keep = words[-1][1] + 0.05
                        else:
                            want, held = keep + 8.0, keep
                            spent = 0.0
                            continue
                    else:
                        keep = max(0.0, keep - (1.5 if voice < 0.3 else 3.0))
                made = group([(base + w[0], base + w[1], w[2]) for w in words if w[1] <= keep + 0.01])
                made = on_voice(made, voices(audio, base), until=base + keep) if made else made
                for c in made:
                    c[2] = self.fix(c[2])
                with self.lock:
                    if turn != self.turn:
                        raise EOFError
                    a, b = base if not first else start, base + keep
                    if end and base + keep >= stop - 1.5:
                        b = stop
                    self.cues = sorted([c for c in self.cues if not (a - 0.2 <= c[0] < b)] + made)
                    for c, d in zip(self.cues, self.cues[1:]):          # 조각이 만나는 자리에서 두 장이 겹치지 않게
                        if c[1] > d[0] - 0.05:
                            c[1] = max(c[0] + 0.05, d[0] - 0.05) if d[0] - c[0] > 0.1 else d[0]
                    self.spans = add_span(self.spans, a, b)
                    self.at, self.ver = b, self.ver + 1
                self.heard += keep
                self.spent += spent
                if time.time() - self.saved > 60:
                    self._save()
                if first:
                    self.box.say("  %s 자리의 첫 자막까지 %.1f초 (듣기 %.1f초)" % (clock(start), time.time() - t0, spent))
                    first = False
                cut = int(keep * RATE)
                if quick and self.lang == "ko":
                    self._lose(base, audio, used, words, cut)
                    if self.lost and not self.still and self.ahead() >= 2 * self.box.win + 10:      # 다시 듣는 창과 그다음 창이 도는 동안에도 비지 않게
                        self._again(turn)
                past = np.concatenate([past, audio[:cut]])[-int(PAST_S * RATE):]
                buf, base = [audio[cut:]], base + cut / RATE
                have = len(buf[0]) / RATE
                want = max(have + 5.0, ROOM * 1.3) if quick else min(60.0, max(12.0, want * 1.6)) if self.ahead() > NEAR_S else max(have + BITE_S, 10.0)
                spent = 0.0
                if end and stop < self.total - 1.5:
                    return
            if end:                             # 소리가 영상보다 먼저 끝나는 파일
                with self.lock:
                    if turn == self.turn and stop >= self.total - 1.5:
                        self.spans = add_span(self.spans, base if base is not None else start, stop)
                        self.ver += 1
        finally:
            src.close()


def clock(t):
    return "%d:%02d" % (t // 60, t % 60)


REST_S, KEEP = 600, 500      # 이만큼(초) 부탁이 없으면 모델을 내린다. 만든 자막은 이만큼(편) 둔다


def give_back():
    """다 쓴 메모리를 운영체제에 돌려준다 (리눅스는 시키지 않으면 쥐고 있다)."""
    import ctypes, gc
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass


def cores(info="/proc/cpuinfo"):
    """쓸 스레드 수: 실제 코어 수(길어야 4). 한 코어를 둘로 보이게 하는 CPU 에서 다 쓰면 오히려 느리다
    (NAS i3-4130T, 2코어 4스레드: 스레드 2개 2.5배, 4개 2.0배). 모르면 0 = 라이브러리에 맡긴다."""
    try:
        mine, seen = os.sched_getaffinity(0), set()
        with open(info, encoding="utf-8", errors="replace") as fh:
            for part in fh.read().split("\n\n"):
                row = {k.strip(): v.strip() for k, _, v in (r.partition(":") for r in part.splitlines())}
                if row.get("processor", "").isdigit() and int(row["processor"]) in mine:
                    seen.add((row.get("physical id"), row["core id"]) if "core id" in row else row["processor"])     # ARM 은 코어 번호가 없다
        return min(4, len(seen) or len(mine))
    except (AttributeError, OSError):
        return 0


class Box:
    def __init__(self, a):
        self.data = os.path.abspath(a.data)
        os.makedirs(self.data, exist_ok=True)
        self.name, self.port, self.jobs, self.lock, self.ear = a.name or socket.gethostname(), a.port, {}, threading.Lock(), threading.Lock()
        self.account_path, self.account_at, self.user, self.key = os.path.join(self.data, "account.txt"), None, "", b""
        self.wrong, self.tok, self.used_at = [], None, time.time()
        self.nonces, self.door = {}, Door(os.path.join(self.data, "tvs.json"), self.name)
        self.fetch = 4.0                                # 첫 소리가 오는 데 걸리는 시간. 재 보면서 맞춘다
        self.first_s, self.lead = FIRST_S, 0.0          # 첫 자막에 쓸 소리 길이, 그것을 듣는 동안 흘러갈 시간(그만큼 앞에서 시작한다)
        self.account()
        self._model(a)

    def say(self, text):
        print(time.strftime("%H:%M:%S ") + text, flush=True)

    def _model(self, a):
        import numpy as np
        from faster_whisper import WhisperModel
        from faster_whisper.utils import download_model
        self.say("인식 모델을 준비합니다 (처음 한 번만 받습니다)")
        path = download_model(MODEL, cache_dir=a.model or os.path.join(self.data, "model"))
        self.device = ""
        if a.device in ("auto", "cuda"):
            try:
                import ctranslate2
                if ctranslate2.get_cuda_device_count() > 0:
                    self.model = WhisperModel(path, device="cuda", compute_type="int8_float16")
                    list(self.model.transcribe(np.zeros(RATE, np.float32), language="ko")[0])
                    self.device = "그래픽카드"
            except Exception as exc:
                self.say("그래픽카드를 쓰지 못합니다: %s" % str(exc)[:160])
        if not self.device:
            self.model = WhisperModel(path, device="cpu", compute_type="int8", cpu_threads=a.threads or cores())
            self.device = "CPU"
            for _ in range(2):                  # 이 컴퓨터가 얼마나 빠른지: 창 1초를 계산하는 데 드는 시간
                t = time.time()
                self.model.encode(np.zeros((self.model.feature_extractor.mel_filters.shape[0], 800), np.float32))
                pace = (time.time() - t) / 8
            self.plan(pace)
            self.say("빠르기: 소리 1초 창에 %.2f초" % pace)
        self.used_at = time.time()
        threading.Thread(target=self.rest, daemon=True).start()
        self.status(False)
        self.say("준비됐습니다 (%s, %s)" % (self.device, ENGINE))

    def hear(self, audio, live=lambda: True, peek=None):
        """([(시작, 끝, 낱말)], 말소리 초). peek: 첫 창을 계산한 것을 받아 볼 것. 참을 돌려주면 듣지 않고 그만둔다."""
        with self.ear:
            m = self.awake()
            usual, first = m.encode, [peek]

            def step(mel):
                got, look = usual(mel), first.pop() if first else None
                if not live():
                    raise EOFError              # 계산하는 사이에 다른 자리로 옮겼다. 글로 적지 않고 바로 버린다
                if look and look(got):
                    raise Foreign("")
                return got
            m.encode = step
            try:
                return self._hear(m, audio, live)
            finally:
                m.encode = usual

    def hear_again(self, audio, loose, live):
        """CPU: 빠뜨린 자리를 말소리 찾기 없이 듣는다. 문장마다 [(시작, 끝, 낱말)]"""
        with self.ear:
            m = self.awake()
            usual = m.encode

            def step(mel):
                got = usual(mel)
                if not live():
                    raise EOFError
                return got
            m.encode = step
            try:
                segs, _ = m.transcribe(audio, language="ko", beam_size=1, vad_filter=False, word_timestamps=True, condition_on_previous_text=False, temperature=0.0)
                return [[(float(w.start), float(w.end), w.word) for w in s.words] for s in sure(list(segs), loose)]
            finally:
                m.encode = usual

    def _hear(self, m, audio, live):
        segs, info = m.transcribe(audio, language="ko", beam_size=5 if self.device != "CPU" else 1, vad_filter=True,
                                           word_timestamps=True, vad_parameters={"threshold": HEAR, "min_silence_duration_ms": 400, "speech_pad_ms": QUIET if self.device == "CPU" else 400},
                                           condition_on_previous_text=False,
                                           # 글이 이상하면 다시 적는데, 다섯 번까지 가면 NAS 에서는 창 하나에 40초가 밀린다
                                           temperature=(0.0, 0.2) if self.device == "CPU" else (0.0, 0.2, 0.4, 0.6, 0.8, 1.0))
        heard = []
        for s in segs:
            if not live():
                raise EOFError              # 다른 자리로 옮겼다
            if s.compression_ratio > 2.6 or (s.no_speech_prob > 0.8 and s.avg_logprob < -1.0):
                continue                    # 같은 말을 되풀이하거나 없는 말을 지어낸 것
            if song(s.text):
                continue                    # 배경 노래의 영어 가사
            heard.append(s)
        kept = thin(heard, audio)
        self.gone = [(s.start, s.end) for s in heard if not any(s is k for k in kept)]
        words = [(float(w.start), float(w.end), w.word) for s in kept for w in lyric(s.words or ())]
        return words, info.duration_after_vad

    def awake(self):
        """내려 두었던 모델을 다시 올린다. self.ear 를 쥔 채 부른다."""
        if not self.model.model.model_is_loaded:
            t = time.time()
            self.model.model.load_model()
            self.say("인식 모델을 다시 올렸습니다 (%.1f초)" % (time.time() - t))
        self.used_at = time.time()
        return self.model

    def rest(self):
        """한동안 부탁이 없으면 모델을 내려 메모리를 돌려준다."""
        while True:
            time.sleep(20)
            with self.lock:
                busy = any(j.thread.is_alive() for j in self.jobs.values())
            if busy or time.time() - self.used_at < REST_S or not self.model.model.model_is_loaded:
                continue
            with self.ear:
                self.model.model.unload_model()
            give_back()
            self.say("쉬는 동안 메모리를 돌려주었습니다")

    def busy(self):
        return any(j.thread.is_alive() for j in list(self.jobs.values()))

    def status(self, busy):
        """알림 영역 아이콘 같은 것이 읽는 파일."""
        try:
            with open(os.path.join(self.data, "status.json"), "w", encoding="utf-8") as fh:
                json.dump({"device": self.device, "busy": busy, "pid": os.getpid()}, fh, ensure_ascii=False)
        except OSError:
            pass

    def tidy(self):
        """만든 자막은 최근 것만 둔다."""
        folder = os.path.join(self.data, "made")
        try:
            old = sorted((os.path.getmtime(os.path.join(folder, n)), n) for n in os.listdir(folder) if n.endswith(".json"))
            for _, n in old[:-KEEP]:
                os.remove(os.path.join(folder, n))
        except OSError:
            pass

    def tongue(self, audio, used):
        """어느 말인가: (한국어일 확률, 가장 그럴듯한 다른 말, 그 확률)."""
        import numpy as np
        with self.ear:
            m = self.awake()
            sound = np.concatenate([audio[a:b] for a, b in used])[:RATE * 12]
            mel = m.feature_extractor(np.concatenate([sound, np.zeros(RATE * 3, np.float32)]), padding=0)
            return self._which(m.encode(mel[:, :min(3000, mel.shape[1] // 2 * 2)]))

    def _which(self, enc):
        got = {k.strip("<|>"): p for k, p in self.model.model.detect_language(enc)[0]}
        best = max((k for k in got if k != "ko"), key=got.get)
        return got.get("ko", 0.0), best, got[best]

    gone = []                                   # 방금 들은 창에서 지어낸 것으로 보고 버린 자리

    def hear_quick(self, audio, used, ask=False, live=lambda: True):
        """CPU: 창 하나에 맞춰 자른 소리를 PC 와 같은 길로 듣는다. ([(시작, 끝, 낱말)], 어느 말인지는 ask 일 때만)"""
        a, b, which = used[0][0], used[-1][1], [None]

        def peek(enc):
            which[0] = self._which(enc)
            return which[0][0] < which[0][2]
        try:
            words = self.hear(audio[a:b], live, peek if ask else None)[0]
            self.gone = [(x + a / RATE, y + a / RATE) for x, y in self.gone]
        except Foreign:
            words = []                          # 한국어가 아니다. 글로 적지 않는다
        return [(x + a / RATE, y + a / RATE, w) for x, y, w in words], which[0]

    def plan(self, pace):
        """창 하나는 말이 적어도 늘 30초를 계산하므로 처음부터 꽉 채워 듣는다. 그동안 흘러갈 시간만큼 앞에서 시작한다."""
        self.first_s = ROOM * 1.3
        self.win = 0.0
        self.paid(30 * pace * 2.0)              # 아직 재지 않았다. 켤 때 잰 것은 한가할 때의 값이고, 보는 동안에는 이 두 배쯤 든다 (NAS: 17.7초로 셈한 창이 36~42초)

    win = 0.0

    def paid(self, took):
        """창 하나에 실제로 걸린 시간. 다음에 시작할 때 이만큼 앞에서 시작한다."""
        self.win = (self.win + took) / 2 if self.win else took
        c = self.win
        # 느린 기계: 첫 창이 다 되기 전에 그 자리에 닿지 않게(c), 둘째 창이 다 되기 전에 첫 창이 덮은 35초가 끝나지 않게(2c - 35), 여유 5초까지
        self.lead = min(60.0, max(c + 3, 2 * c - 30)) if c > 25 else min(20.0, c * 0.7)

    def fill(self, audio, used, words, live):
        """글 없이 지나간 말소리만 따로 한 번 더 듣는다."""
        missed = holes(used, words, 1.6)
        if missed and (words or len(used) > 1):
            room, some, n = int(WIN * RATE), [], 0
            for a, b in missed:
                if some and n + b - a > room:
                    break
                some.append((a, b))
                n += b - a
            words = sorted(words + self._quick(audio, some, False, live, True)[0])
        return words

    def _quick(self, audio, used, ask, live, again=False):
        import numpy as np
        from faster_whisper.feature_extractor import FeatureExtractor
        from faster_whisper.tokenizer import Tokenizer
        from faster_whisper.transcribe import get_suppressed_tokens, merge_punctuations
        hush, parts, places, n = np.zeros(int(JOIN * RATE), np.float32), [], [], 0
        for a, b in used:
            if parts:
                parts.append(hush)
                n += len(hush)
            places.append((n / RATE, a / RATE, (b - a) / RATE))         # 붙인 자리, 원래 자리, 길이
            parts.append(audio[a:b])
            n += b - a
        sound, best = np.concatenate(parts), None
        with self.ear:
            m, which = self.awake(), None
            if self.tok is None:
                self.tok = Tokenizer(m.hf_tokenizer, True, task="transcribe", language="ko")
                self.mute = get_suppressed_tokens(self.tok, [-1])
            for squeeze, tail in TRIES:
                hop = int(160 * squeeze)
                squeeze = hop / 160.0
                frames = min(3000, int((n / RATE / squeeze + tail) * 50) * 2)
                make = FeatureExtractor(feature_size=m.feature_extractor.mel_filters.shape[0], hop_length=hop)
                mel = make(np.concatenate([sound, np.zeros(max(0, frames * hop - n) + hop, np.float32)]), padding=0)[:, :frames]
                if not live():
                    raise EOFError
                enc = m.encode(mel)
                if not live():
                    raise EOFError              # 다른 자리로 옮겼다
                if ask and which is None:
                    which = self._which(enc)
                    if which[0] < which[2]:
                        return [], which
                got = m.model.generate(enc, [list(self.tok.sot_sequence) + [self.tok.no_timestamps]], beam_size=BEAM, return_no_speech_prob=True,
                                       return_scores=True, suppress_tokens=self.mute, max_length=int(24 + n / RATE * 11))[0]
                ids = [i for i in got.sequences_ids[0] if i < self.tok.eot]
                text = self.tok.decode(ids).strip()
                clean = tidy_text(text)
                k = len(ids)
                while clean != text and k > 0 and len(self.tok.decode(ids[:k]).strip()) > len(clean):
                    k -= 1
                if best is None or len(clean) > len(best[1]):
                    best = ids[:k], clean, enc, mel.shape[1], squeeze, got
                if clean == text and not repeats(text) and (n / RATE < 8 or len(text) > n / RATE * POOR):       # 말은 긴데 글이 적으면 놓친 것
                    break
            ids, text, enc, wide, squeeze, got = best
            if repeats(text) or again and (got.no_speech_prob > 0.5 or got.scores[0] < -0.7):       # 다시 들은 것은 또렷할 때만 쓴다
                return [], which
            if not text or (got.no_speech_prob > 0.8 and got.scores[0] < -1.0):
                return [], which
            said = m.find_alignment(self.tok, [ids], enc, wide)[0]
        merge_punctuations(said, "\"'“¿([{-", "\"'.。,，!！?？:：”)]}、")
        words = []
        for w in said:
            if not w["word"]:
                continue
            x, y = float(w["start"]) * squeeze, float(w["end"]) * squeeze
            at, real, size = home(places, y)
            x = min(max(x - at, 0.0), size - 0.05)
            y = min(max(y - at, x + 0.05), size, x + 1.5)
            words.append((real + x, real + max(x + 0.05, y), w["word"]))
        return words, which

    # ---- 비밀번호
    def account(self):
        """account.txt 를 읽는다. 없으면 만든다. 고쳐 적었으면 새로 읽는다. NAS 는 설치 글에 적은 것(환경 변수)을 쓴다."""
        word = os.environ.get("PLEXKM_PASSWORD", "").strip()
        if word:
            if self.account_at != "env":
                self.user = os.environ.get("PLEXKM_ID", "").strip().lower() or "plexkm"
                self.key, self.account_at = b"" if word == "바꾸세요" or len(word) < 8 else key_of(self.user, word), "env"      # 전의 연결 방식. 짧은 비밀번호로는 받지 않는다
                self.door.password("" if word == "바꾸세요" else word)
            return
        try:
            at = os.path.getmtime(self.account_path)
        except OSError:
            with open(self.account_path, "w", encoding="utf-8") as fh:
                fh.write("비밀번호=%04d\n" % secrets.randbelow(10000))
            try:
                os.chmod(self.account_path, 0o600)
            except OSError:
                pass
            at = os.path.getmtime(self.account_path)
        if at != self.account_at:
            with open(self.account_path, encoding="utf-8-sig") as fh:
                got = dict(line.strip().split("=", 1) for line in fh if "=" in line)
            self.user, word = got.get("아이디", "plexkm").strip().lower(), got.get("비밀번호", "").strip()
            self.key, self.account_at = key_of(self.user, word) if len(word) >= 8 else b"", at
            self.door.password(word)

    def guessing(self, who):
        """같은 기기가 1분에 10번 틀리면 잠깐 받지 않는다."""
        self.wrong = [w for w in self.wrong if time.time() - w[0] < 60][-2000:]
        return sum(w[1] == who for w in self.wrong) >= 10

    def seen_before(self, nonce):
        """맞는 비밀번호로 온 글이라도 한 번만 받는다."""
        with self.lock:
            if nonce in self.nonces:
                return True
            self.nonces[nonce] = 1
            while len(self.nonces) > 20000:
                self.nonces.pop(next(iter(self.nonces)))
        return False

    # ---- TV 가 부탁하는 일
    def do(self, ask):
        what, jid = ask.get("do"), str(ask.get("id") or "")
        if what == "hello":
            return {"ok": 1, "name": self.name, "device": self.device, "v": V, "busy": self.busy()}
        with self.lock:
            job = self.jobs.get(jid)
            if what == "start":
                if urlsplit(ask["url"]).scheme not in ("http", "https"):
                    raise ValueError("주소")
                others = sorted((j for k, j in self.jobs.items() if k != jid and j.on and j.thread.is_alive()), key=lambda j: j.seen)
                for other in others if self.device == "CPU" else others[:-1]:      # 그래픽카드는 둘까지 번갈아, CPU 는 나중 것 하나만
                    other.quit("다른 TV")
                for k in [k for k, j in self.jobs.items() if k != jid and not j.thread.is_alive() and time.time() - j.seen > 120]:
                    self.jobs.pop(k)
                if job is None or (not job.on or not job.thread.is_alive()) and job.state != "끝":      # 막 끈 일은 아직 살아 있어도 다시 쓰지 않는다
                    if job is not None:
                        job.on = False
                    self.say("자막을 만듭니다: %s 자리부터" % clock(float(ask.get("pos") or 0)))
                    job = self.jobs[jid] = Job(self, ask)
                else:
                    job.refresh(ask)
                    job.look(float(ask.get("pos") or 0), bool(ask.get("still")))
        if job is None:
            return {"state": "없음"}
        if what == "stop":
            job.on = False
            return {"state": "멈춤"}
        if what == "get":
            job.look(float(ask.get("pos") or 0), bool(ask.get("still")))
        with job.lock:
            same = int(ask.get("since") or -1) == job.ver
            return {"ver": job.ver, "cues": None if same else job.cues, "spans": job.spans, "holes": job.holes, "state": job.state, "why": job.why,
                    "speed": round(job.heard / job.spent, 1) if job.spent else 0}


BUSY_PORT = 98                      # 이미 켜져 있을 때의 종료 코드


def take_port(port):
    """모델을 올리기 전에 자리부터 잡는다. 이미 켜져 있으면 OSError. 답은 준비가 끝난 뒤에 시작한다."""
    class S(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = os.name != "nt"       # 윈도우에서는 이것이 켜져 있으면 두 개가 같은 포트로 켜진다
    s = S(("", port), None, bind_and_activate=False)
    try:
        s.server_bind()
    except OSError:
        s.server_close()
        raise
    return s


def serve(box, server, find_port=FIND):
    class H(BaseHTTPRequestHandler):
        protocol_version, timeout = "HTTP/1.1", 30

        def log_message(self, *a):
            pass

        def _send(self, code, data):
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n > 1 << 16:
                    self.close_connection = True                # 읽지 않은 글이 다음 부탁으로 읽히지 않게
                    return self._send(413, b"")
                body = self.rfile.read(n)
                who = self.client_address[0]
                box.account()
                if self.path == "/pair":
                    code, out = box.door.pair(body)
                    if code == 200 and b'"box"' in out:
                        box.say("TV 를 연결했습니다: %s" % who)
                    return self._send(code, out)
                if self.path != "/do":
                    return self._send(404, b"")
                user = (self.headers.get("X-User") or "").strip().lower()
                key = box.door.key(user)                        # 연결해 둔 TV
                if not key and box.guessing(who):
                    return self._send(429, b"")
                try:
                    key = key or (box.key if user == box.user else b"")
                    if not key:
                        raise ValueError
                    ask = unseal(key, body)
                    if box.seen_before(body[:16]):
                        return self._send(403, b"")         # 엿들은 글을 다시 보낸 것
                except ValueError:
                    box.wrong.append((time.time(), who))
                    return self._send(403, b"")
                try:
                    out = box.do(ask)
                except (KeyError, ValueError, TypeError) as exc:
                    out = {"state": "못 함", "why": "%s: %s" % (type(exc).__name__, exc)}
                self._send(200, seal(key, out))
            except (ValueError, OSError):
                try:
                    self._send(403, b"")
                except OSError:
                    pass

    def find():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("", find_port))
        except OSError as exc:
            box.say("찾기 포트 %d 을 쓸 수 없어 TV 가 저절로 찾지 못합니다: %s" % (find_port, exc))
            return
        while True:
            try:
                data, who = s.recvfrom(200)
                if data == b"PLEXKM_SUBTITLE?":
                    s.sendto(json.dumps({"name": box.name, "port": box.port, "v": V}).encode("utf-8"), who)
            except OSError:
                time.sleep(0.2)
    threading.Thread(target=find, daemon=True).start()
    server.RequestHandlerClass = H
    server.server_activate()
    where = "설치 글의 맨 위" if box.account_at == "env" else box.account_path
    box.say("TV 를 기다립니다. 비밀번호: %s" % where if box.door.word else "비밀번호를 정하지 않아 TV 를 받지 않습니다. 적고 다시 켜세요: %s" % where)
    server.serve_forever()


def gpu_files():
    """pip 로 받은 NVIDIA 라이브러리를 윈도우가 찾게 한다."""
    if os.name != "nt":
        return
    import site
    for base in site.getsitepackages():
        root = os.path.join(base, "nvidia")
        for sub in (os.listdir(root) if os.path.isdir(root) else ()):
            path = os.path.join(root, sub, "bin")
            if os.path.isdir(path):
                os.add_dll_directory(path)
                os.environ["PATH"] = path + os.pathsep + os.environ["PATH"]


def main():
    ap = argparse.ArgumentParser()
    here = os.path.dirname(os.path.abspath(__file__))
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--find", type=int, default=FIND)
    ap.add_argument("--threads", type=int, default=0)
    ap.add_argument("--device", default="auto", choices=("auto", "cuda", "cpu"))
    ap.add_argument("--data", default=os.path.join(here, "data"))
    ap.add_argument("--model", default="")
    ap.add_argument("--name", default="")
    a = ap.parse_args()
    gpu_files()
    try:
        try:
            server = take_port(a.port)
        except OSError as exc:
            print("포트 %d 을 쓸 수 없습니다. 이미 켜져 있는 것 같습니다: %s" % (a.port, exc), flush=True)
            return BUSY_PORT
        serve(Box(a), server, a.find)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
