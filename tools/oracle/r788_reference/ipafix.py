import re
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
