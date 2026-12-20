import os
import sys

# PyInstaller 단일 실행 파일 빌드 시 Playwright의 자체 브라우저 다운로드 시도를 차단
os.environ['PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD'] = '1'

import datetime
import json
import re
import shutil
import socket
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from tkinter import filedialog, messagebox
import customtkinter as ctk
from playwright.sync_api import sync_playwright

ctk.set_appearance_mode('Dark')
ctk.set_default_color_theme('blue')

CRM = 'https://cloudresourcemanager.googleapis.com/v3/'
SU = 'https://serviceusage.googleapis.com/v1/'
AK = 'https://apikeys.googleapis.com/v2/'
RETRY_CODES = (403, 404, 429, 500, 502, 503)
TOKEN_RE = re.compile(r'"access_token"\s*:\s*"(ya29\.[A-Za-z0-9._-]+)"')
CID_RE = re.compile(r'\d+-[a-z0-9]+\.apps\.googleusercontent\.com')
SEC_RE = re.compile(r'GOCSPX-[A-Za-z0-9_-]+')

PLAYGROUND_URL = (
    'https://developers.google.com/oauthplayground/#step1'
    '&scopes=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fcloud-platform'
    '&url=https%3A%2F%2Fcloudresourcemanager.googleapis.com%2Fv3%2Fprojects'
    '&content_type=application%2Fjson&http_method=GET'
    '&useDefaultOauthCred=unchecked&oauthEndpointSelect=Google'
    '&oauthAuthEndpointValue=https%3A%2F%2Faccounts.google.com%2Fo%2Foauth2%2Fv2%2Fauth'
    '&oauthTokenEndpointValue=https%3A%2F%2Foauth2.googleapis.com%2Ftoken'
    '&includeCredentials=unchecked&accessTokenType=bearer'
    '&autoRefreshToken=unchecked&accessType=offline&forceAprovalPrompt=checked&response_type=code'
)


# ---------------------------------------------------------------------- TV(PlexKM 쉴드)로 직접 보내기
TV_DISCOVERY_PORT = 8737
TV_HTTP_PORTS = (8738, 8739, 8748)


def local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return ''


def _tv_http(ip, port, path, body=None, timeout=4):
    """-> (http_code or 0, dict). 연결 실패는 (0, {'msg': ...})."""
    url = f'http://{ip}:{port}{path}'
    data = json.dumps(body).encode('utf-8') if body is not None else None
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode('utf-8') or '{}')
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode('utf-8') or '{}')
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {'msg': str(e)}


def _discover_udp(timeout=1.5):
    """A안: UDP 브로드캐스트. 같은 네트워크의 PlexKM 응답 (ip, port) 또는 None."""
    targets = ['255.255.255.255']
    lip = local_ip()
    if lip.count('.') == 3:
        targets.append(lip.rsplit('.', 1)[0] + '.255')
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(0.4)
        end = time.time() + timeout
        for t in targets:
            try:
                sock.sendto(b'PLEXKM_DISCOVER', (t, TV_DISCOVERY_PORT))
            except Exception:
                pass
        while time.time() < end:
            try:
                data, addr = sock.recvfrom(512)
            except socket.timeout:
                continue
            except Exception:
                break
            try:
                info = json.loads(data.decode('utf-8'))
            except Exception:
                continue
            if info.get('name') == 'PlexKM' and info.get('port'):
                return addr[0], int(info['port'])
    finally:
        sock.close()
    return None


def _discover_http_scan():
    """B안: 내 /24 대역의 8738/8739/8748을 짧은 타임아웃으로 스캔 (GET /pkm-hello)."""
    lip = local_ip()
    if lip.count('.') != 3:
        return None
    prefix = lip.rsplit('.', 1)[0]

    def probe(args):
        ip, port, to = args
        code, info = _tv_http(ip, port, '/pkm-hello', timeout=to)
        return (ip, port) if code == 200 and info.get('app') == 'PlexKM' else None

    for to in (0.7, 1.5):  # 한 번 놓쳐도 느슨한 타임아웃으로 한 번 더
        jobs = [(f'{prefix}.{n}', p, to) for n in range(1, 255) for p in TV_HTTP_PORTS if f'{prefix}.{n}' != lip]
        with ThreadPoolExecutor(max_workers=48) as ex:
            for found in ex.map(probe, jobs):
                if found:
                    return found
    return None


def find_tv(log=None):
    """UDP 먼저, 안 되면 HTTP 스캔. (ip, port) 또는 None."""
    log = log or (lambda m: None)
    log('Kodi 찾는 중 (UDP)...')
    found = _discover_udp()
    if not found:
        log('UDP 응답 없음 → 같은 대역을 직접 확인하는 중...')
        found = _discover_http_scan()
    return found


def parse_tv_address(text):
    """TV 화면의 주소(192.168.0.111:8738/abc123, http:// 있어도 됨) -> (ip, port) 또는 None."""
    m = re.match(r'^\s*(?:https?://)?(\d{1,3}(?:\.\d{1,3}){3})(?::(\d+))?', text or '')
    if not m:
        return None
    return m.group(1), int(m.group(2) or TV_HTTP_PORTS[0])


def send_to_tv(ip, port, pin, keys, email=''):
    """POST /pkm-pin -> (ok, message, http_code)."""
    body = {'pin': pin, 'api_key': keys.get('api_key', ''),
            'client_id': keys.get('client_id', ''), 'client_secret': keys.get('client_secret', ''),
            'email': email or ''}
    code, info = _tv_http(ip, port, '/pkm-pin', body, timeout=30)
    if code == 0:
        return False, '연결하지 못했습니다: ' + str(info.get('msg', ''))[:120], 0
    return bool(info.get('ok')), info.get('msg') or f'Kodi 응답 오류 ({code})', code


def tv_status(ip, port, pin):
    code, info = _tv_http(ip, port, '/pkm-status?pin=' + pin, timeout=5)
    return code, info


def get_app_dir():
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def exact(text):
    # "Create"가 "Create credentials" 등 여러 버튼에 매칭되어 strict mode 오류가 나는 것을 방지
    return re.compile(r'^\s*' + text + r'\s*$', re.I)


class _Aborted(BaseException):
    """[중단하고 처음부터] 로 멈춘 실행을 즉시 끝내기 위한 신호 (except Exception 에 잡히지 않음)."""


TWO_SV_URL = 'https://myaccount.google.com/signinoptions/two-step-verification'
_RUN_GEN = [0]  # 현재 유효한 실행 번호. 바뀌면 이전 실행 스레드는 다음 확인 지점에서 바로 끝난다.


def _abort_check():
    g = getattr(threading.current_thread(), '_kgen', None)
    if g is not None and g != _RUN_GEN[0]:
        raise _Aborted()


class ApiError(RuntimeError):
    def __init__(self, code, body):
        super().__init__(f'API HTTP {code}: {body[:400]}')
        self.code = code
        self.body = body


APP_NAME = 'Kodi Youtube 애드온용 API 키 자동생성기'
APP_VERSION = '0.11'
LOG_FILENAME = 'kodiyoutube_debug.log'


class KodiYouTubeKeyGenApp(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.title(f'{APP_NAME} v{APP_VERSION} - Created by KM')
        self.geometry('680x930')
        self.resizable(False, False)
        self.generated_data = None
        self.is_running = False
        self._gen = 0
        self._muted = False
        self.log_file_path = os.path.join(get_app_dir(), LOG_FILENAME)
        self.last_project_path = os.path.join(get_app_dir(), 'last_project.txt')
        self.settings_path = os.path.join(get_app_dir(), 'settings.json')
        self.settings = self._load_settings()
        self.account_email = ''
        self.hide_browser = True
        self._browser_visible = True
        self.token = None
        self.token_time = 0
        self.project_window = None
        self._init_log_file()
        self._build_ui()

    # ------------------------------------------------------------------ 로그
    def _init_log_file(self):
        try:
            with open(self.log_file_path, 'a', encoding='utf-8') as f:
                f.write('\n' + '=' * 60 + '\n')
                f.write(f'Session Started: {datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}\n')
                f.write('=' * 60 + '\n')
        except Exception:
            pass

    def _write_file_log(self, text):
        try:
            ts = datetime.datetime.now().strftime('%H:%M:%S.%f')[:-3]
            with open(self.log_file_path, 'a', encoding='utf-8') as f:
                f.write(f'[{ts}] {text}\n')
        except Exception:
            pass

    STEP_ETA = (('반영되기를', '보통 1~3분'), ('동의 화면 생성', '보통 15초 안팎'), ('Branding', '보통 1분 안팎'), ('마무리', '보통 30초 안팎'),
                ('6/6', '보통 2~3분'), ('활성화', '보통 10~30초'), ('프로젝트 생성', '보통 10~20초'),
                ('인증', '로그인 포함 1~2분'), ('브라우저 실행', '보통 몇 초'))

    @staticmethod
    def _fmt_sec(sec):
        sec = int(sec)
        return f'{sec // 60}분 {sec % 60:02d}초' if sec >= 60 else f'{sec}초'

    def _track_step(self, message):
        """'...'로 끝나는 단계 로그를 진행 중 단계로 기억하고, 앞 단계가 오래 걸렸으면 소요 시간을 남긴다."""
        now = time.time()
        prev = self._step
        msg = message.strip()
        if prev and now - prev[1] >= 10 and not msg.startswith('[복사됨]'):
            self._write_file_log(f'   · 소요 {self._fmt_sec(now - prev[1])}')
            self._append_box(f'     · 소요 {self._fmt_sec(now - prev[1])}')
        if msg.endswith('...') and not msg.startswith('[복사됨]'):
            eta = next((e for k, e in self.STEP_ETA if k in msg), '')
            name = re.sub(r'\s*\([^)]*\)', '', msg.lstrip('- ').rstrip('.')).strip()  # 괄호 안 안내는 뒤에 따로 표시
            name = re.sub(r'^\d/6\.\s*', '', name)
            if len(name) > 44:  # R729: 34자에서 문장 중간이 잘렸음 -> 44자, 단어 경계에서 자름
                cut = name[:44]
                sp = cut.rfind(' ')
                name = (cut[:sp] if sp > 24 else cut).rstrip(' ,.·') + '…'
            self._step = (name, now, eta)
        elif prev and now - prev[1] >= 10:
            self._step = None

    def _append_box(self, line):
        def _a():
            self.log_box.configure(state='normal')
            self.log_box.insert('end', line + '\n')
            self.log_box.see('end')
            self.log_box.configure(state='disabled')
        self.after(0, _a)

    def _tick_step(self):
        try:
            if self.is_running and self._step:
                name, t0, eta = self._step
                txt = f'{name}  ·  {self._fmt_sec(time.time() - t0)} 경과' + (f'  ·  {eta}' if eta else '')
                self.step_lbl.configure(text=txt)
            else:
                self.step_lbl.configure(text='')
                if not self.is_running:
                    self._step = None
        except Exception:
            pass
        self.after(1000, self._tick_step)

    def log(self, message, force=False):
        _abort_check()
        if not self._muted or force:
            try:
                self._track_step(message)
            except Exception:
                pass
        self._write_file_log(message)
        if self._muted and not force:
            return

        def _append():
            self.log_box.configure(state='normal')
            self.log_box.insert('end', message + '\n')
            self.log_box.see('end')
            self.log_box.configure(state='disabled')
        self.after(0, _append)

    def debug_only_log(self, message):
        self._write_file_log('[DEBUG] ' + message)

    def set_progress(self, value):
        _abort_check()
        self.after(0, lambda: self.progress_bar.set(value))

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        header_frame = ctk.CTkFrame(self, fg_color='transparent')
        header_frame.pack(fill='x', padx=20, pady=(18, 8))
        ctk.CTkLabel(header_frame, text=f'{APP_NAME}  (Version : {APP_VERSION})',
                     font=ctk.CTkFont(size=18, weight='bold')).pack(anchor='w')
        ctk.CTkLabel(header_frame, text='Google Cloud API 설정 + OAuth 프로덕션 게시 자동화',
                     font=ctk.CTkFont(size=12), text_color='#A0A0A0').pack(anchor='w', pady=(2, 0))

        option_frame = ctk.CTkFrame(self)
        option_frame.pack(fill='x', padx=20, pady=(4, 0))
        ctk.CTkLabel(option_frame, text='구글 계정:', width=95, anchor='w',
                     font=ctk.CTkFont(size=12, weight='bold')).grid(row=0, column=0, padx=(12, 5), pady=(10, 4))
        self.email_entry = ctk.CTkEntry(option_frame, width=500,
                                        placeholder_text='xxxx@gmail.com  (아이디만 입력하면 @gmail.com 자동 완성)')
        self.email_entry.grid(row=0, column=1, padx=(5, 12), pady=(10, 0), sticky='w')
        if self.settings.get('email'):
            self.email_entry.insert(0, self.settings['email'])
        self.email_hint = ctk.CTkLabel(option_frame, text='', anchor='w', height=16,
                                       font=ctk.CTkFont(size=11), text_color='#7FA7D9')
        self.email_hint.grid(row=1, column=1, padx=(8, 12), pady=(0, 2), sticky='w')
        self.email_entry.bind('<KeyRelease>', self._on_email_key)
        self.email_entry.bind('<Tab>', self._complete_email)
        self.email_entry.bind('<Return>', self._complete_email)
        self.email_entry.bind('<FocusOut>', lambda e: self._complete_email())
        self.hide_var = ctk.BooleanVar(value=self.settings.get('hide_browser', True))
        ctk.CTkCheckBox(option_frame, text='브라우저 숨기기 (로그인이 필요할 때만 표시)',
                        variable=self.hide_var).grid(row=2, column=1, padx=(5, 12), pady=(4, 4), sticky='w')
        ctk.CTkLabel(option_frame, text='※ 브라우저가 열리면 구글 비밀번호를 입력하세요.\n※ 2단계 인증 화면이 나오면 파란 [2단계 인증 사용 설정]을 누르세요 (OTP 앱 없어도 됨).\n※ 로그인 확인(휴대폰 알림 [예] 또는 인증 앱 6자리 코드) 뒤에는 모두 자동입니다. 가만히 기다리세요.',
                     justify='left', anchor='w', font=ctk.CTkFont(size=12, weight='bold'), text_color='#FFB74D').grid(row=3, column=0, columnspan=2, padx=14, pady=(12, 14), sticky='w')

        control_frame = ctk.CTkFrame(self)
        control_frame.pack(fill='x', padx=20, pady=10)

        btn_row = ctk.CTkFrame(control_frame, fg_color='transparent')
        btn_row.pack(fill='x', padx=15, pady=(12, 8))
        self.start_btn = ctk.CTkButton(btn_row, text='발급 시작',
                                       font=ctk.CTkFont(size=14, weight='bold'), height=40,
                                       command=self.start_process)
        self.start_btn.pack(side='left', fill='x', expand=True)
        self.reset_btn = ctk.CTkButton(btn_row, text='계정 변경 / 다시 시작', width=150, height=40,
                                       fg_color='#8D6E63', hover_color='#6D4C41',
                                       command=self.reset_account)
        self.reset_btn.pack(side='left', padx=(8, 0))
        self.manage_btn = ctk.CTkButton(btn_row, text='프로젝트 관리', width=120, height=40,
                                        fg_color='#455A64', hover_color='#37474F',
                                        command=self.open_project_manager)
        self.manage_btn.pack(side='left', padx=(8, 0))

        last = self._read_last_project()
        self.reuse_var = ctk.BooleanVar(value=bool(last))
        self.reuse_chk = ctk.CTkCheckBox(
            control_frame,
            text=f'마지막 프로젝트 재사용 ({last})' if last else '마지막 프로젝트 재사용 (없음)',
            variable=self.reuse_var, state='normal' if last else 'disabled')
        self.reuse_chk.pack(anchor='w', padx=15, pady=(0, 0))
        ctk.CTkLabel(control_frame, text='체크하면 새 프로젝트를 만들지 않고 이 프로젝트로 키를 다시 받습니다 '
                                         '(프로젝트가 계속 늘어나지 않게)',
                     font=ctk.CTkFont(size=11), text_color='#909090', anchor='w', justify='left',
                     wraplength=600).pack(anchor='w', padx=(43, 15), pady=(0, 8))

        self.progress_bar = ctk.CTkProgressBar(control_frame, height=10)
        self.progress_bar.pack(fill='x', padx=15, pady=(0, 4))
        self.step_lbl = ctk.CTkLabel(control_frame, text='', anchor='w', justify='left', wraplength=600,
                                     font=ctk.CTkFont(size=12), text_color='#FFD54F')
        self.step_lbl.pack(fill='x', padx=15, pady=(0, 8))
        self._step = None
        self.after(1000, self._tick_step)
        self.progress_bar.set(0)

        log_head = ctk.CTkFrame(self, fg_color='transparent')
        log_head.pack(fill='x', padx=20, pady=(4, 2))
        ctk.CTkLabel(log_head, text=f'진행 로그 ({LOG_FILENAME} 에 저장)',
                     font=ctk.CTkFont(size=12, weight='bold')).pack(side='left', padx=(2, 0))
        ctk.CTkButton(log_head, text='로그 복사', width=80, height=24,
                      command=self._copy_log).pack(side='right')
        self.log_box = ctk.CTkTextbox(self, height=130, font=ctk.CTkFont(family='Consolas', size=12))
        self.log_box.pack(fill='x', padx=20, pady=(0, 10))
        self.log_box.configure(state='disabled')

        result_frame = ctk.CTkFrame(self)
        result_frame.pack(fill='x', padx=20, pady=(0, 12))
        self.api_key_entry = self._create_result_row(result_frame, 'API Key:', 0)
        self.client_id_entry = self._create_result_row(result_frame, 'Client ID:', 1)
        self.client_secret_entry = self._create_result_row(result_frame, 'Client Secret:', 2)

        self.tv_btn = ctk.CTkButton(self, text='Kodi로 보내기',
                                    font=ctk.CTkFont(size=22, weight='bold'), height=64,
                                    fg_color='#E5B400', hover_color='#B58F00', text_color='#111111',
                                    text_color_disabled='#6B5A1E', state='disabled', command=self.open_tv_send)
        self.tv_btn.pack(fill='x', padx=20, pady=(4, 8))
        self._btn(self.tv_btn, False)

        ctk.CTkLabel(self, text='Kodi에서 PlexKM 설정 → YouTube → "YouTube API 키 받기"를 실행하면 나오는 4자리 코드를 입력하면 Kodi로 키가 전송됩니다.',
                     wraplength=620, justify='center', font=ctk.CTkFont(size=12), text_color='#A0A0A0').pack(pady=(0, 15))

    def _create_result_row(self, parent, label_text, row_idx):
        ctk.CTkLabel(parent, text=label_text, width=95, anchor='w',
                     font=ctk.CTkFont(size=12, weight='bold')).grid(row=row_idx, column=0, padx=(12, 5), pady=6)
        entry = ctk.CTkEntry(parent, width=440, font=ctk.CTkFont(family='Consolas', size=11))
        entry.grid(row=row_idx, column=1, padx=5, pady=6)
        entry.configure(state='readonly')
        ctk.CTkButton(parent, text='복사', width=55, height=26,
                      command=lambda e=entry: self._copy_to_clipboard(e)).grid(
            row=row_idx, column=2, padx=(5, 12), pady=6)
        return entry

    def _profile_root(self):
        return os.path.join(os.environ.get('LOCALAPPDATA', get_app_dir()), 'KodiYTKeyGen_Profile')

    def _profile_base(self):
        """v0.8 (R704): 계정마다 따로 쓰는 브라우저 프로필.  하나를 같이 쓰면 예전에
        로그인한 다른 계정이 남아 있어 2단계 인증 화면 등이 그 계정으로 열렸다."""
        email = (getattr(self, 'account_email', '') or '').strip().lower()
        if not email:
            return self._profile_root()
        slug = re.sub(r'[^a-z0-9]+', '_', email).strip('_')[:60]
        return self._profile_root() + '_' + slug

    def _all_profile_dirs(self):
        root = self._profile_root()
        parent, name = os.path.dirname(root), os.path.basename(root)
        try:
            return [os.path.join(parent, d) for d in os.listdir(parent)
                    if d.startswith(name) and os.path.isdir(os.path.join(parent, d))]
        except Exception:
            return []

    def reset_account(self):
        """계정을 바꿀 때: 저장된 로그인(브라우저 프로필)·토큰·마지막 프로젝트·입력값을 모두 지우고 처음 상태로."""
        if self.is_running:
            if not messagebox.askyesno(
                    '중단하고 처음부터',
                    '진행 중인 작업을 중단하고 처음 상태로 되돌립니다.\n'
                    '(저장된 구글 로그인 정보도 지워집니다. 이미 만든 구글 프로젝트는 지워지지 않습니다.)\n\n'
                    '계속할까요?'):
                return
            # 즉시 화면을 처음 상태로 돌리고, 브라우저 종료·로그인 정보 삭제는 뒤에서 처리 (기다리지 않음)
            self._gen += 1
            _RUN_GEN[0] = self._gen  # 이전 실행 스레드는 다음 확인 지점에서 스스로 브라우저를 닫고 끝남
            self.is_running = False
            self._set_busy(False)
            self._do_reset(delete_now=False)
            self._muted = True  # 멈추는 중인 이전 작업의 로그가 화면에 섞이지 않게
            self._clean_thread = threading.Thread(target=self._abort_and_clean, daemon=True)
            self._clean_thread.start()
            return
        if not messagebox.askyesno(
                '계정 변경 / 다시 시작',
                '현재 저장된 Google 로그인 정보와 결과값을 지우고 처음 상태로 되돌립니다.\n\n'
                '- 브라우저 로그인 정보 삭제 (다음 실행 때 다시 로그인)\n'
                '- 마지막 프로젝트 기록 / 화면의 결과값 초기화\n'
                '- 이미 만든 구글 프로젝트와 api_keys.json 파일은 지워지지 않습니다\n\n'
                '계속할까요?'):
            return
        self._do_reset()

    def _abort_running(self):
        """자동화용 브라우저(Chrome/Edge)를 강제로 닫아 진행 중인 작업을 중단시킨다."""
        try:
            import subprocess
            ps = ("Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*KodiYTKeyGen_Profile*' } "
                  "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
            subprocess.run(['powershell', '-NoProfile', '-Command', ps], timeout=20,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except Exception as e:
            self.debug_only_log('abort error: ' + str(e))

    def _abort_and_clean(self):
        self._abort_running()
        time.sleep(0.5)
        failed = []
        for _ in range(3):
            failed = []
            for path in self._all_profile_dirs():
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)
                    if os.path.isdir(path):
                        failed.append(path)
            if not failed:
                break
            time.sleep(1)
        if failed:
            self.after(0, lambda: self.log('   - 일부 로그인 정보를 삭제하지 못했습니다: ' + '; '.join(failed), force=True))

    def _do_reset(self, delete_now=True):
        failed = []
        for path in (self._all_profile_dirs() if delete_now else ()):
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
                if os.path.isdir(path):
                    failed.append(path)
        try:
            if os.path.exists(self.last_project_path):
                os.remove(self.last_project_path)
        except Exception:
            pass
        self.token, self.token_time, self.account_email = None, 0, ''
        self.generated_data = None
        self.settings.pop('email', None)
        self._save_settings()

        self.email_entry.delete(0, 'end')
        self.email_hint.configure(text='')
        for entry in (self.api_key_entry, self.client_id_entry, self.client_secret_entry):
            entry.configure(state='normal')
            entry.delete(0, 'end')
            entry.configure(state='readonly')
        self._btn(self.tv_btn, False)
        self.progress_bar.set(0)
        self.log_box.configure(state='normal')
        self.log_box.delete('1.0', 'end')
        self.log_box.configure(state='disabled')
        self._refresh_reuse_checkbox()
        self.log('[초기화] 처음 상태로 되돌렸습니다. 새 구글 계정을 입력하고 [발급 시작]을 누르세요.', force=True)
        if failed:
            self.log('   - 일부 로그인 정보를 삭제하지 못했습니다 (브라우저가 열려 있는지 확인): ' + '; '.join(failed))
        self.email_entry.focus_set()

    def _copy_log(self):
        text = self.log_box.get('1.0', 'end').strip()
        if text:
            self.clipboard_clear()
            self.clipboard_append(text)
            self._write_file_log('[로그 복사됨]')
            self.email_hint.configure(text='진행 로그를 클립보드에 복사했습니다.')

    def _email_suggestion(self, typed):
        typed = typed.strip()
        if not typed or '@' in typed:
            return ''
        saved = (self.settings.get('email') or '').strip()
        if saved and saved.lower().startswith(typed.lower()):
            return saved
        return typed + '@gmail.com'

    def _on_email_key(self, event=None):
        sug = self._email_suggestion(self.email_entry.get())
        self.email_hint.configure(text=f'→ {sug}   (Tab / Enter 로 완성)' if sug else '')

    def _complete_email(self, event=None):
        sug = self._email_suggestion(self.email_entry.get())
        if sug:
            self.email_entry.delete(0, 'end')
            self.email_entry.insert(0, sug)
        self.email_hint.configure(text='')
        return 'break' if event is not None and getattr(event, 'keysym', '') == 'Tab' else None

    def _copy_to_clipboard(self, entry):
        val = entry.get().strip()
        if val:
            self.clipboard_clear()
            self.clipboard_append(val)
            self.log('[복사됨] ' + val[:18] + '...')

    def _load_settings(self):
        try:
            with open(self.settings_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def _save_settings(self):
        try:
            with open(self.settings_path, 'w', encoding='utf-8') as f:
                json.dump(self.settings, f, indent=2)
        except Exception:
            pass

    def _read_last_project(self):
        try:
            with open(self.last_project_path, 'r', encoding='utf-8') as f:
                return f.read().strip()
        except Exception:
            return ''

    def _read_options(self):
        self._complete_email()
        email = self.email_entry.get().strip()
        if email and not re.fullmatch(r'[\w.+-]+@[\w-]+(\.[\w-]+)+', email):
            messagebox.showwarning('이메일', '이메일 형식이 올바르지 않습니다.')
            return False
        if email.lower() != self.account_email:
            self.token = None  # 계정이 바뀌면 캐시 토큰 폐기
        self.account_email = email.lower()
        self.hide_browser = bool(self.hide_var.get())
        self.settings.update({'email': email, 'hide_browser': self.hide_browser})
        self._save_settings()
        return True

    def _token_valid(self):
        return bool(self.token) and time.time() - self.token_time < 50 * 60

    @staticmethod
    def _btn(btn, enabled, fg='#1F6AA5', hover='#144870', text=None, text_color='#FFFFFF'):
        """활성/비활성이 한눈에 구분되도록: 비활성은 어두운 회색 바탕 + 흐린 글씨, 활성은 원래 색 + 선명한 글씨."""
        kw = {}
        if text is not None:
            kw['text'] = text
        if enabled:
            btn.configure(state='normal', fg_color=fg, hover_color=hover, text_color=text_color, **kw)
        else:
            btn.configure(state='disabled', fg_color='#2E2E2E', hover_color='#2E2E2E',
                          text_color_disabled='#707070', **kw)

    def _set_busy(self, busy, text='자동화 진행 중...'):
        def _apply():
            if busy:
                self._btn(self.start_btn, False, text=text)
                self._btn(self.manage_btn, False)
                self.reset_btn.configure(state='normal', text='중단하고 처음부터', fg_color='#D32F2F', hover_color='#B71C1C',
                                          text_color='#FFFFFF', font=ctk.CTkFont(size=13, weight='bold'))
            else:
                self._btn(self.start_btn, True, '#1F6AA5', '#144870', text='발급 시작')
                self._btn(self.manage_btn, True, '#455A64', '#37474F')
                self.reset_btn.configure(state='normal', text='계정 변경 / 다시 시작', fg_color='#8D6E63', hover_color='#6D4C41',
                                          text_color='#FFFFFF', font=ctk.CTkFont(size=13))
                self._refresh_reuse_checkbox()
        if threading.current_thread() is threading.main_thread():
            _apply()
        else:
            self.after(0, _apply)

    def _refresh_reuse_checkbox(self):
        last = self._read_last_project()
        if last:
            self.reuse_chk.configure(text=f'마지막 프로젝트 재사용 ({last})', state='normal')
        else:
            self.reuse_var.set(False)
            self.reuse_chk.configure(text='마지막 프로젝트 재사용 (없음)', state='disabled')

    def start_process(self):
        t = getattr(self, '_clean_thread', None)
        if t is not None and t.is_alive():  # 중단 후 정리(브라우저 종료·로그인 정보 삭제)가 끝나면 바로 시작
            self._btn(self.start_btn, False, text='정리 중...')
            self.after(300, self.start_process)
            return
        if self.is_running or not self._read_options():
            if not self.is_running:
                self._btn(self.start_btn, True, '#1F6AA5', '#144870', text='발급 시작')
            return
        self._2sv_done = False
        self.is_running = True
        self._gen += 1
        _RUN_GEN[0] = self._gen
        self._muted = False
        self._set_busy(True)
        self._btn(self.tv_btn, False)
        self.set_progress(0.05)
        self.log('[주의] 브라우저가 열리면 구글 비밀번호만 입력하고(휴대폰 알림 [예] 또는 인증 앱 6자리 코드) 가만히 기다려 주세요. '
                 '나머지는 모두 자동으로 진행됩니다. 중간에 브라우저 화면을 누르거나 창을 닫으면 자동 진행이 멈출 수 있습니다.', force=True)
        reuse = self.reuse_var.get() and bool(self._read_last_project())
        threading.Thread(target=self._run_automation, args=(reuse,), daemon=True).start()

    # ------------------------------------------------------------------ REST
    def _request(self, method, url, token, body=None, quota_project=None):
        self.debug_only_log(f'REST {method} {url}' + (f' [quota={quota_project}]' if quota_project else ''))
        headers = {'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}
        if quota_project:
            headers['x-goog-user-project'] = quota_project
        data = json.dumps(body).encode('utf-8') if body is not None else None
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode('utf-8')
                self.debug_only_log(f'REST Response ({resp.status}): {raw[:350]}')
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            err_body = e.read().decode('utf-8', errors='ignore')
            self.debug_only_log(f'REST HTTPError {e.code}: {err_body}')
            raise ApiError(e.code, err_body)

    def _gcp_call(self, method, url, token, body=None, project=None, retries=10):
        """일시적 오류(새 프로젝트 전파 지연)는 재시도,
        OAuth Playground 프로젝트 쪽 SERVICE_DISABLED면 새 프로젝트를 quota project로 지정해 재시도."""
        quota_project = None
        for i in range(retries):
            try:
                return self._request(method, url, token, body, quota_project)
            except ApiError as e:
                if e.code == 401:
                    raise RuntimeError('인증 토큰이 만료되었거나 잘못되었습니다. 다시 실행해 주세요.') from e
                disabled = 'SERVICE_DISABLED' in e.body or 'has not been used in project' in e.body
                if project and not quota_project and disabled:
                    self.debug_only_log('SERVICE_DISABLED → retry with x-goog-user-project')
                    quota_project = project
                    continue
                if e.code in RETRY_CODES and i < retries - 1:
                    self.log(f'   ... HTTP {e.code}, 재시도 중 ({i + 1}/{retries - 1})')
                    time.sleep(min(3 * (i + 1), 15))
                    continue
                raise

    @staticmethod
    def _is_terms_error(e):
        return isinstance(e, ApiError) and 'terms of service' in (e.body or '').lower()

    def _accept_cloud_terms(self, page):
        """새 계정이 Google Cloud 약관에 동의하지 않아 API 호출이 400으로 막힌 경우, 약관 페이지에서 자동 동의 (best-effort)."""
        self.log('   - Google Cloud 약관 자동 동의 중...')  # R729: 짧게 (진행 표시줄 아래에서 잘렸음)
        btn_names = [r'agree and continue', r'agree', r'accept', r'동의 및 계속', r'동의', r'계속', r'continue']
        for url in ('https://console.developers.google.com/terms/cloud',
                    'https://console.cloud.google.com/?hl=en'):
            try:
                page.goto(url)
                time.sleep(5)
                self._dismiss_banners(page)
                self._dump_page_controls(page, 'Terms page')
                boxes = page.get_by_role('checkbox')
                for i in range(min(boxes.count(), 6)):
                    try:
                        cb = boxes.nth(i)
                        if not cb.is_checked():
                            cb.check(force=True)
                            time.sleep(0.3)
                    except Exception as e:
                        self.debug_only_log(f'Terms checkbox failed: {str(e)[:100]}')
                for pat in btn_names:
                    if self._click_button(page, re.compile(r'^\s*' + pat + r'\s*$', re.I), f'Terms: {pat}', 3, required=False):
                        time.sleep(3)
                        break
                self.debug_only_log('Terms page text: ' + self._page_text(page)[:600])
            except Exception as e:
                self.debug_only_log(f'Terms accept error ({url}): {str(e)[:150]}')

    def _call_with_terms(self, page, fn):
        """fn()이 '약관 동의 필요' 오류면 자동 동의 → 재시도 → 안 되면 브라우저를 띄워 직접 동의하게 하고 최대 3분 대기."""
        try:
            return fn()
        except ApiError as e:
            if not self._is_terms_error(e):
                raise
        self._accept_cloud_terms(page)
        time.sleep(3)
        try:
            return fn()
        except ApiError as e:
            if not self._is_terms_error(e):
                raise
        self._set_browser_visible(page, True)
        try:
            page.goto('https://console.developers.google.com/terms/cloud')
        except Exception:
            pass
        self.log('   - [입력 필요] 브라우저에서 Google Cloud 약관에 동의해 주세요. 동의하면 자동으로 이어갑니다 (최대 3분).')
        end = time.time() + 180
        while time.time() < end:
            time.sleep(8)
            try:
                r = fn()
                self._set_browser_visible(page, False)
                return r
            except ApiError as e:
                if not self._is_terms_error(e):
                    raise
        raise RuntimeError('Google Cloud 약관 동의가 확인되지 않았습니다. https://console.cloud.google.com 에서 '
                           '약관에 동의한 뒤 다시 실행해 주세요.')

    def _wait_operation(self, base, op, token, project=None, timeout=180):
        if not op:
            return op
        start = time.time()
        while not op.get('done'):
            if time.time() - start > timeout:
                raise TimeoutError('작업 대기 시간 초과: ' + op.get('name', ''))
            time.sleep(2)
            op = self._gcp_call('GET', base + op['name'], token, project=project)
        if 'error' in op:
            raise RuntimeError('작업 실패: ' + json.dumps(op['error'], ensure_ascii=False))
        return op

    # ------------------------------------------------------------------ 브라우저 헬퍼
    def _launch_browser(self, p, user_data_dir):
        args = ['--disable-blink-features=AutomationControlled', '--window-size=1220,860',
                # 화면 밖/뒤에 있어도 렌더링·타이머가 느려지지 않도록
                '--disable-background-timer-throttling',
                '--disable-backgrounding-occluded-windows',
                '--disable-renderer-backgrounding',
                '--no-first-run', '--no-default-browser-check']
        if self.hide_browser:
            args.append('--window-position=-32000,-32000')  # 화면 밖에 띄움 (headless는 Google이 차단)
        for ch in ['chrome', 'msedge']:
            self._prep_profile(user_data_dir + '_' + ch)
            try:
                self.log(f'   - 브라우저 실행 시도: {ch}...')
                ctx = p.chromium.launch_persistent_context(
                    user_data_dir=user_data_dir + '_' + ch, channel=ch, headless=False,
                    chromium_sandbox=True,  # --no-sandbox 경고 제거 (Google 로그인 차단 위험 감소)
                    args=args,
                    ignore_default_args=['--enable-automation'])
                self._browser_visible = not self.hide_browser
                self.debug_only_log(f'Browser launched successfully: {ch} (hidden={self.hide_browser})')
                return ctx
            except Exception as e:
                self.debug_only_log(f'Browser launch failed ({ch}): {e}')
        raise RuntimeError('Chrome 또는 Edge 브라우저를 찾을 수 없습니다. 둘 중 하나를 설치해 주세요.')

    def _auto_device_approve(self, code, log=None):
        """v0.11: Kodi 로그인 코드를 이 프로그램의 브라우저(이미 구글 로그인된 전용 프로필)로 처리한다.
        코드 입력 → 계속 → 계정 선택(키 만든 계정) → 계속/허용. 끝나면 True. 못 하면 False(수동으로)."""
        say = log or (lambda m: None)
        done_re = re.compile(r'기기가 연결|연결되었습니다|이제 기기로 돌아|You.{0,10}(may|can) now close|device is (now )?connected|앱을 승인|Success', re.I)
        user_data_dir = self._profile_base()
        try:
            with sync_playwright() as p:
                ctx = self._launch_browser(p, user_data_dir)
                try:
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    page.set_default_timeout(15000)
                    self._set_browser_visible(page, True)
                    page.goto('https://www.google.com/device', wait_until='domcontentloaded')
                    state = {}
                    filled = False
                    end = time.time() + 180
                    while time.time() < end:
                        time.sleep(1.2)
                        try:
                            body = page.inner_text('body', timeout=3000)
                        except Exception:
                            body = ''
                        if done_re.search(body or ''):
                            say('허용 완료')
                            return True
                        if self._handle_google_signin(page, state):
                            continue
                        if not filled:
                            box = self._first_visible(page.locator('input[name="code"], input#code, input[type="text"]'))
                            if box is not None:
                                box.fill(code)
                                filled = True
                                say('코드를 넣었습니다')
                                btn = self._first_visible(page.get_by_role('button', name=re.compile(r'^\s*(계속|다음|Continue|Next)\s*$', re.I)))
                                if btn is not None:
                                    btn.click()
                                continue
                        adv = self._first_visible(page.get_by_text(re.compile(r'^\s*(고급|Advanced)\s*$', re.I)))
                        go = self._first_visible(page.get_by_text(re.compile(r'(으\)?로 이동|Go to .*\(unsafe\)', re.I)))
                        if go is not None:      # 내가 만든 앱 '확인하지 않은 앱' 경고
                            go.click()
                            continue
                        if adv is not None and 'unverified' in (page.url + body).lower() or (adv is not None and '확인하지 않은' in body):
                            adv.click()
                            continue
                        btn = self._first_visible(page.get_by_role('button', name=re.compile(r'^\s*(허용|계속|Allow|Continue)\s*$', re.I)))
                        if btn is not None:
                            btn.click()
                            say('허용을 눌렀습니다')
                    return False
                finally:
                    try:
                        ctx.close()
                    except Exception:
                        pass
        except Exception:
            self.debug_only_log('auto device approve:\n' + traceback.format_exc())
            return False

    def _prep_profile(self, profile_dir):
        """R709: 'Chrome에 로그인하시겠습니까?' 말풍선은 브라우저 화면이라 자동으로 누를 수 없음.
        이 프로그램 전용 프로필에서는 브라우저 로그인 자체를 꺼서 아예 안 뜨게 함 (구글 웹 로그인은 그대로 됨)."""
        try:
            path = os.path.join(profile_dir, 'Default', 'Preferences')
            os.makedirs(os.path.dirname(path), exist_ok=True)
            prefs = {}
            if os.path.exists(path):
                with open(path, 'r', encoding='utf-8') as f:
                    prefs = json.load(f)
            signin = prefs.setdefault('signin', {})
            signin['allowed'] = False
            signin['allowed_on_next_startup'] = False
            prefs.setdefault('browser', {})['has_seen_welcome_page'] = True
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(prefs, f)
        except Exception as e:
            self.debug_only_log(f'Profile prefs skipped ({profile_dir}): {e}')

    @staticmethod
    def _first_visible(locator):
        _abort_check()
        try:
            for el in locator.all():
                try:
                    if el.is_visible():
                        return el
                except Exception:
                    pass
        except Exception:
            pass
        return None

    def _find(self, locator, what, timeout=15, required=True):
        """여러 개가 매칭돼도 화면에 보이는 첫 번째 요소를 반환."""
        end = time.time() + timeout
        while True:
            el = self._first_visible(locator)
            if el is not None:
                return el
            if time.time() >= end:
                break
            time.sleep(0.5)
        if required:
            raise RuntimeError(f'화면 요소를 찾지 못함: {what}')
        return None

    def _click_button(self, page, name, what, timeout=15, required=True):
        """button → link → 일반 텍스트 순으로 찾기 (Cloud Console은 버튼처럼 보이는 <a>가 많음)."""
        end = time.time() + timeout
        while True:
            for loc in (page.get_by_role('button', name=name),
                        page.get_by_role('link', name=name),
                        page.get_by_text(name)):
                el = self._first_visible(loc)
                if el is None:
                    continue
                try:
                    if not el.is_enabled():  # aria-disabled 버튼은 활성화될 때까지 대기
                        continue
                    self.debug_only_log(f'Click: {what}')
                    el.click(timeout=4000)
                except Exception as e:
                    self.debug_only_log(f'Click skipped ({what}): {str(e)[:120]}')
                    continue
                time.sleep(1.5)
                return True
            if time.time() >= end:
                break
            # R709: 늦게 뜨는 안내 창(2단계 인증 등)이 버튼을 가리면 클릭이 막힘 -> 매번 닫아 보고 다시 시도
            self._dismiss_banners(page)
            time.sleep(0.5)
        if required:
            raise RuntimeError(f'화면 요소를 찾지 못함 또는 비활성 상태: {what}')
        return False

    def _check_option(self, page, role, name, what, timeout=15):
        """Angular Material의 radio/checkbox는 실제 input이 숨겨져 있어(visually-hidden) is_visible()이 False.
        → 보이는지 따지지 않고 force check, 안 되면 보이는 라벨 텍스트를 클릭."""
        end = time.time() + timeout
        while True:
            loc = page.get_by_role(role, name=name)
            try:
                if loc.count() > 0:
                    el = loc.first
                    el.check(force=True)
                    time.sleep(0.5)
                    if el.is_checked():
                        self.debug_only_log(f'Checked: {what}')
                        return True
            except Exception as e:
                self.debug_only_log(f'check() failed for {what}: {str(e)[:150]}')
            label = self._first_visible(page.get_by_text(name))
            if label is not None:
                label.click()
                time.sleep(0.5)
                try:
                    if loc.count() == 0 or loc.first.is_checked():
                        self.debug_only_log(f'Clicked label: {what}')
                        return True
                except Exception:
                    return True
            if time.time() >= end:
                break
            time.sleep(0.5)
        raise RuntimeError(f'선택하지 못함: {what}')

    def _dismiss_banners(self, page):
        # R708: Google Cloud 2단계 인증(2SV) 안내 창(2026-12-15부터 의무)은 [Remind me later]로 닫고 진행
        # R718: 모달이 떠 있으면 뒤의 'Dismiss'(무료 체험 배너) 클릭이 30초 기다리다 실패했음 ->
        #       모달 버튼을 먼저, 짧은 timeout으로 누르고, 안 되면 JS로 직접 클릭. Enable MFA는 누르지 않음
        #       (보안 설정 페이지로 넘어가 자동 진행이 끊김).
        # R719: 2단계 인증 안내 창 = 이 계정은 2단계 인증이 꺼져 있음 -> 켜게 하고 기다림 (넘어가지 않음)
        if not getattr(self, '_2sv_done', False):
            try:
                if page.get_by_text(re.compile(r'Turn on 2-step verification|2단계 인증.{0,6}(사용|켜)', re.I)).first.is_visible(timeout=500):
                    self._require_2sv(page)
            except _Aborted:
                raise
            except RuntimeError:
                raise
            except Exception:
                pass
        for txt in ('Remind me later', 'OK, got it', 'Dismiss'):
            if txt == 'Remind me later' and not getattr(self, '_2sv_done', False):
                continue
            try:
                el = self._first_visible(page.get_by_role('button', name=exact(txt)))
                if el is not None:
                    el.click(timeout=2000)
                    self.debug_only_log(f'Dismiss clicked: {txt}')
                    time.sleep(0.5)
            except Exception as e:
                self.debug_only_log(f'Dismiss click failed: {txt}: {e}')
        try:
            hit = page.evaluate("""() => {
                const want = %s;
                for (const b of document.querySelectorAll('button, [role="button"], a')) {
                    const t = (b.innerText || b.textContent || '').trim().toLowerCase();
                    if (want.includes(t) && b.offsetParent !== null) { b.click(); return t; }
                }
                return '';
            }""" % ("['remind me later', 'ok, got it']" if getattr(self, '_2sv_done', False) else "['ok, got it']"))
            if hit:
                self.debug_only_log(f'Dismiss JS clicked: {hit}')
                time.sleep(0.5)
        except Exception:
            pass

    def _require_2sv(self, page, check_first=False):
        """R719: Google Cloud가 2단계 인증을 요구하면 같은 브라우저 새 탭에 설정 페이지를 열고,
        사용자가 켤 때까지 기다린 뒤(최대 15분) 콘솔을 새로고침해서 이어서 진행한다.
        R724: 로그인 직후에도 호출(check_first) - 이미 켜져 있으면 조용히 넘어감."""
        on_re = re.compile(r'Turn off 2-Step Verification|2단계 인증 사용 중지|2-Step Verification is on|2단계 인증 사용 중', re.I)
        if getattr(self, '_2sv_done', False):
            return
        tab = None
        try:
            tab = page.context.new_page()
            # v0.8 (R704): 입력한 계정으로 열기 (다른 계정이 로그인돼 있어도)
            em = (getattr(self, 'account_email', '') or '').strip()
            tab.goto(TWO_SV_URL + ('?authuser=' + urllib.parse.quote(em) if em else ''))
        except Exception as e:
            self.debug_only_log(f'2SV tab open failed: {e}')
        if check_first and tab is not None:
            self.log('   - 2단계 인증 확인 중...')
            for _ in range(4):
                time.sleep(1.5)
                try:
                    if on_re.search(tab.evaluate('() => document.body.innerText') or ''):
                        self._2sv_done = True
                        self.log('   - 2단계 인증 사용 중 확인')
                        try:
                            tab.close()
                            page.bring_to_front()
                        except Exception:
                            pass
                        return
                except Exception:
                    pass
        # R728: 무엇을 누르면 되는지 구체적으로 (OTP 앱이 필요하다고 오해함)
        self.log('   - [입력 필요] 브라우저의 2단계 인증 화면 맨 아래 파란 [2단계 인증 사용 설정] 버튼을 누르세요.\n'
                 '      · OTP 앱은 없어도 됩니다. 휴대폰 번호(문자)나 Google 메시지(휴대폰 알림) 중 하나만 있으면 켜집니다.\n'
                 '      · 전화번호가 없으면 [전화번호]에서 먼저 추가하세요. 비밀번호를 다시 물으면 입력하세요.\n'
                 '      · 켜지면 자동으로 이어서 진행합니다 (최대 15분 대기).', force=True)
        self._set_browser_visible(page, True)
        try:
            if tab is not None:
                tab.bring_to_front()
        except Exception:
            pass
        deadline = time.time() + 15 * 60
        done = False
        while time.time() < deadline:
            _abort_check()
            time.sleep(3)
            try:
                if tab is None or tab.is_closed():
                    done = True  # 사용자가 탭을 닫음 = 완료로 보고 콘솔에서 다시 확인
                    break
                if on_re.search(tab.evaluate('() => document.body.innerText') or ''):
                    done = True
                    break
            except Exception:
                pass
        if not done:
            raise RuntimeError('2단계 인증이 켜지지 않아 중단했습니다. 켠 뒤 [발급 시작]을 다시 눌러 주세요.')
        self._2sv_done = True
        self.log('   - 2단계 인증 확인. 이어서 진행합니다.', force=True)
        try:
            if tab is not None and not tab.is_closed():
                tab.close()
        except Exception:
            pass
        try:
            page.bring_to_front()
            page.reload()
            time.sleep(2)
        except Exception:
            pass
        self._set_browser_visible(page, False)

    @staticmethod
    def _page_text(page):
        # 화면 텍스트 + 입력칸 값 (Secret이 input 안에 표시되는 경우 대비)
        return page.evaluate("""() => document.body.innerText + '\\n' +
            Array.from(document.querySelectorAll('input, textarea')).map(e => e.value || '').join('\\n')""")

    def _dump_page_controls(self, page, label):
        try:
            info = page.evaluate("""() => {
                const btns = Array.from(document.querySelectorAll('button, [role="button"]'))
                    .map(el => (el.innerText || el.getAttribute('aria-label') || '').trim())
                    .filter(Boolean).slice(0, 25);
                const inputs = Array.from(document.querySelectorAll('input, mat-select, [role="combobox"]'))
                    .map(el => (el.getAttribute('aria-label') || el.getAttribute('formcontrolname') || el.getAttribute('placeholder') || el.id || '').trim())
                    .filter(Boolean).slice(0, 20);
                return { url: location.href, btns, inputs };
            }""")
            self.debug_only_log(f'Page Dump [{label}]: {json.dumps(info, ensure_ascii=False)}')
        except Exception as e:
            self.debug_only_log(f'Page Dump Error [{label}]: {e}')

    # ------------------------------------------------------------------ 단계별 작업
    def _prepare_playground(self, page):
        """설정 패널의 'Use your own OAuth credentials'가 체크되어 있으면 Client ID가 비어
        Authorize APIs 버튼이 비활성화되고, 열린 설정 패널이 클릭을 가로챔 → 체크 해제 + 패널 닫기 후 클릭."""
        try:
            res = page.evaluate("""() => {
                for (const c of document.querySelectorAll('input[type=checkbox]')) {
                    const t = (c.id || '') + ' ' + ((c.parentElement && c.parentElement.innerText) || '');
                    if (/own OAuth credentials|useDefaultOauthCred/i.test(t)) {
                        if (c.checked) { c.click(); return 'unchecked'; }
                        return 'already unchecked';
                    }
                }
                return 'not found';
            }""")
            self.debug_only_log(f'Own OAuth credentials checkbox: {res}')
        except Exception as e:
            self.debug_only_log(f'Own-cred checkbox handling error: {e}')

        # 설정 패널 닫기
        try:
            for el in page.get_by_text('Close', exact=True).all():
                if el.is_visible():
                    el.click()
                    break
        except Exception:
            pass
        try:
            page.keyboard.press('Escape')
        except Exception:
            pass
        time.sleep(0.5)

        btn = page.locator('#authorizeApisButton')
        for _ in range(20):
            if 'disabled' not in (btn.get_attribute('class') or ''):
                break
            time.sleep(0.5)
        try:
            btn.click(timeout=5000)
            self.debug_only_log('Clicked Authorize APIs')
        except Exception as e:
            self.debug_only_log(f'Authorize click intercepted, using JS click: {str(e)[:200]}')
            try:
                page.evaluate("() => { const b = document.getElementById('authorizeApisButton'); if (b) b.click(); }")
            except Exception:
                pass

    def _set_browser_visible(self, page, visible):
        """숨김 모드에서 로그인 등 사용자 입력이 필요할 때만 브라우저를 화면 안으로 가져옴 (CDP)."""
        if not self.hide_browser or self._browser_visible == visible:
            return
        try:
            cdp = page.context.new_cdp_session(page)
            wid = cdp.send('Browser.getWindowForTarget')['windowId']
            if visible:
                cdp.send('Browser.setWindowBounds', {'windowId': wid, 'bounds': {'windowState': 'normal'}})
                cdp.send('Browser.setWindowBounds', {'windowId': wid, 'bounds': {'left': 80, 'top': 40,
                                                                                  'width': 1220, 'height': 860}})
                page.bring_to_front()
            else:
                # 입력이 끝나면 최소화 (화면 밖 이동은 Windows에서 화면 안으로 되돌려지는 경우가 있음)
                cdp.send('Browser.setWindowBounds', {'windowId': wid, 'bounds': {'windowState': 'minimized'}})
            self._browser_visible = visible
            self.debug_only_log(f'Browser visible={visible}')
        except Exception as e:
            self.debug_only_log(f'Browser show/hide failed: {e}')

    def _log_once(self, state, key, message):
        logged = state.setdefault('logged', set())
        if key not in logged:
            logged.add(key)
            self.log(message)

    def _handle_google_signin(self, page, state):
        """계정 선택 / 이메일 입력은 자동, 비밀번호·2단계 인증은 브라우저를 띄워 사용자 입력 대기.
        True를 반환하면 이번 루프에서 처리할 로그인 화면이었음."""
        url = page.url
        if 'accounts.google.com' not in url:
            return False
        if time.time() - state.get('last', 0) < 3:
            return True
        email = self.account_email

        # 1) 계정 선택 화면
        if 'chooseaccount' in url.lower() or 'accountchooser' in url.lower():
            if email:
                acc = self._first_visible(page.locator(f'[data-identifier="{email}" i]'))
                if acc is not None:
                    acc.click()
                    state['last'] = time.time()
                    self.debug_only_log(f'Auto-selected account {email}')
                    return True
                other = self._first_visible(page.get_by_text(re.compile('다른 계정 사용|Use another account', re.I)))
                if other is not None:
                    other.click()
                    state['last'] = time.time()
                    self.debug_only_log('Account not in list → Use another account')
                    return True
            self._set_browser_visible(page, True)
            self._log_once(state, 'choose', '   - [입력 필요] 브라우저에서 사용할 Google 계정을 선택해 주세요.')
            return True

        # 2) 이메일 입력 화면
        email_input = self._first_visible(page.locator(
            'input[type="email"], input#identifierId, input[name="identifier"], input[autocomplete="username"]'))
        if email_input is not None:
            if email and not (email_input.input_value() or '').strip():
                email_input.fill(email)
                nxt = self._first_visible(page.get_by_role('button', name=re.compile(r'^\s*(다음|Next)\s*$', re.I)))
                if nxt is not None:
                    nxt.click()
                else:
                    email_input.press('Enter')
                state['last'] = time.time()
                self.debug_only_log(f'Auto-filled sign-in email {email}')
                return True
            self._set_browser_visible(page, True)
            self._log_once(state, 'email', '   - [입력 필요] 브라우저에서 Google 로그인을 진행해 주세요.')
            return True

        # 3) 비밀번호 / 2단계 인증 / 보안 확인 → 사용자 몫 (최초 1회)
        if (any(k in url for k in ('challenge', '/pwd', 'signin/v2', 'ServiceLogin', 'speedbump', 'rejected'))
                or self._first_visible(page.locator('input[type="password"]')) is not None):
            self._set_browser_visible(page, True)
            self._log_once(state, 'pwd', '   - [입력 필요] 브라우저에서 비밀번호만 입력해 주세요. 2단계 인증은 휴대폰 알림 [예]를 누르거나 인증 앱의 6자리 코드를 입력하면 됩니다. 그다음은 자동으로 진행되니 브라우저를 누르거나 닫지 말고 기다려 주세요. '
                                         '(최초 1회, 이후에는 로그인 상태가 유지됩니다)\n'
                                         '   - 이메일을 잘못 넣었다면 [중단하고 처음부터] 를 누르세요.')
            return True

        # 4) 그 밖의 로그인 화면(식별 못 한 화면)도 사용자가 볼 수 있게 브라우저를 띄움
        consent_btn = self._first_visible(page.get_by_role(
            'button', name=re.compile(r'^\s*(계속|Continue|허용|Allow)\s*$', re.I)))
        is_consent = 'consent' in url.lower() or '/oauth' in url.lower() or consent_btn is not None
        if not is_consent and ('/signin' in url.lower() or 'identifier' in url.lower()):
            self._set_browser_visible(page, True)
            if 'unhandled' not in state.setdefault('logged', set()):
                self._dump_page_controls(page, 'Signin unhandled')
            self._log_once(state, 'unhandled', '   - [입력 필요] 브라우저에서 Google 로그인을 진행해 주세요.')
            return True
        return False

    def _auto_consent(self, page, state):
        """Google 동의 화면의 '계속/허용' 자동 클릭."""
        url = page.url
        if 'accounts.google.com' not in url:
            return
        if self._handle_google_signin(page, state):
            return
        if time.time() - state.get('last', 0) < 3:
            return
        # 범위 선택 체크박스가 있으면 '모두 선택'
        try:
            sel_all = self._first_visible(page.get_by_text(re.compile(r'^\s*(모두 선택|Select all)\s*$', re.I)))
            if sel_all is not None:
                cb = page.get_by_role('checkbox', name=re.compile('모두 선택|Select all', re.I))
                if cb.count() == 0 or not cb.first.is_checked():
                    sel_all.click()
                    time.sleep(0.5)
        except Exception:
            pass
        btn = self._first_visible(page.get_by_role(
            'button', name=re.compile(r'^\s*(계속|Continue|허용|Allow)\s*$', re.I)))
        if btn is not None:
            try:
                btn.scroll_into_view_if_needed()
                btn.click()
                state['last'] = time.time()
                self.debug_only_log(f'Auto-clicked consent button on {url[:80]}')
            except Exception as e:
                self.debug_only_log(f'Consent auto-click failed: {str(e)[:150]}')

    def _get_token(self, context, page):
        token = {'v': None}

        def handle_response(resp):
            if token['v'] or 'oauthplayground' not in resp.url:
                return
            try:
                m = TOKEN_RE.search(resp.text())
                if m:
                    token['v'] = m.group(1)
                    self.debug_only_log('Captured access_token from network response')
            except Exception:
                pass

        context.on('response', handle_response)
        page.goto(PLAYGROUND_URL)
        time.sleep(2)
        self._prepare_playground(page)

        self.log('   - Google 인증 대기 중 (계정 선택과 동의는 자동 진행)...')
        exchanged = False
        consent_state = {}
        stuck_since = None
        for i in range(300):
            if token['v']:
                break
            try:
                if 'accounts.google.com' in page.url:
                    stuck_since = stuck_since or time.time()
                    if time.time() - stuck_since > 25:
                        self._set_browser_visible(page, True)
                        self._log_once(consent_state, 'stuck',
                                       '   - [입력 필요] 로그인 화면에서 진행이 멈췄습니다. 브라우저 창에서 직접 진행해 주세요.')
                else:
                    stuck_since = None
            except Exception:
                pass
            try:
                self._auto_consent(page, consent_state)
                if not exchanged:
                    ex = page.locator('#exchangeCodeButton, button:has-text("Exchange authorization code for tokens")').first
                    if ex.is_visible() and 'disabled' not in (ex.get_attribute('class') or ''):
                        ex.click()
                        exchanged = True  # 같은 코드를 반복 교환하면 invalid_grant
                        time.sleep(2)
                m = TOKEN_RE.search(page.inner_text('body'))
                if m:
                    token['v'] = m.group(1)
                    break
            except Exception:
                pass
            if i % 10 == 0:
                self.debug_only_log(f'Waiting OAuth authorization ({i}s) - URL: {page.url[:90]}')
            time.sleep(1)

        try:
            context.remove_listener('response', handle_response)
        except Exception:
            pass
        if not token['v']:
            raise RuntimeError('인증 토큰을 받지 못했습니다 (5분 시간 초과).')
        self._set_browser_visible(page, False)
        self.token, self.token_time = token['v'], time.time()  # 50분간 재사용
        return token['v']

    def _next_project_number(self, token):
        """내 계정의 기존 'Kodi YouTube N' 프로젝트를 조회해 다음 번호 계산."""
        try:
            # 삭제(대기)된 프로젝트는 빼고, 비어 있는 가장 작은 번호를 씀 (지운 번호는 다시 사용)
            gone = getattr(self, '_recently_deleted', {})
            nums = set()
            for prj in self._list_projects(token):
                if prj.get('projectId') in gone:
                    continue
                m = re.fullmatch(r'Kodi YouTube(?:\s+(\d+))?', prj.get('displayName', '').strip())
                if m:
                    nums.add(int(m.group(1) or 1))
            n = 1
            while n in nums:
                n += 1
            return n
        except Exception as e:
            self.debug_only_log(f'Project search failed, default number 1: {e}')
            return 1

    def _create_project(self, token):
        import secrets
        num = self._next_project_number(token)
        display_name = f'Kodi YouTube {num}'
        op = None
        project_id = ''
        for attempt in range(5):
            # 프로젝트 ID는 전 세계에서 유일해야 하므로 번호 + 무작위 4자리
            project_id = f'kodi-yt-{num}-{secrets.token_hex(2)}'
            self.log(f'3/6. 프로젝트 생성 중: "{display_name}" ({project_id})...')
            try:
                op = self._gcp_call('POST', CRM + 'projects', token,
                                    {'projectId': project_id, 'displayName': display_name})
                break
            except ApiError as e:
                low = e.body.lower()
                if e.code == 409 or 'already exists' in low:
                    self.debug_only_log(f'Project ID {project_id} already taken, retrying')
                    continue
                if 'terms of service' in low:
                    raise RuntimeError('Google Cloud 약관에 동의하지 않은 계정입니다. 같은 계정으로 https://console.cloud.google.com 에 '
                                       '한 번 접속해 약관에 동의한 뒤 다시 실행해 주세요.') from e
                if 'quota' in low:
                    return self._project_quota_fallback(token)
                raise
        else:
            raise RuntimeError('사용 가능한 프로젝트 ID를 찾지 못했습니다 (5회 시도).')
        try:
            self._wait_operation(CRM, op, token)
        except Exception as e:
            if 'quota' in str(e).lower():
                return self._project_quota_fallback(token)
            raise
        with open(self.last_project_path, 'w', encoding='utf-8') as f:
            f.write(project_id)
        self.log(f'   - 프로젝트 생성 완료: {project_id}')
        return project_id

    def _project_quota_fallback(self, token):
        """프로젝트 개수 한도 초과: 남아 있는 Kodi 프로젝트를 재사용하거나, 최근 삭제한 것을 복구해서 쓴다.
        (Google은 삭제한 프로젝트도 30일 동안 한도에 포함한다)"""
        self.log('   - 구글 계정의 프로젝트 개수 한도에 걸렸습니다 (삭제한 프로젝트도 30일 동안 개수에 포함됩니다)')
        gone = getattr(self, '_recently_deleted', {})
        active = [p for p in self._list_projects(token)
                  if self._is_kodi_project(p) and p.get('projectId') not in gone]
        if active:
            pid = active[0]['projectId']
            self.log(f'   - 새로 만들지 않고 기존 프로젝트를 재사용합니다: {pid}')
        else:
            deleted = []
            page_token = ''
            while True:
                url = CRM + 'projects:search?pageSize=500&query=state%3ADELETE_REQUESTED' + \
                    (f'&pageToken={page_token}' if page_token else '')
                res = self._gcp_call('GET', url, token, retries=2)
                deleted += [p for p in res.get('projects', [])
                            if self._is_kodi_project(p) and p.get('state') == 'DELETE_REQUESTED']
                page_token = res.get('nextPageToken')
                if not page_token:
                    break
            if not deleted:
                raise RuntimeError('프로젝트 개수 한도를 초과했습니다. 재사용하거나 복구할 Kodi YouTube 프로젝트가 없습니다. '
                                   'https://console.cloud.google.com 에서 안 쓰는 다른 프로젝트를 정리하거나 다른 구글 계정을 사용하세요.')
            deleted.sort(key=lambda p: p.get('createTime', ''), reverse=True)
            pid = deleted[0]['projectId']
            self.log(f'   - 최근 삭제한 프로젝트를 복구해서 사용합니다: {pid}...')
            op = self._gcp_call('POST', CRM + f'projects/{pid}:undelete', token, {})
            self._wait_operation(CRM, op, token)
            gone.pop(pid, None)
            self.log('   - 프로젝트 복구 완료 · 구글에 반영되기를 기다리는 중 (보통 1~3분)...')
            # 복구 직후에는 다른 구글 서비스가 한동안 '프로젝트 없음(403)'으로 응답함 → 보일 때까지 대기
            end = time.time() + 300
            while time.time() < end:
                try:
                    self._request('GET', f'{SU}projects/{pid}/services/youtube.googleapis.com', token)
                    break
                except ApiError as e:
                    if e.code not in (403, 404):
                        break
                    _abort_check()
                    time.sleep(10)
            self.log('   - 복구한 프로젝트 사용 준비 완료')
        with open(self.last_project_path, 'w', encoding='utf-8') as f:
            f.write(pid)
        self.after(0, self._refresh_reuse_checkbox)
        return pid

    def _get_account_email(self, page):
        """현재 로그인한 Google 계정 이메일 (우측 상단 계정 아이콘의 aria-label 등에서 추출)."""
        try:
            email = page.evaluate(r"""() => {
                const re = /[\w.+-]+@[\w-]+(\.[\w-]+)+/;
                const attrs = ['aria-label', 'title', 'data-email'];
                for (const el of document.querySelectorAll('[aria-label], [title], [data-email]')) {
                    for (const a of attrs) {
                        const v = el.getAttribute(a);
                        if (v && /google account|google 계정|@/i.test(v)) {
                            const m = v.match(re);
                            if (m) return m[0];
                        }
                    }
                }
                const m = document.body.innerText.match(re);
                return m ? m[0] : '';
            }""")
            if email:
                self.debug_only_log(f'Account email detected: {email}')
            return email or ''
        except Exception as e:
            self.debug_only_log(f'Account email detect error: {e}')
            return ''

    def _fill_contact_email(self, page, email):
        candidates = [
            page.get_by_label(re.compile('Email addresses', re.I)),
            page.get_by_role('textbox', name=re.compile('Email', re.I)),
            page.get_by_placeholder(re.compile('Email', re.I)),
            page.locator('input[type="email"]'),
            page.get_by_role('combobox', name=re.compile('Email', re.I)),
        ]
        end = time.time() + 15
        while True:
            for loc in candidates:
                el = self._first_visible(loc)
                if el is not None:
                    el.click()
                    el.fill(email)
                    time.sleep(0.3)
                    el.press('Enter')  # 칩(chip) 형태 입력 확정
                    time.sleep(0.5)
                    self.debug_only_log(f'Contact email entered: {email}')
                    return
            if time.time() >= end:
                break
            time.sleep(0.5)
        raise RuntimeError('연락처 이메일 입력칸을 찾지 못함')

    def _setup_consent(self, page, project_id):
        page.goto(f'https://console.cloud.google.com/auth/overview?project={project_id}&hl=en')
        time.sleep(3)
        self._dismiss_banners(page)
        self._dump_page_controls(page, 'OAuth Overview')
        if not self._click_button(page, exact('Get started'), 'Get started', 25, required=False):
            if 'not configured yet' in self._page_text(page):
                raise RuntimeError('"Get started" 버튼을 누르지 못함 (동의 화면 미구성)')
            self.log('   - 동의 화면이 이미 구성되어 있어 건너뜀')
            return
        self._dump_page_controls(page, 'After Get started')
        account_email = self._get_account_email(page)

        self._find(page.get_by_label('App name'), 'App name').fill('Kodi YouTube')
        self._find(page.get_by_label('User support email'), 'User support email').click()
        opt = self._find(page.get_by_role('option'), 'email option')
        m = re.search(r'[\w.+-]+@[\w-]+(\.[\w-]+)+', opt.inner_text())
        email = m.group(0) if m else account_email
        opt.click()
        if not email:
            email = self._get_account_email(page)  # 선택 후 표시된 값에서 재시도
        if not email:
            raise RuntimeError('로그인한 계정 이메일을 확인하지 못함')
        self.debug_only_log(f'Support email: {email}')
        self._click_button(page, exact('Next'), 'Next (App info)')

        self._check_option(page, 'radio', exact('External'), 'External')
        self._click_button(page, exact('Next'), 'Next (Audience)')
        self._dump_page_controls(page, 'Contact step')

        self._fill_contact_email(page, email)
        self._click_button(page, exact('Next'), 'Next (Contact)')

        self._dump_page_controls(page, 'Finish step')
        try:
            self._check_option(page, 'checkbox', re.compile('agree', re.I), 'agree checkbox', 8)
        except RuntimeError:
            self._check_option(page, 'checkbox', re.compile('.*'), 'checkbox (any)', 5)
        self._click_button(page, exact('Continue'), 'Continue', 5, required=False)
        self._click_button(page, exact('Create'), 'Create (consent)')

        # Create는 처음부터 하단에 항상 보이므로, 실제로 생성되었는지 확인 (생성에 30초 이상 걸릴 수 있음)
        self.log('   - 동의 화면 생성 중 (보통 15초 안팎)...')
        end = time.time() + 120
        while time.time() < end:
            try:
                if '/create' not in page.url or 'OAuth configuration created' in self._page_text(page):
                    break
            except Exception:
                pass
            time.sleep(1)
        else:
            self._dump_page_controls(page, 'Create did not complete')
            raise RuntimeError('동의 화면 생성이 완료되지 않음 (일부 단계 미완료 가능)')
        time.sleep(3)
        self.log('   - 동의 화면 생성 완료 (External)')

    def _fill_branding(self, page, project_id):
        """Branding 페이지의 홈페이지/개인정보처리방침 URL을 채워 저장 (프로덕션 게시의 필수 조건).
        URL은 settings.json의 homepage_url / privacy_url로 바꿀 수 있음."""
        home = self.settings.get('homepage_url') or 'https://kodi.tv'
        privacy = self.settings.get('privacy_url') or 'https://kodi.tv/privacy-policy'
        self.log('   - Branding 필수 항목(홈페이지/개인정보처리방침 URL) 입력 중 (보통 1분 안팎)...')
        page.goto(f'https://console.cloud.google.com/auth/branding?project={project_id}&hl=en')
        time.sleep(4)
        self._dismiss_banners(page)
        self._dump_page_controls(page, 'Branding')

        def fill(patterns, value, what):
            for pat in patterns:
                el = self._find(page.get_by_label(re.compile(pat, re.I)), what, 6, required=False)
                if el is not None:
                    el.click()
                    el.fill(value)
                    time.sleep(0.3)
                    self.debug_only_log(f'Branding filled: {what} = {value}')
                    return True
            self.debug_only_log(f'Branding field not found: {what}')
            return False

        fill([r'application home ?page', r'home ?page'], home, 'home page')
        fill([r'privacy policy'], privacy, 'privacy policy')

        # 링크의 도메인을 '승인된 도메인'에 추가 (Add domain → 새로 생긴 domain 입력칸에 입력)
        domains = []
        for u in (home, privacy):
            m = re.match(r'https?://(?:www\.)?([^/]+)', u)
            if m and m.group(1) not in domains:
                domains.append(m.group(1))
        dom_sel = ('input[formcontrolname="domain"], input[aria-label="domain" i], '
                   'input[id*="domain" i], input[placeholder*="domain" i]')
        for d in domains:
            try:
                already = [x for x in page.locator(dom_sel).all()
                           if (x.input_value() or '').strip() == d]
                if already:
                    continue
                if not self._click_button(page, re.compile(r'^\s*Add domain\s*$', re.I), 'Add domain', 8, required=False):
                    continue
                time.sleep(1)
                boxes = [x for x in page.locator(dom_sel).all() if x.is_visible()]
                empty = [x for x in boxes if not (x.input_value() or '').strip()]
                box = empty[-1] if empty else (boxes[-1] if boxes else None)
                if box is None:
                    self.debug_only_log('Authorized domain input not found')
                    continue
                box.click()
                box.fill(d)
                box.press('Tab')
                time.sleep(0.5)
                self.debug_only_log(f'Authorized domain entered: {d}')
            except Exception as e:
                self.debug_only_log(f'Authorized domain failed ({d}): {str(e)[:150]}')

        # 입력 검증 오류 확인 + 빈 도메인 행이 남아 있으면 제거 (Save 비활성 원인)
        try:
            errs = page.evaluate("""() => Array.from(document.querySelectorAll('mat-error, .mat-mdc-form-field-error'))
                .map(e => (e.innerText || '').trim()).filter(Boolean)""")
            if errs:
                self.debug_only_log('Branding validation errors: ' + ' | '.join(errs)[:500])
        except Exception:
            pass

        saved = self._click_button(page, exact('Save'), 'Save (branding)', 12, required=False)
        self.debug_only_log(f'Branding Save clicked: {saved}')
        time.sleep(4)
        self._dump_page_controls(page, 'Branding after save')
        try:
            vals = page.evaluate("""() => Array.from(document.querySelectorAll('input'))
                .map(i => (i.getAttribute('formcontrolname') || i.getAttribute('aria-label') || i.id) + '=' + i.value)
                .filter(x => !/=$/.test(x)).join(' ; ')""")
            self.debug_only_log('Branding input values: ' + vals)
        except Exception:
            pass

    def _dump_publish_state(self, page, label):
        """Publish app 버튼이 비활성인 이유를 로그에 남김 (버튼 속성, 연결된 안내문구, 게시 상태 텍스트)."""
        try:
            info = page.evaluate("""() => {
                const out = {};
                const b = Array.from(document.querySelectorAll('button'))
                    .find(x => /^\\s*Publish app\\s*$/i.test(x.innerText || ''));
                if (b) {
                    out.disabled_attr = b.disabled;
                    out.aria_disabled = b.getAttribute('aria-disabled');
                    const ids = (b.getAttribute('aria-describedby') || '').split(/\\s+/).filter(Boolean);
                    out.described_by = ids.map(i => (document.getElementById(i) || {}).textContent || '').join(' | ');
                    out.title = b.getAttribute('title') || b.getAttribute('aria-label') || '';
                    const card = b.closest('section, mat-card, .cfc-card, div');
                    out.nearby_text = ((card && card.innerText) || '').slice(0, 600);
                } else { out.no_button = true; }
                out.page_text = document.body.innerText.slice(0, 1800);
                return out;
            }""")
            self.debug_only_log(f'Publish State [{label}]: {json.dumps(info, ensure_ascii=False)}')
        except Exception as e:
            self.debug_only_log(f'Publish State Error [{label}]: {e}')

    def _publish(self, page, project_id):
        """프로덕션 게시. 버튼이 'Branding 설정 필요' 때문에 비활성이면 Branding을 채운 뒤 다시 시도."""
        url = f'https://console.cloud.google.com/auth/audience?project={project_id}&hl=en'
        branding_done = False
        for attempt in range(1, 4):
            page.goto(url)
            time.sleep(3)
            self._dismiss_banners(page)
            text = self._page_text(page)
            if self._first_visible(page.get_by_role('button', name=exact('Back to testing'))) is not None \
                    or re.search(r'Publishing status\s*\n?\s*In production', text, re.I):
                self.log('   - 이미 프로덕션 상태')
                return True
            if not branding_done and re.search(r'complete your configuration on the Branding page', text, re.I):
                branding_done = True
                self._fill_branding(page, project_id)
                continue  # Audience 페이지를 다시 열어 재확인
            if self._click_button(page, exact('Publish app'), 'Publish app', 10, required=False):
                self._click_button(page, exact('Confirm'), 'Confirm', 15, required=False)
                time.sleep(3)
                page.goto(url)  # 실제 반영 여부 확인
                time.sleep(4)
                chk = self._page_text(page)
                if re.search(r'Publishing status\s*\n?\s*In production', chk, re.I) \
                        or self._first_visible(page.get_by_role('button', name=exact('Back to testing'))) is not None:
                    self.log('   - 프로덕션 게시 완료 (확인됨: In production)')
                    return True
                self.debug_only_log('Publish verify failed. Page text: ' + chk[:800])
                self.log('   - [경고] 게시를 눌렀지만 In production 상태를 확인하지 못했습니다. 콘솔에서 확인해 주세요.')
                return False
            self._dump_publish_state(page, f'attempt {attempt}')
        self.log('   - [경고] Publish app 버튼이 활성화되지 않아 게시를 건너뜁니다 (테스트 상태로 계속 진행).')
        self._add_test_user(page)
        return False

    def _add_test_user(self, page):
        """테스트 상태로 남는 경우 본인 계정을 '테스트 사용자'로 등록 (best-effort, 실패해도 무시)."""
        try:
            email = self._get_account_email(page)
            if not email:
                return
            if not self._click_button(page, exact('Add users'), 'Add users', 8, required=False):
                return
            time.sleep(1)
            box = None
            for loc in (page.locator('[role="dialog"] input'),
                        page.locator('mat-dialog-container input'),
                        page.locator('.cdk-overlay-container input')):
                box = self._first_visible(loc)
                if box is not None:
                    break
            if box is None:
                return
            box.click()
            box.fill(email)
            box.press('Enter')
            time.sleep(0.5)
            self._click_button(page, exact('Save'), 'Save (test user)', 8, required=False)
            self.log(f'   - 테스트 사용자 등록 시도: {email}')
        except Exception as e:
            self.debug_only_log(f'Add test user failed: {str(e)[:150]}')

    def _create_client(self, page, project_id):
        page.goto(f'https://console.cloud.google.com/auth/clients/create?project={project_id}&hl=en')
        time.sleep(3)
        self._dismiss_banners(page)
        self._dump_page_controls(page, 'Client create')
        app_type = (self._find(page.get_by_label(re.compile('Application type', re.I)), 'Application type', 20, required=False)
                    or self._find(page.get_by_role('combobox'), 'Application type (combobox)', 10))
        app_type.click()
        time.sleep(0.8)
        self._find(page.get_by_role('option', name=re.compile('TVs and Limited Input', re.I)),
                   'TVs and Limited Input').click()
        time.sleep(1)
        self._click_button(page, exact('Create'), 'Create (client)')

    def _wait_credentials(self, page, timeout):
        end = time.time() + timeout
        while time.time() < end:
            try:
                txt = self._page_text(page)
                cid, sec = CID_RE.search(txt), SEC_RE.search(txt)
                if cid and sec:
                    return cid.group(0), sec.group(0)
            except Exception:
                pass
            time.sleep(1)
        return None, None

    # ------------------------------------------------------------------ 메인 흐름
    def _run_automation(self, reuse):
        gen = self._gen
        threading.current_thread()._kgen = gen
        user_data_dir = self._profile_base()
        context = None
        try:
            with sync_playwright() as p:
                self.log('1/6. 브라우저 실행 중 (Chrome / Edge)...')
                context = self._launch_browser(p, user_data_dir)
                page = context.pages[0]
                page.set_default_timeout(20000)

                self.set_progress(0.15)
                if self._token_valid():
                    token = self.token
                    self.log('2/6. 저장된 인증 토큰 사용')
                else:
                    self.log('2/6. Google Cloud 인증 요청 중 (OAuth Playground)...')
                    token = self._get_token(context, page)
                    self.log('   - 인증 토큰 획득 완료')
                # R724 (사용자 결정): 로그인 직후 같은 브라우저에서 2단계 인증 설정을 확인/완료
                self._require_2sv(page, check_first=True)

                self.set_progress(0.30)
                if reuse:
                    project_id = self._read_last_project()
                    self.log(f'3/6. 기존 프로젝트 재사용: {project_id}')
                else:
                    project_id = self._create_project(token)

                self.set_progress(0.45)
                self.log('4/6. YouTube Data API v3 / API Keys API 활성화 중...')
                op = self._call_with_terms(page, lambda: self._gcp_call(
                    'POST', f'{SU}projects/{project_id}/services:batchEnable', token,
                    {'serviceIds': ['youtube.googleapis.com', 'apikeys.googleapis.com']},
                    project=project_id))
                self._wait_operation(SU, op, token, project=project_id)
                self.log('   - API 활성화 완료')

                self.set_progress(0.60)
                self.log('5/6. API Key 생성 중...')
                op = self._call_with_terms(page, lambda: self._gcp_call(
                    'POST', f'{AK}projects/{project_id}/locations/global/keys', token,
                    {'displayName': 'Kodi YouTube Key',
                     'restrictions': {'apiTargets': [{'service': 'youtube.googleapis.com'}]}},
                    project=project_id))
                key = self._wait_operation(AK, op, token, project=project_id).get('response', {})
                api_key = key.get('keyString') or self._gcp_call(
                    'GET', f"{AK}{key['name']}/keyString", token, project=project_id)['keyString']
                self.log('   - API Key 생성 완료: ' + api_key[:12] + '...')

                self.set_progress(0.75)
                self.log('6/6. 동의 화면 · 프로덕션 게시 · TV 클라이언트 생성 중 (전체 2~3분)...')
                if self.hide_browser:  # 사용자 입력이 필요 없는 단계: 확실히 최소화
                    self._browser_visible = True
                    self._set_browser_visible(page, False)
                client_id = client_secret = None
                for attempt in range(1, 3):
                    try:
                        # 재시도 시 이미 끝난 단계(동의 화면/게시)는 각 함수가 알아서 건너뜀
                        self._setup_consent(page, project_id)
                        self.set_progress(0.82)
                        self._publish(page, project_id)
                        self.set_progress(0.88)
                        self.log('   - 마무리 중: TV용 클라이언트와 키 받는 중 (보통 30초 안팎)...')
                        self._create_client(page, project_id)
                        client_id, client_secret = self._wait_credentials(page, 60)
                        if client_id:
                            break
                        raise RuntimeError('Client ID/Secret 창을 찾지 못함')
                    except Exception as oauth_err:
                        self._dump_page_controls(page, f'OAuth Exception State (attempt {attempt})')
                        self.debug_only_log(f'OAuth auto-step exception (attempt {attempt}): {oauth_err}\n'
                                            f'{traceback.format_exc()}')
                        if attempt == 1:
                            self.log(f'   - 자동 진행 실패 ({str(oauth_err)[:80]}), 다시 시도합니다...')
                            time.sleep(5)

                if not client_id:
                    self._set_browser_visible(page, True)
                    self.log('   - [안내] 브라우저에서 남은 단계를 직접 완료해 주세요: 프로덕션 게시(Publish app) + '
                             'OAuth 클라이언트(TVs and Limited Input) 생성. 생성 대화상자가 뜨면 자동으로 읽습니다(최대 5분).')
                    client_id, client_secret = self._wait_credentials(page, 300)
                if not client_id or not client_secret:
                    raise RuntimeError('Client ID/Secret을 가져오지 못했습니다. Secret은 생성 직후 창에서만 보이므로 '
                                       '클라이언트를 새로 만든 뒤 다시 시도해 주세요.')
                self.debug_only_log(f'Client ID captured: {client_id}')
                self.log('   - TV용 클라이언트 생성 완료')

                context.close()
                context = None

                self.generated_data = {'keys': {'personal': {
                    'api_key': api_key, 'client_id': client_id, 'client_secret': client_secret}}}
                default_json = os.path.join(get_app_dir(), 'api_keys.json')
                with open(default_json, 'w', encoding='utf-8') as f:
                    json.dump(self.generated_data, f, indent=4)

                self._update_results(api_key, client_id, client_secret)
                self.set_progress(1.0)
                self.log('완료! 저장 위치: ' + default_json)

        except _Aborted:
            self.debug_only_log('run aborted by user')
            try:
                if context:
                    context.close()
            except BaseException:
                pass
        except Exception as e:
            if gen != self._gen:  # 중단으로 브라우저가 닫혀 난 오류는 무시
                return
            self.debug_only_log('FATAL Traceback:\n' + traceback.format_exc())
            self.log('오류: ' + str(e))
            self.set_progress(0)
            try:
                if context:
                    context.close()
            except Exception:
                pass
        finally:
            if gen == self._gen:  # 중단·초기화된 실행이면 화면 상태를 건드리지 않음
                self.is_running = False
                self._set_busy(False)

    # ------------------------------------------------------------------ 프로젝트 관리
    def _ensure_token(self):
        """캐시 토큰이 없으면 브라우저(숨김)를 잠깐 띄워 Playground로 토큰만 받고 닫음."""
        if self._token_valid():
            return self.token
        user_data_dir = self._profile_base()
        with sync_playwright() as p:
            ctx = self._launch_browser(p, user_data_dir)
            try:
                page = ctx.pages[0]
                page.set_default_timeout(20000)
                return self._get_token(ctx, page)
            finally:
                try:
                    ctx.close()
                except Exception:
                    pass

    def _list_projects(self, token):
        projects, page_token = [], ''
        while True:
            url = CRM + 'projects:search?pageSize=500' + (f'&pageToken={page_token}' if page_token else '')
            res = self._gcp_call('GET', url, token, retries=3)
            projects += res.get('projects', [])
            page_token = res.get('nextPageToken')
            if not page_token:
                break
        projects = [p for p in projects if p.get('state') == 'ACTIVE']
        projects.sort(key=lambda p: p.get('createTime', ''), reverse=True)
        return projects

    def open_project_manager(self):
        if self.is_running or not self._read_options():
            return
        self.is_running = True
        self._set_busy(True, '프로젝트 불러오는 중...')
        threading.Thread(target=self._project_task, args=(None,), daemon=True).start()

    def _project_task(self, delete_ids):
        """delete_ids가 있으면 삭제 후, 목록을 다시 불러와 창 갱신."""
        try:
            token = self._ensure_token()
            if delete_ids:
                last = self._read_last_project()
                for n, pid in enumerate(delete_ids, 1):
                    self.log(f'[프로젝트] 삭제 중: {pid}...')
                    self._pm_status(f'삭제 중... ({n}/{len(delete_ids)})  {pid}', '#FFB74D', pid, '삭제 중...')
                    try:
                        self._gcp_call('DELETE', CRM + 'projects/' + pid, token, retries=3)
                    except Exception as de:  # 이미 삭제 요청된 프로젝트는 성공으로 처리
                        t = str(de)
                        if not any(k in t for k in ('DELETE_REQUESTED', 'FAILED_PRECONDITION', 'NOT_FOUND',
                                                    '403', '404', 'not active', 'already')):
                            raise
                        self.debug_only_log(f'Delete {pid}: already deleted ({t[:120]})')
                    self._pm_status(f'삭제 중... ({n}/{len(delete_ids)})  {pid} 완료', '#FFB74D', pid, '삭제됨')
                    if pid == last:
                        try:
                            os.remove(self.last_project_path)
                        except Exception:
                            pass
                self.log(f'[프로젝트] {len(delete_ids)}개 삭제 완료 (30일 동안 복구 가능)')
            self.log('[프로젝트] 목록 불러오는 중...')
            if delete_ids:
                self._pm_status('삭제 완료 · 목록을 다시 불러오는 중...', '#A5D6A7')
            projects = self._list_projects(token)
            # 삭제 직후 구글 목록에 잠시 남아 보이는 것 방지: 최근 10분 안에 지운 프로젝트는 숨김
            now = time.time()
            gone = getattr(self, '_recently_deleted', {})
            for pid in (delete_ids or []):
                gone[pid] = now
            gone = {k: t for k, t in gone.items() if now - t < 600}
            self._recently_deleted = gone
            projects = [p for p in projects if p.get('projectId') not in gone]
            self.log(f'[프로젝트] 활성 프로젝트 {len(projects)}개')
            self.after(0, lambda: self._show_project_window(projects))
            if delete_ids:
                self._pm_status(f'{len(delete_ids)}개 삭제 완료 (30일 동안 Cloud Console에서 복구 가능)', '#A5D6A7')
        except Exception as e:
            self.debug_only_log('Project task error:\n' + traceback.format_exc())
            self.log('오류 (프로젝트): ' + str(e))
            self._pm_status('오류: ' + str(e)[:120], '#FF8A80', enable=True)
        finally:
            self.is_running = False
            self._set_busy(False)

    def _pm_status(self, text, color='#A0A0A0', pid=None, row_text=None, enable=False):
        """프로젝트 관리 창: 진행 상태 줄 / 해당 행 표시 / 버튼 다시 켜기."""
        def _a():
            ui = getattr(self, '_pm_ui', None)
            if not ui or not ui['win'].winfo_exists():
                return
            ui['status'].configure(text=text, text_color=color)
            if pid and pid in ui['rows']:
                cb, base = ui['rows'][pid]
                cb.configure(text=f'{base}   ← {row_text}', text_color='#FFB74D' if row_text != '삭제됨' else '#777777',
                             state='disabled')
            if enable:
                for b in ui['buttons']:
                    b.configure(state='normal')
        self.after(0, _a)

    @staticmethod
    def _is_kodi_project(p):
        return p.get('projectId', '').startswith('kodi-yt') or p.get('displayName', '').startswith('Kodi YouTube')

    def _show_project_window(self, projects):
        win = self.project_window
        if win is None or not win.winfo_exists():
            win = ctk.CTkToplevel(self)
            win.title('Google Cloud 프로젝트 관리 - Created by KM')
            win.geometry('640x520')
            win.transient(self)
            self.project_window = win
        for child in win.winfo_children():
            child.destroy()
        win.lift()
        win.focus_force()

        top = ctk.CTkFrame(win, fg_color='transparent')
        top.pack(fill='x', padx=12, pady=(12, 4))
        kodi_only = ctk.BooleanVar(value=True)
        list_frame = ctk.CTkScrollableFrame(win, height=330)
        row_vars = []
        rows = {}
        last = self._read_last_project()

        def render():
            for child in list_frame.winfo_children():
                child.destroy()
            row_vars.clear()
            rows.clear()
            shown = [p for p in projects if not kodi_only.get() or self._is_kodi_project(p)]
            if not shown:
                ctk.CTkLabel(list_frame, text='(프로젝트 없음)', text_color='#A0A0A0').pack(pady=20)
            for p in shown:
                var = ctk.BooleanVar(value=False)
                pid = p.get('projectId', '')
                created = p.get('createTime', '')[:10]
                mark = '  ★ 마지막' if pid == last else ''
                base = f"{p.get('displayName', '')}   |   {pid}   |   {created}{mark}"
                cb = ctk.CTkCheckBox(list_frame, variable=var, text=base,
                                     font=ctk.CTkFont(family='Consolas', size=12))
                cb.pack(anchor='w', padx=6, pady=3)
                row_vars.append((pid, var))
                rows[pid] = (cb, base)

        ctk.CTkLabel(top, text=f'활성 프로젝트: {len(projects)}개',
                     font=ctk.CTkFont(size=13, weight='bold')).pack(side='left')
        ctk.CTkCheckBox(top, text='Kodi YouTube 프로젝트만 표시', variable=kodi_only,
                        command=render).pack(side='right')
        list_frame.pack(fill='both', expand=True, padx=12, pady=4)
        status = ctk.CTkLabel(win, text='', font=ctk.CTkFont(size=13, weight='bold'), anchor='w')
        status.pack(fill='x', padx=16)
        buttons = []
        render()

        def selected():
            return [pid for pid, v in row_vars if v.get()]

        def do_delete():
            ids = selected()
            if not ids:
                messagebox.showinfo('삭제', '삭제할 프로젝트를 선택하세요.', parent=win)
                return
            if not messagebox.askyesno(
                    '프로젝트 삭제',
                    '다음 프로젝트를 삭제할까요?\n\n' + '\n'.join(ids) +
                    '\n\n삭제된 프로젝트의 API Key / Client ID는 더 이상 동작하지 않습니다.\n'
                    '(30일 동안은 Cloud Console에서 복구 가능)', parent=win):
                return
            if self.is_running:
                return
            self.is_running = True
            self._set_busy(True, '프로젝트 삭제 중...')
            for b in buttons:
                b.configure(state='disabled')
            for pid in ids:
                if pid in rows:
                    cb, base = rows[pid]
                    cb.configure(text=f'{base}   ← 삭제 대기', text_color='#FFB74D', state='disabled')
            status.configure(text=f'선택한 {len(ids)}개 삭제를 시작합니다... (창을 닫지 마세요)', text_color='#FFB74D')
            threading.Thread(target=self._project_task, args=(ids,), daemon=True).start()

        def do_reuse():
            ids = selected()
            if len(ids) != 1:
                messagebox.showinfo('재사용', '재사용할 프로젝트를 하나만 선택하세요.', parent=win)
                return
            with open(self.last_project_path, 'w', encoding='utf-8') as f:
                f.write(ids[0])
            self._refresh_reuse_checkbox()
            self.reuse_var.set(True)
            self.log(f'[프로젝트] 다음 실행 시 재사용: {ids[0]}')
            win.destroy()

        def do_refresh():
            if self.is_running:
                return
            self.is_running = True
            self._set_busy(True, '프로젝트 불러오는 중...')
            for b in buttons:
                b.configure(state='disabled')
            status.configure(text='목록을 다시 불러오는 중...', text_color='#A0A0A0')
            threading.Thread(target=self._project_task, args=(None,), daemon=True).start()

        bottom = ctk.CTkFrame(win, fg_color='transparent')
        bottom.pack(fill='x', padx=12, pady=(4, 12))
        b_del = ctk.CTkButton(bottom, text='선택 삭제', fg_color='#C62828', hover_color='#8E0000',
                              text_color_disabled='#707070', command=do_delete)
        b_del.pack(side='left')
        b_reuse = ctk.CTkButton(bottom, text='재사용으로 지정', text_color_disabled='#707070', command=do_reuse)
        b_reuse.pack(side='left', padx=8)
        buttons[:] = [b_del, b_reuse]
        self._pm_ui = {'win': win, 'status': status, 'rows': rows, 'buttons': buttons}

    def _update_results(self, api_key, client_id, client_secret):
        def _apply():
            for entry, val in [(self.api_key_entry, api_key),
                               (self.client_id_entry, client_id),
                               (self.client_secret_entry, client_secret)]:
                entry.configure(state='normal')
                entry.delete(0, 'end')
                entry.insert(0, val)
                entry.configure(state='readonly')
            self._btn(self.tv_btn, True, '#E5B400', '#B58F00', text_color='#111111')
        self.after(0, _apply)

    # ------------------------------------------------------------------ TV로 보내기
    def open_tv_send(self):
        if not self.generated_data:
            return
        win = getattr(self, 'tv_window', None)
        if win is not None and win.winfo_exists():
            win.lift()
            win.focus_force()
            return
        win = ctk.CTkToplevel(self)
        win.title('Kodi로 보내기 - PlexKM')
        win.geometry('540x660')
        win.resizable(False, False)
        win.transient(self)
        self.tv_window = win
        ctk.CTkLabel(win, text='Kodi 화면에 나온 4자리 코드를 입력하세요',
                     font=ctk.CTkFont(size=15, weight='bold')).pack(pady=(20, 4))
        ctk.CTkLabel(win, text='Kodi: PlexKM 설정 → YouTube → YouTube API 키 받기\nPC와 Kodi 기기는 같은 공유기에 연결 (유선·무선 모두 가능)',
                     font=ctk.CTkFont(size=12), text_color='#A0A0A0', justify='center', wraplength=460).pack(padx=20)
        pin_entry = ctk.CTkEntry(win, width=180, height=52, justify='center',
                                 font=ctk.CTkFont(size=28, weight='bold'), placeholder_text='0000')
        pin_entry.pack(pady=(14, 8))
        addr_var = ctk.BooleanVar(value=False)
        addr_entry = ctk.CTkEntry(win, width=380, placeholder_text='Kodi 화면의 주소 예: 192.168.0.111')

        def toggle_addr():
            if addr_var.get():
                addr_entry.pack(after=addr_chk, pady=(4, 0))
            else:
                addr_entry.pack_forget()
        addr_chk = ctk.CTkCheckBox(win, text='자동으로 못 찾으면: Kodi 주소 직접 입력', variable=addr_var,
                                   command=toggle_addr, font=ctk.CTkFont(size=12))
        addr_chk.pack(pady=(0, 6))
        status = ctk.CTkLabel(win, text='', wraplength=470, justify='center', font=ctk.CTkFont(size=13))
        send_btn = ctk.CTkButton(win, text='보내기', height=42, width=200,
                                 font=ctk.CTkFont(size=14, weight='bold'))
        send_btn.pack(pady=(8, 8))
        status.pack(pady=(4, 0), padx=24)
        code_frame = ctk.CTkFrame(win, fg_color='#2B2B2B', corner_radius=10)
        code_lbl = ctk.CTkLabel(code_frame, text='', font=ctk.CTkFont(family='Consolas', size=26, weight='bold'),
                                text_color='#FFE082')
        code_lbl.pack(side='left', padx=(18, 10), pady=10)
        copy_btn = ctk.CTkButton(code_frame, text='복사', width=70, height=36,
                                 font=ctk.CTkFont(size=13, weight='bold'))
        copy_btn.pack(side='left', padx=(0, 14), pady=10)
        link_frame = ctk.CTkFrame(win, fg_color='#2B2B2B', corner_radius=10)
        link_lbl = ctk.CTkLabel(link_frame, text='', font=ctk.CTkFont(size=14), text_color='#DDDDDD')
        link_lbl.pack(side='left', padx=(18, 10), pady=8)
        link_btn = ctk.CTkButton(link_frame, text='이동', width=70, height=36,
                                 font=ctk.CTkFont(size=13, weight='bold'))
        link_btn.pack(side='left', padx=(0, 14), pady=8)
        guide_lbl = ctk.CTkLabel(win, text='', wraplength=430, justify='left', font=ctk.CTkFont(size=12),
                                 text_color='#A0A0A0')
        busy = {'on': False}

        def show_link(url, code, label=''):
            # v0.10: 코드가 오면 브라우저를 코드가 채워진 주소로 바로 연다 (복사·붙여넣기 없이 계정 선택 → 허용만)
            def _auto():
                ok = self._auto_device_approve(code, log=lambda m: self.log('[Kodi] ' + label + ' · ' + m))
                if not ok:
                    say('자동 허용을 못 했습니다. [이동] → 코드 [복사] → 붙여넣기 → 허용으로 해 주세요', '#FF8A80')
            threading.Thread(target=_auto, daemon=True).start()
            def _a():
                if not win.winfo_exists():
                    return
                def do_copy():
                    ok = False
                    try:
                        self.clipboard_clear()
                        self.clipboard_append(code)
                        self.update()
                        ok = True
                    except Exception:
                        pass
                    try:  # 창이 닫혀도 남도록 윈도우 클립보드에도 직접 넣음
                        import subprocess
                        subprocess.run(['clip'], input=code.encode('ascii', 'ignore'), check=True,
                                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                        ok = True
                    except Exception:
                        pass
                    copy_btn.configure(text='복사됨' if ok else '실패')
                    win.after(1800, lambda: copy_btn.configure(text='복사') if win.winfo_exists() else None)
                code_lbl.configure(text=code)
                copy_btn.configure(command=do_copy, text='복사')
                link_lbl.configure(text=url.replace('https://', ''))
                def go_url():
                    link_btn.configure(text='여는 중', state='disabled')
                    def _open():
                        try:
                            os.startfile(url)  # Windows 기본 브라우저로 바로 열기 (webbrowser 모듈보다 빠름)
                        except Exception:
                            webbrowser.open(url)
                    threading.Thread(target=_open, daemon=True).start()
                    win.after(1500, lambda: link_btn.configure(text='이동', state='normal') if win.winfo_exists() else None)
                link_btn.configure(command=go_url)
                own = not label.startswith('재생용')
                guide_lbl.configure(text=('[%s]\n' % label if label else '') +
                                    '프로그램 브라우저가 코드 입력·허용까지 자동으로 합니다.\n' +
                                    '멈추면: [이동] → 코드 [복사] → 붙여넣기 → 계정 선택 → [허용]' +
                                    ('\n("확인하지 않은 앱"이 나오면 [고급] → [이동])' if own else ''))
                if not code_frame.winfo_ismapped():
                    code_frame.pack(pady=(8, 0))
                    link_frame.pack(pady=(8, 0))
                    guide_lbl.pack(pady=(8, 0), padx=24)
            self.after(0, _a)

        def say(text, color='#DDDDDD'):
            def _a():
                if win.winfo_exists():
                    status.configure(text=text, text_color=color)
            self.after(0, _a)

        def work(pin, manual):
            keys = (self.generated_data or {}).get('keys', {}).get('personal', {})
            try:
                found = parse_tv_address(manual) if manual else find_tv(lambda m: (say(m), self.log('[Kodi] ' + m)))
                if not found:
                    say('Kodi를 찾지 못했습니다. Kodi에서 "YouTube API 키 받기"가 열려 있는지 확인하고, '
                        '위의 "Kodi 주소 직접 입력"에 Kodi 화면의 주소를 넣어 보세요.', '#FF8A80')
                    return
                ip, port = found
                self.log(f'[Kodi] PlexKM 발견: {ip}:{port}')
                say(f'Kodi({ip})로 보내는 중...')
                ok, msg, code = send_to_tv(ip, port, pin, keys, self.account_email or '')
                self.log(f'[Kodi] 전송 결과: {msg}')
                if not ok:
                    say(msg, '#FF8A80')
                    return
                say(msg + '\nKodi 화면의 로그인 코드를 기다리는 중...', '#A5D6A7')
                end = time.time() + 600
                shown = ''
                while time.time() < end and win.winfo_exists():
                    time.sleep(2)
                    c, info = tv_status(ip, port, pin)
                    if c == 0 or c >= 400:
                        break  # TV가 창을 닫음 등 - 전송은 이미 끝남
                    st = info.get('state', '')
                    if st == 'code' and info.get('code') and shown != info['code']:
                        shown = info['code']
                        url = info.get('url') or 'https://www.google.com/device'
                        if not url.startswith('http'):
                            url = 'https://' + url
                        label = (info.get('msg') or '').strip()
                        say('브라우저에서 계정을 고르고 [허용]을 누르세요' + (f'  ·  {label}' if label else ''), '#FFE082')
                        show_link(url, shown, label)
                    elif st == 'syncing':
                        say(info.get('msg') or '연결됨 · 구독 채널을 가져오는 중', '#A5D6A7')
                    elif st == 'done':
                        say('완료! ' + (info.get('msg') or 'Kodi에 YouTube 계정이 연결되었습니다'), '#A5D6A7')
                        return
                    elif st == 'error':
                        say(info.get('msg') or 'Kodi에서 오류가 났습니다', '#FF8A80')
                        return
            except Exception as e:
                self.debug_only_log('TV send error:\n' + traceback.format_exc())
                say('오류: ' + str(e)[:150], '#FF8A80')
            finally:
                busy['on'] = False
                self.after(0, lambda: send_btn.configure(state='normal', text='보내기') if win.winfo_exists() else None)

        def do_send():
            if busy['on']:
                return
            pin = pin_entry.get().strip()
            if not re.fullmatch(r'\d{4}', pin):
                say('코드는 숫자 4자리입니다.', '#FF8A80')
                return
            manual = addr_entry.get().strip() if addr_var.get() else ''
            if addr_var.get() and not parse_tv_address(manual):
                say('주소 형식이 올바르지 않습니다. 예: 192.168.0.111:8738', '#FF8A80')
                return
            busy['on'] = True
            send_btn.configure(state='disabled', text='보내는 중...')
            say('Kodi 찾는 중...')
            threading.Thread(target=work, args=(pin, manual), daemon=True).start()

        send_btn.configure(command=do_send)
        pin_entry.bind('<Return>', lambda e: do_send())
        pin_entry.focus_set()


if __name__ == '__main__':
    app = KodiYouTubeKeyGenApp()
    app.mainloop()
