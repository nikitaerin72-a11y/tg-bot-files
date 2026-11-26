import json
import mimetypes
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class TelegramError(Exception):
    def __init__(self, code, description, retry_after=0):
        super().__init__(f"Telegram API {code}: {description}")
        self.code = code
        self.retry_after = retry_after


class Telegram:
    def __init__(self, token):
        self.url = f"https://api.telegram.org/bot{token}/"

    def call(self, method, *, upload=None, **fields):
        if upload:
            field, path = upload
            boundary = uuid.uuid4().hex
            parts = []
            for key, value in fields.items():
                if not isinstance(value, str):
                    value = json.dumps(value, ensure_ascii=False)
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"'
                    f'\r\n\r\n{value}\r\n'.encode()
                )
            path = Path(path)
            mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            parts.extend([
                f'--{boundary}\r\nContent-Disposition: form-data; name="{field}";'
                f' filename="{path.name}"\r\nContent-Type: {mime}\r\n\r\n'.encode(),
                path.read_bytes(),
                f"\r\n--{boundary}--\r\n".encode(),
            ])
            body = b"".join(parts)
            content_type = f"multipart/form-data; boundary={boundary}"
        else:
            body = json.dumps(fields, ensure_ascii=False).encode()
            content_type = "application/json"
        request = Request(self.url + method, data=body, headers={"Content-Type": content_type})
        try:
            with urlopen(request, timeout=max(15, fields.get("timeout", 0) + 10)) as response:
                payload = json.load(response)
        except HTTPError as error:
            try:
                payload = json.load(error)
            except (ValueError, OSError):
                raise TelegramError(error.code, "ответ сервера недоступен") from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise TelegramError(0, "связь с Telegram недоступна") from None
        if not payload.get("ok"):
            raise TelegramError(
                payload.get("error_code", 0),
                payload.get("description", "неизвестная ошибка"),
                payload.get("parameters", {}).get("retry_after", 0),
            )
        return payload["result"]
