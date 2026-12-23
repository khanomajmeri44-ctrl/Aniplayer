"""Conservative checks for material that could become visible to every account."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from .limits import AGENT_MEMORY_MAX_CHARS, AGENT_MEMORY_NOTE_MAX_CHARS
from .presentation import _redact_sensitive_text

# A path component may itself contain spaces. Stop at a clause boundary
# rather than publishing the rest of a directory name as ordinary text.
_LOCAL_PATH = re.compile(
    r"(?:/(?:vol(?:ume)?s?\d*|mnt|home|users|opt|srv|media|root|var|etc|tmp|usr|data|config|app)/"
    r"|(?<![a-z0-9])[a-z]:[\\/]|\\\\)[^，。！？；,;]*",
    re.IGNORECASE,
)

# Evaluate identifiers against the original word boundaries. Joining all
# words here would turn an ordinary sentence into an opaque account key.
_IDENTIFIER = re.compile(
    r"[a-z0-9_-]{24,}|(?:\d[\s().+-]*){8}|(?:\d{1,3}\.){3}\d{1,3}|(?:[0-9a-f]{0,4}:){3,}[0-9a-f]{0,4}",
    re.IGNORECASE,
)

# Field names, contact methods and account terms may be split by whitespace
# or inconspicuous Unicode characters. Keep this check independent of locale.
_PRIVATE_FIELD = re.compile(
    r"@|://|(?:magnet|mailto|tel|data|file):|www\.|"
    r"口令|密[码碼钥鑰]|秘[钥鑰]|[验驗][证證][码碼]|令牌|私[钥鑰]|凭据|憑證|邀[请請][码碼]|"
    r"[账帐賬帳][号號户戶]|用[户戶]名|使用者名|[设設][备備]|[昵暱][称稱]|"
    r"[邮郵]箱|[邮郵]件地址|[电電][话話]|手[机機][号號]|身[份分][证證]|微信|住址|住在|"
    r"[联聯][系絡]方式|(?:通[讯訊]|家庭|居住|工作|收件|寄件)地址|真[实實]姓名|[实實]名[认認][证證]|"
    r"ユーザ[ー]?名|アカウント|パスワード|暗証番号|認証コード|秘密鍵|トークン|"
    r"メールアドレス|電話番号|連絡先|生年月日|本名|氏名|住所|住んで|"
    r"(?:api|access|private|secret)[-_]?key|auth(?:orization)?[:=]|bearer|password|passwd|passcode|token|secret|"
    r"session[-_]?id|cookie|username|e-?mail|phone|user[-_]?id|contact(?:number|details)|dateofbirth",
    re.IGNORECASE,
)
_PERSONAL_CONTEXT = re.compile(
    r"(?:用[户戶]|使用者|[观觀][众眾]|[访訪]客|客[户戶]|[会會][员員]|"
    r"[这這]位|对方|對方|他|她|我|ユーザー?|利用者|視聴者|会員|私|僕|彼女?|ゲスト)"
    r".{0,24}?(?:偏好|喜[欢歡]|[爱愛]看|更吃|叫做?|名叫|名字|姓名|家住|地址|生日|"
    r"[计計][划劃]|工作在|正在追|想看|[习習][惯慣]|[讨討][厌厭]|"
    r"[说說]|告[诉訴]|留言|[写寫]道|提到|透露|[传傳][来來送]|原[话話]|[讯訊]息|"
    r"言った|話した|書いた|メッセージ|名前|好き|好[むみん]|お気に入り|嫌い|見たい|視聴中|誕生日|勤務先|職場|予定)"
)
_ENGLISH_CONTEXT = re.compile(
    r"\b(?:user|viewer|guest|member|he|she|they|i)\s+(?:prefer|like|love|live|work|watch|want|hate)\w*\b|"
    r"\b(?:user|viewer|guest|member|he|she|they)\s+(?:(?:just|also|recently|once)\s+)?"
    r"(?:said|told|shared|mentioned|wrote|asked|explained|reported|replied)\b|"
    r"\b(?:user|viewer|guest|member)\s*[:=]|"
    r"\b(?:my|his|her|their|your|(?:user|viewer|guest|member)['’]s)\s+"
    r"(?:(?:real|full|first|last|home|street|postal|personal|work|mailing)\s+)?"
    r"(?:name|nickname|address|location|birthday|favou?rite|account|id|job|preferences?|schedule|(?:chat )?message)\b|"
    r"\b(?:name|nickname|address|birthday|account|login|contact)\s*[:=]|"
    r"\b(?:call me|my friends call me|i am called)\b",
    re.IGNORECASE,
)


def _fragmented_identifier(text: str) -> bool:
    # A copied code may be split into groups. Do not concatenate arbitrary
    # words or independent episode numbers across an entire paragraph.
    groups = re.findall(r"[a-zA-Z0-9_-]+|[^a-zA-Z0-9_ -]+", text)
    length = digits = 0
    for group in groups:
        if not re.fullmatch(r"[a-zA-Z0-9_-]+", group) or not any(c.isdigit() for c in group):
            length = digits = 0
            continue
        length += len(group)
        digits += sum(c.isdigit() for c in group)
        if length >= 24 and digits >= 4:
            return True
    return False


def shared_note(raw: Any) -> str:
    """Use one projection for new notes and existing entries in any UI language."""
    if not isinstance(raw, str) or len(raw) > AGENT_MEMORY_MAX_CHARS:
        return ""
    normalized = unicodedata.normalize("NFKC", raw)
    plain = "".join(c for c in normalized if c.isspace() or unicodedata.category(c)[0] != "C")
    note = " ".join(plain.split())
    note = _redact_sensitive_text(_LOCAL_PATH.sub("[本地路径]", note))
    check = note.replace("[内网地址]", "").replace("[本地路径]", "")
    compact = check.replace(" ", "")
    if (_PRIVATE_FIELD.search(compact) or _PERSONAL_CONTEXT.search(compact)
            or _ENGLISH_CONTEXT.search(check) or _IDENTIFIER.search(check) or _fragmented_identifier(check)):
        return ""
    note = note[:AGENT_MEMORY_NOTE_MAX_CHARS].strip()
    return note if len(note) >= 4 else ""
