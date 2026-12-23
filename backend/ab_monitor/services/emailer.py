"""服务端邮箱(SMTP)与邮箱绑定验证码。

配置保存在 app_settings services 段(email_smtp_*), 密码与 qB 密码同语义
(留空=不修改, public 视图只暴露 _set 标志)。验证码走 repository cache
namespace, 自带 expires_at; 发送失败给出可操作的中文错误。
"""

from __future__ import annotations

import hashlib
import re
import secrets
import smtplib
from dataclasses import dataclass
from email.header import Header
from email.message import Message
from email.mime.text import MIMEText
from email.utils import formataddr
from typing import Any

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")
CODE_RE = re.compile(r"^[0-9]{6}$")

CODE_TTL_SECONDS = 600
CODE_MAX_ATTEMPTS = 5
SEND_COOLDOWN_SECONDS = 40
ADDRESS_HOURLY_LIMIT = 5

SECURITY_MODES = ("ssl", "starttls", "none")


class EmailerError(RuntimeError):
    """用户可见的邮箱功能错误(中文, 可直接展示)。"""


@dataclass(frozen=True)
class EmailConfig:
    host: str
    port: int
    username: str
    password: str
    security: str
    from_address: str
    from_name: str

    @property
    def configured(self) -> bool:
        return bool(self.host and self.port and self.from_address and self.security in SECURITY_MODES)


def email_config_from(services: dict[str, Any]) -> EmailConfig:
    services = services if isinstance(services, dict) else {}
    username = str(services.get("email_smtp_username") or "").strip()
    security = str(services.get("email_smtp_security") or "ssl").strip().lower()
    if security not in SECURITY_MODES:
        security = "ssl"
    default_port = 465 if security == "ssl" else 587 if security == "starttls" else 25
    try:
        port = int(services.get("email_smtp_port") or 0)
    except (TypeError, ValueError):
        port = 0
    from_address = str(services.get("email_from_address") or username).strip().lower()
    return EmailConfig(
        host=str(services.get("email_smtp_host") or "").strip(),
        port=port or default_port,
        username=username,
        password=str(services.get("email_smtp_password") or ""),
        security=security,
        from_address=from_address,
        from_name=str(services.get("email_from_name") or "小寻").strip() or "小寻",
    )


def normalize_email(value: str) -> str:
    email = str(value or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise EmailerError("邮箱格式无效，请检查后重试")
    if len(email) > 254:
        raise EmailerError("邮箱地址过长")
    return email


def mask_email(address: str) -> str:
    address = str(address or "")
    if "@" not in address:
        return ""
    local, domain = address.split("@", 1)
    visible = local[:1] or "*"
    return f"{visible}***@{domain}"


def generate_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def hash_code(email: str, code: str) -> str:
    # 域分隔 + 小写邮箱归一, 防止不同账户同码互撞; 只存哈希不存明文。
    return hashlib.sha256(f"aniplayer-email-verify\n{email.lower()}\n{code}".encode()).hexdigest()


def send_email(config: EmailConfig, to_address: str, subject: str, body: str, html_body: str | None = None) -> None:
    if not config.configured:
        raise EmailerError("服务端尚未配置发件邮箱，请联系管理员先完成 SMTP 配置")
    if html_body:
        # 图文邮件: multipart/alternative(纯文本兜底 + HTML 排版), 客户端按能力选渲染。
        from email.mime.multipart import MIMEMultipart

        message: Message = MIMEMultipart("alternative")
        message.attach(MIMEText(body, "plain", "utf-8"))
        html_part = MIMEText(html_body, "html", "utf-8")
        html_part.add_header("Content-Transfer-Encoding", "base64")
        message.attach(html_part)
    else:
        message = MIMEText(body, "plain", "utf-8")
    message["Subject"] = Header(subject, "utf-8").encode()
    message["From"] = formataddr((str(Header(config.from_name, "utf-8")), config.from_address))
    message["To"] = to_address
    try:
        _smtp_send_once(config, to_address, message)
    except smtplib.SMTPAuthenticationError:
        # 163 等服务商偶发首次认证瞬时拒绝(重连即成功), 重试一次再定性。
        try:
            import time as _time

            _time.sleep(1.0)
            _smtp_send_once(config, to_address, message)
        except smtplib.SMTPAuthenticationError as exc:
            raise EmailerError("发件邮箱账号或密码被 SMTP 服务器拒绝，请检查服务端邮箱配置") from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise EmailerError(f"验证码邮件发送失败（{type(exc).__name__}），请稍后重试或联系管理员") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise EmailerError(f"验证码邮件发送失败（{type(exc).__name__}），请稍后重试或联系管理员") from exc


def _smtp_send_once(config: EmailConfig, to_address: str, message: Message) -> None:
    client: smtplib.SMTP
    if config.security == "ssl":
        client = smtplib.SMTP_SSL(config.host, config.port, timeout=20)
    else:
        client = smtplib.SMTP(config.host, config.port, timeout=20)
    with client:
        if config.security == "starttls":
            client.starttls()
        if config.username or config.password:
            client.login(config.username, config.password)
        client.sendmail(config.from_address, [to_address], message.as_string())


def verification_email_body(code: str, minutes: int, seed: str = "") -> tuple[str, str, str]:
    from .email_templates import verification_code_email_rich

    return verification_code_email_rich(code, minutes, seed)
