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


def clean(text):
    text = re.sub(r"[\u200b-\u200f\u2060\ufeff]", "", str(text or "")).replace("\r", "")
    for p in BOILERPLATE:
        text = re.sub(p, "", text, flags=re.I | re.S)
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
