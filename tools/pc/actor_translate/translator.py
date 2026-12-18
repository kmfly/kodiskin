"""배우 소개 번역: 정리 → 문장 묶음 → 번역 → 검사 → 실패하면 더 잘게 나눠 다시."""
import re

CHUNK = 700          # 한 번에 번역할 영어 글자 수. 길면 뒷부분이 빠진다
MAX_SOURCE = 6000
MIN_RATIO = 0.30     # 한글 번역 글자 수 / 영어 글자 수

PROMPT = ("You are a professional English (en) to Korean (ko) translator. Your goal is to accurately convey "
          "the meaning and nuances of the original English text while adhering to Korean grammar, vocabulary, "
          "and cultural sensitivities.\nProduce only the Korean translation, without any additional "
          "explanations or commentary. Please translate the following English text into Korean:\n\n\n")

BOILERPLATE = (r"From Wikipedia,? the free encyclopedia[\.:]?",
               r"Description above (is )?from the Wikipedia .*?(full list of contributors on Wikipedia\.?|$)",
               r"Biography (above )?from Wikipedia.*?(\.|$)",
               r"\(?Source:? Wikipedia\)?\.?")
CHATTER = re.compile(r"귀하|질문|알려주신|다음과 같습니다|번역(문|본|하면|해 ?드|은 다음)|원문|영어 텍스트")
FOREIGN = re.compile(r"[Ͱ-ϿЀ-ԯ֐-ۿऀ-෿฀-໿က-႟"
                     r"Ⴀ-ჿ぀-ヿ㐀-䶿一-鿿�]")
ABBR = re.compile(r"(\b[A-Z]|\b(Mr|Mrs|Ms|Dr|St|Jr|Sr|Lt|Col|Gen|Sgt|Capt|vs|No|Vol|Mt|Prof|Rev|etc|e\.g|i\.e))\.$")


# 국제음성기호 전용 문자 (ø ð æ é 처럼 이름에도 쓰이는 라틴 문자는 제외)
IPA = "ˈˌːˑʔʃʒθŋɲɾɹɐɑɒɔəɛɜɪʊʌʏœɯɨʉβɣχʁħʕɕʑʂʐɬɮʎʝɟɢʀɴʋɰɸɦʍɥʡʢˤʼʲʷˠʶɡ\u0303\u0308\u030a\u031a\u0361\u0325\u032a\u031e\u031d\u0329\u032f"
# 스킨 글꼴에 없을 가능성이 큰 문자 (아랍·키릴·태국·히브리·인도계·아르메니아·그루지야·에티오피아·티피나그·그리스)
FOREIGN = re.compile("[\u0370-\u03ff\u0400-\u052f\u0530-\u058f\u0590-\u05ff\u0600-\u06ff\u0750-\u077f"
                     "\u0900-\u0dff\u0e00-\u0e7f\u10a0-\u10ff\u1200-\u137f\u2d30-\u2d7f\u0300-\u036f]")
SEG = re.compile(r"[\[/][^\[\]/\n]{1,120}?[\]/]")
LABEL = re.compile(r"(?:(?:[가-힣]{1,8}어|[A-Za-z]{2,15})(?:\s*발음)?|발음|pronunciation|IPA)\s*[:：]\s*$", re.I)

def strip_ipa(text):
    if not text or not (any(c in IPA for c in text) or FOREIGN.search(text)):
        return text
    out, pos = [], 0
    for m in SEG.finditer(text):
        seg = m.group(0)
        if not any(c in IPA for c in seg):
            continue
        before = text[pos:m.start()]
        before = LABEL.sub("", before)
        out.append(before)
        pos = m.end()
    out.append(text[pos:])
    t = "".join(out)
    # 남은 발음 표기(예: VUSH-i-KOF-skə): 괄호 안에서 그 기호가 든 항목만 지운다
    def clause(m):
        parts = re.split(r"([;,])", m.group(1))
        keep = [p for p in parts[0::2] if not any(c in IPA for c in p) and not FOREIGN.search(p)]
        return "(" + "; ".join(x.strip() for x in keep if x.strip()) + ")"
    t = re.sub(r"\(([^()]*)\)", lambda m: clause(m) if any(c in IPA for c in m.group(1)) or FOREIGN.search(m.group(1)) else m.group(0), t)
    # 남은 구두점 정리: "( ; 1975" -> "(1975", "( )" -> "", "이름 ( , " -> "이름 ("
    t = re.sub(r"\(\s*[;,]\s*", "(", t)
    t = re.sub(r"\s*[;,]\s*\)", ")", t)
    t = re.sub(r"\(\s*\)", "", t)
    t = re.sub(r"[;,]\s*[;,]", ";", t)
    t = re.sub(r"[ \t]{2,}", " ", t)
    t = re.sub(r"\s+([,.;)])", r"\1", t)
    t = re.sub(r"\(\s+", "(", t)
    return t


def clean(text):
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", str(text or "")).replace("\r", "")
    for p in BOILERPLATE:
        text = re.sub(p, "", text, flags=re.I | re.S)
    text = strip_ipa(text)
    text = "\n".join(" ".join(line.split()) for line in text.split("\n"))
    text = re.sub(r"\n{2,}", "\n\n", text).strip()
    if len(text) > MAX_SOURCE:
        text = text[:MAX_SOURCE].rsplit(". ", 1)[0] + "."
    return text


def sentences(paragraph):
    out = []
    for part in re.split(r"(?<=[\.!?])\s+(?=[\"'(\[A-Z0-9])", paragraph):
        if out and ABBR.search(out[-1]):
            out[-1] += " " + part
        elif part:
            out.append(part)
    return out


def chunks(paragraph, size=CHUNK):
    out = []
    for s in sentences(paragraph):
        if out and len(out[-1]) + len(s) < size:
            out[-1] += " " + s
        else:
            out.append(s)
    return out


def problem(en, ko):
    """번역에 문제가 있으면 이유, 없으면 ''."""
    ko = str(ko or "")
    hangul = len(re.findall("[가-힣]", ko))
    latin = len(re.findall("[A-Za-z]", ko))
    if not hangul:
        return "한글 없음"
    if set(FOREIGN.findall(ko)) - set(FOREIGN.findall(en)):
        return "다른 문자 섞임"
    if re.search(r"[가-힣][a-z]{3,}", ko):
        return "글자 깨짐"
    if len(en) > 120 and hangul < 0.2 * (hangul + latin):
        return "번역 안 됨"
    if len(en) > 120 and len(ko) < MIN_RATIO * len(en):
        return "누락"
    if CHATTER.search(ko) and not CHATTER.search(en):
        return "덧붙임"
    if len(ko) > 1.5 * len(en) + 60 or re.search(r"(.{12,}?)\1\1", ko):
        return "반복·덧붙임"
    return ""


def _piece(text, ask):
    for temperature in (0, 0.3, 0.6):
        ko = ask(text, temperature).strip()
        if not problem(text, ko):
            return ko
    parts = sentences(text)
    if len(parts) < 2:
        return None
    done = [_piece(p, ask) for p in parts]
    return None if None in done else " ".join(done)


def apply_terms(text, terms):
    """영어 작품명 → 한국 개봉명. 긴 것부터 바꾼다."""
    for en in sorted(terms, key=len, reverse=True):
        text = re.sub(r"(?<![\w'])%s(?![\w'])" % re.escape(en), terms[en].replace("\\", "\\\\"), text)
    return text


def translate_bio(english, ask, name_en="", name_ko="", terms=None):
    """성공하면 한글 소개, 한 곳이라도 실패하면 None. ask(영어 조각, temperature) 는 번역 모델 호출."""
    text = clean(english)
    if not text:
        return ""
    if name_en and name_ko and re.search("[가-힣]", name_ko):
        text = text.replace(name_en, name_ko)
        en_parts, ko_parts = name_en.split(), name_ko.split()
        if len(en_parts) == len(ko_parts) > 1 and len(en_parts[-1]) >= 4:
            text = re.sub(r"\b%s\b" % re.escape(en_parts[-1]), ko_parts[-1], text)
    text = apply_terms(text, terms or {})
    paragraphs = []
    for paragraph in text.split("\n\n"):
        done = [_piece(c, ask) for c in chunks(paragraph.replace("\n", " "))]
        if None in done:
            return None
        paragraphs.append(" ".join(done))
    return "\n\n".join(paragraphs)
