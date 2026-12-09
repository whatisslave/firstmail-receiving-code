#!/usr/bin/env python3
"""Read the newest Mail INBOX message and extract a six-digit code."""

import email
import hashlib
import hmac
import imaplib
import os
import re
import ssl
import sys
from email import policy
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

IMAP_HOST = "mail.puedemail.com"
IMAP_PORT = 143
IMAP_FOLDER = "INBOX"
TIMEOUT = 20


def tr(text):
    """Return a UTF-8 user-facing message unchanged."""
    return text


class HTMLTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []

    def handle_data(self, data):
        if data and data.strip():
            self.parts.append(data.strip())

    def text(self):
        return "\n".join(self.parts)


# SHA-256 of the exact server certificate shown by Thunderbird and supplied
# by the user. The certificate is for *.firstmail.ltd, while the IMAP host is
# mail.puedemail.com, so normal hostname/CA validation fails. We therefore
# pin this exact leaf certificate and fail closed on any other certificate.
PINNED_CERT_SHA256 = (
    "82453002306F4F902D5923CE35D02B85CDDE57730C23F263268C5B42DEF44EA5"
)


def make_ssl_context():
    """Create an encrypted TLS context; peer identity is checked by exact pin."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    return context


def starttls_with_pin(client, context):
    """Negotiate STARTTLS and verify the peer's exact SHA-256 certificate pin."""
    status, response = client.starttls(ssl_context=context)
    if status != "OK":
        raise ssl.SSLError("IMAP server did not accept STARTTLS")

    cert_der = client.sock.getpeercert(binary_form=True)
    if not cert_der:
        raise ssl.SSLError("IMAP server did not provide a peer certificate")

    actual = hashlib.sha256(cert_der).hexdigest().upper()
    if not hmac.compare_digest(actual, PINNED_CERT_SHA256):
        raise ssl.SSLError(
            "TLS certificate pin mismatch. Expected SHA-256: {}. "
            "Received SHA-256: {}. Credentials were not sent.".format(
                PINNED_CERT_SHA256, actual
            )
        )
    return status, response


def check_tls(context, log_fn=print):
    """Verify STARTTLS and the pinned certificate before prompting for credentials."""
    client = None
    try:
        client = imaplib.IMAP4(IMAP_HOST, IMAP_PORT, timeout=TIMEOUT)
        starttls_with_pin(client, context)
        if log_fn:
            log_fn(tr("Сертификат сервера совпадает с подтверждённым отпечатком SHA-256."))
    except ssl.SSLError as exc:
        if log_fn:
            log_fn(tr("ОШИБКА TLS: проверка сертификата не пройдена."))
            log_fn(str(exc))
            log_fn(tr("Пароль не запрашивался и не отправлялся."))
        raise
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def get_windows_clipboard_text():
    """Return CF_UNICODETEXT from the Windows clipboard, or None on failure."""
    if os.name != "nt":
        return None

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = ctypes.c_void_p
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
    kernel32.GlobalUnlock.restype = wintypes.BOOL

    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(13)  # CF_UNICODETEXT
        if not handle:
            return None
        pointer = kernel32.GlobalLock(handle)
        if not pointer:
            return None
        try:
            return ctypes.wstring_at(pointer)
        finally:
            kernel32.GlobalUnlock(handle)
    except Exception:
        return None
    finally:
        user32.CloseClipboard()


def paste_clipboard(buffer):
    """Paste the first clipboard line into the visible console input."""
    clipboard_text = get_windows_clipboard_text()
    if clipboard_text is None:
        print("\n[Clipboard is unavailable. Use right-click paste or type manually.]", flush=True)
        return

    clipboard_text = clipboard_text.replace("\r\n", "\n").replace("\r", "\n")
    clipboard_text = clipboard_text.split("\n", 1)[0]
    for character in clipboard_text:
        if character.isprintable():
            buffer.append(character)
            sys.stdout.write(character)
    sys.stdout.flush()


def read_visible_input(prompt):
    """Read visible input and handle Ctrl+V / Insert on Windows consoles."""
    sys.stdout.write(prompt)
    sys.stdout.flush()

    if os.name != "nt":
        return input()

    import msvcrt

    buffer = []
    while True:
        character = msvcrt.getwch()

        if character in ("\r", "\n"):
            break
        if character == "\x03":
            raise KeyboardInterrupt
        if character == "\b":
            if buffer:
                buffer.pop()
                sys.stdout.write("\b \b")
                sys.stdout.flush()
            continue
        if character == "\x16":  # Ctrl+V when the terminal sends the key to the app
            paste_clipboard(buffer)
            continue
        if character in ("\x00", "\xe0"):
            scan_code = msvcrt.getwch()
            if scan_code == "\x52":  # Insert / Shift+Insert
                paste_clipboard(buffer)
            continue
        if character.isprintable():
            buffer.append(character)
            sys.stdout.write(character)
            sys.stdout.flush()

    sys.stdout.write("\n")
    sys.stdout.flush()
    return "".join(buffer)


def decode_header_value(value):
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return str(value)


def decode_part(part):
    try:
        content = part.get_content()
        if isinstance(content, str):
            return content
        if isinstance(content, bytes):
            return content.decode(part.get_content_charset() or "utf-8", errors="replace")
    except Exception:
        pass

    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def get_message_parts(message):
    plain_parts = []
    html_parts = []
    for part in message.walk():
        if part.is_multipart() or part.get_content_disposition() == "attachment":
            continue
        content_type = part.get_content_type().lower()
        if content_type == "text/plain":
            plain_parts.append(decode_part(part))
        elif content_type == "text/html":
            html_parts.append(decode_part(part))

    plain_text = "\n".join(plain_parts).strip() if plain_parts else ""
    html_text = "\n".join(html_parts).strip() if html_parts else ""

    if plain_text:
        text = plain_text
    elif html_text:
        parser = HTMLTextParser()
        try:
            parser.feed(html_text)
        except Exception:
            parser.parts.append(re.sub(r"<[^>]+>", " ", html_text))
        text = parser.text().strip()
    else:
        text = ""

    return text, html_text


def get_message_text(message):
    text, _ = get_message_parts(message)
    return text


def find_six_digit_code(text):
    pattern = re.compile(r"(?<![0-9])([0-9](?:[ \t-]?[0-9]){5})(?![0-9])")
    keywords = (
        "verification", "verify", "security", "login", "one-time", "one time",
        "passcode", "otp", "authentication", "confirmation", "confirm", "code",
        "\u043a\u043e\u0434", "\u043f\u043e\u0434\u0442\u0432\u0435\u0440\u0436\u0434\u0435\u043d",
        "\u043f\u0440\u043e\u0432\u0435\u0440\u043e\u0447\u043d", "\u0432\u0445\u043e\u0434\u0430",
    )
    candidates = []
    for match in pattern.finditer(text or ""):
        code = re.sub(r"[^0-9]", "", match.group(1))
        context = text[max(0, match.start() - 90):min(len(text), match.end() + 90)].lower()
        candidates.append((any(word in context for word in keywords), match.start(), code))
    for contextual, _, code in candidates:
        if contextual:
            return code
    return candidates[0][2] if candidates else None


EMAIL_RE = re.compile(r"^[^@\s:]+@[^@\s:]+\.[^@\s:]+$")


def parse_credentials(raw):
    if not raw or ":" not in raw:
        raise ValueError(tr("Неверный формат. Ожидается email:password."))
    cleaned = raw.strip()
    if "\n" in cleaned or "\r" in cleaned:
        raise ValueError(tr("Неверный формат. Ожидается одна строка email:password."))
    address, password = cleaned.split(":", 1)
    address = address.strip()
    if not EMAIL_RE.match(address) or not password or any(ch.isspace() for ch in password):
        raise ValueError(tr("Неверный формат. Ожидается email:password."))
    return address, password


def connect_imap_session(address, password, context, log_fn=None):
    """Open an IMAP connection, verify STARTTLS pin once, and log in."""
    client = imaplib.IMAP4(IMAP_HOST, IMAP_PORT, timeout=TIMEOUT)
    try:
        starttls_with_pin(client, context)
        if log_fn:
            log_fn(tr("Сертификат сервера совпадает с подтверждённым отпечатком SHA-256."))
        client.login(address, password)
        return client
    except Exception:
        try:
            client.logout()
        except Exception:
            pass
        raise


def fetch_latest_with_uid_from_client(client):
    """Fetch the newest message (and its UID) from INBOX using an open IMAP client."""
    status, _ = client.select(IMAP_FOLDER, readonly=True)
    if status != "OK":
        raise RuntimeError(tr("Не удалось открыть папку INBOX."))
    status, search_data = client.uid("search", None, "ALL")
    if status != "OK":
        raise RuntimeError(tr("Не удалось выполнить поиск писем в INBOX."))
    if not search_data or not search_data[0]:
        return None
    latest_uid = search_data[0].split()[-1]
    uid_str = latest_uid.decode("ascii", errors="replace") if isinstance(latest_uid, bytes) else str(latest_uid)
    status, fetch_data = client.uid("fetch", latest_uid, "(BODY.PEEK[])")
    if status != "OK":
        raise RuntimeError(tr("Не удалось загрузить последнее письмо."))
    raw_message = next(
        (
            item[1]
            for item in fetch_data
            if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes)
        ),
        None,
    )
    if raw_message is None:
        raise RuntimeError(tr("Сервер не вернул содержимое последнего письма."))
    message = email.message_from_bytes(raw_message, policy=policy.default)
    subject = decode_header_value(message.get("Subject", ""))
    sender = decode_header_value(message.get("From", ""))
    date_text = message.get("Date", "")
    try:
        parsed_date = parsedate_to_datetime(date_text)
        if parsed_date:
            date_text = parsed_date.astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
    except Exception:
        pass
    body_text, html_text = get_message_parts(message)
    code = find_six_digit_code(subject + "\n" + body_text)
    return uid_str, subject, sender, date_text, code, body_text, html_text


def fetch_latest_from_client(client):
    res = fetch_latest_with_uid_from_client(client)
    if res is None:
        raise RuntimeError(tr("Папка INBOX пуста или сервер не вернул письма."))
    _, subject, sender, date_text, code, body_text, html_text = res
    return subject, sender, date_text, code, body_text, html_text


def read_latest_message_with_html(address, password, context):
    client = None
    try:
        client = connect_imap_session(address, password, context)
        return fetch_latest_from_client(client)
    finally:
        if client is not None:
            try:
                client.logout()
            except Exception:
                pass


def read_latest_message_full(address, password, context):
    subject, sender, date_text, code, body_text, _ = read_latest_message_with_html(
        address, password, context
    )
    return subject, sender, date_text, code, body_text


def read_latest_message(address, password, context):
    subject, sender, date_text, code, _, _ = read_latest_message_with_html(
        address, password, context
    )
    return subject, sender, date_text, code


def main():
    if sys.version_info < (3, 9):
        print(tr("Требуется Python 3.9 или новее."))
        return 1

    context = make_ssl_context()
    if len(sys.argv) > 1 and sys.argv[1] == "--check-tls":
        print("Checking TLS: {}:{}...".format(IMAP_HOST, IMAP_PORT))
        try:
            check_tls(context)
        except imaplib.IMAP4.error as exc:
            print("IMAP/STARTTLS error: " + str(exc))
            return 1
        except (OSError, ssl.SSLError, TimeoutError) as exc:
            print("TLS check failed: " + str(exc))
            return 1
        print("STARTTLS certificate verified.")
        return 0

    print(tr("Проверка защищённого соединения с {}:{}...").format(IMAP_HOST, IMAP_PORT))
    try:
        check_tls(context)
    except ssl.SSLCertVerificationError:
        return 1
    except imaplib.IMAP4.error as exc:
        print(tr("Ошибка IMAP/STARTTLS: ") + str(exc))
        print(tr("Пароль не запрашивался и не отправлялся."))
        return 1
    except (OSError, ssl.SSLError, TimeoutError) as exc:
        print(tr("Не удалось проверить соединение: ") + str(exc))
        print(tr("Пароль не запрашивался и не отправлялся."))
        return 1

    print(tr("STARTTLS установлен; отпечаток сертификата совпал."))
    try:
        raw_credentials = read_visible_input(tr("Введите email:password (видимый ввод; Ctrl+V / Shift+Insert): "))
        address, password = parse_credentials(raw_credentials)
    except KeyboardInterrupt:
        print("\n" + tr("Отменено пользователем."))
        return 130
    except ValueError as exc:
        print(tr("Ошибка ввода: ") + str(exc))
        return 2
    finally:
        raw_credentials = None

    print(tr("Подключение к IMAP и получение последнего письма..."))
    try:
        subject, sender, date_text, code = read_latest_message(address, password, context)
    except ssl.SSLCertVerificationError as exc:
        print(tr("Ошибка TLS при подключении к IMAP: ") + str(exc))
        print(tr("Проверьте сертификат сервера. Не вводите пароль повторно до исправления TLS."))
        return 1
    except imaplib.IMAP4.error as exc:
        print(tr("Ошибка входа/чтения IMAP: ") + str(exc))
        print(tr("Проверьте адрес, пароль и доступ по IMAP."))
        return 1
    except (OSError, ssl.SSLError, TimeoutError) as exc:
        print(tr("Ошибка соединения: ") + str(exc))
        return 1
    except Exception as exc:
        print(tr("Ошибка: ") + str(exc))
        return 1
    finally:
        password = None
        raw_credentials = None

    print("\n" + tr("Последнее письмо:"))
    print(tr("Тема: ") + (subject or "(без темы)"))
    print(tr("От: ") + (sender or "(неизвестный отправитель)"))
    print(tr("Дата: ") + (date_text or "(неизвестна)"))
    if code:
        print("\n" + tr("ШЕСТИЗНАЧНЫЙ КОД: ") + code)
    else:
        print("\n" + tr("В последнем письме из INBOX не найден шестизначный код."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
