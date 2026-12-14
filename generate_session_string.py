import argparse
import asyncio
import getpass
import os
import re
import sys

from dotenv import load_dotenv
from telethon import TelegramClient, functions
from telethon.errors import (
    ApiIdInvalidError,
    FloodWaitError,
    PasswordHashInvalidError,
    PhoneCodeEmptyError,
    PhoneCodeExpiredError,
    PhoneCodeInvalidError,
    PhoneNumberBannedError,
    PhoneNumberInvalidError,
    PhoneNumberUnoccupiedError,
    SessionPasswordNeededError,
)
from telethon.sessions import StringSession

_CODE_TYPE_HINTS = {
    "SentCodeTypeApp": "the Telegram app (service message from the 'Telegram' chat, not SMS)",
    "SentCodeTypeSms": "SMS",
    "SentCodeTypeCall": "a phone call that reads the code out loud",
    "SentCodeTypeFlashCall": "a flash call (last digits of the caller ID)",
    "SentCodeTypeMissedCall": "a missed call (last digits of the caller ID)",
    "SentCodeTypeFragmentSms": "an SMS sent through Fragment",
    "SentCodeTypeEmailCode": "email",
    "SentCodeTypeFirebaseSms": "Firebase (SMS or Google)",
    "SentCodeTypeSmsWord": "SMS (the code is a word)",
    "SentCodeTypeSmsPhrase": "SMS (the code is a phrase)",
}


def _required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value


def _normalize_phone(raw: str) -> str:
    cleaned = re.sub(r"[^0-9+]", "", raw.strip())
    digits = cleaned[1:] if cleaned.startswith("+") else cleaned
    if not digits.isdigit() or not 7 <= len(digits) <= 15:
        raise ValueError(
            f"Invalid phone number: {raw!r}. Use international format, e.g. +14104388127."
        )
    return "+" + digits


def _describe_code_type(sent_code) -> str:
    type_name = type(sent_code.type).__name__
    return _CODE_TYPE_HINTS.get(type_name, type_name)


def _describe_next_type(sent_code) -> str | None:
    next_type = getattr(sent_code, "next_type", None)
    if next_type is None:
        return None
    return _CODE_TYPE_HINTS.get(type(next_type).__name__, type(next_type).__name__)


async def _prompt(message: str) -> str:
    return await asyncio.to_thread(input, message)


def _print_qr(url: str) -> None:
    try:
        import qrcode
    except ImportError:
        print("Install the QR renderer: python -m pip install qrcode")
        print(f"Login URL: {url}")
        return
    code = qrcode.QRCode(border=2)
    code.add_data(url)
    code.make(fit=True)
    matrix = code.get_matrix()
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    white_bg, black_fg, reset = "\x1b[47m", "\x1b[30m", "\x1b[0m"
    try:
        for row in matrix:
            print(
                white_bg
                + black_fg
                + "".join("\u2588\u2588" if cell else "  " for cell in row)
                + reset
            )
    except UnicodeEncodeError:
        print("(Unicode blocks unavailable, falling back to ASCII QR)")
        for row in matrix:
            print("".join("##" if cell else "  " for cell in row))


async def _prompt_secret(message: str) -> str:
    try:
        return await asyncio.to_thread(getpass.getpass, message)
    except Exception:
        return await asyncio.to_thread(input, message)


async def _resend_code(client: TelegramClient, phone: str, sent_code):
    """Ask Telegram to resend the code. Telegram may switch the delivery channel."""
    try:
        result = await client(
            functions.auth.ResendCodeRequest(
                phone_number=phone, phone_code_hash=sent_code.phone_code_hash
            )
        )
    except PhoneCodeExpiredError:
        return await client.send_code_request(phone)
    if type(result).__name__ == "SentCodeSuccess":
        return sent_code
    return result


async def _sign_in_with_password(client: TelegramClient, max_attempts: int = 3) -> None:
    for attempt in range(1, max_attempts + 1):
        password = await _prompt_secret(
            f"Two-step verification password (attempt {attempt}/{max_attempts}): "
        )
        if not password:
            print("Empty password, try again.")
            continue
        try:
            await client.sign_in(password=password)
            return
        except PasswordHashInvalidError:
            print("Wrong two-step verification password.")
    raise RuntimeError("No valid two-step verification password entered; session not generated.")


async def _sign_in_with_code(
    client: TelegramClient, phone: str, sent_code, max_attempts: int
) -> None:
    for attempt in range(1, max_attempts + 1):
        code = (
            await _prompt(
                f"Please enter the code you received (attempt {attempt}/{max_attempts}, "
                "or press Enter to resend): "
            )
        ).strip()
        code = re.sub(r"[\s\-]", "", code)
        if not code:
            print("Resending the code. Telegram may use a different channel this time...")
            sent_code = await _resend_code(client, phone, sent_code)
            print(f"Code delivered via: {_describe_code_type(sent_code)}")
            next_hint = _describe_next_type(sent_code)
            if next_hint:
                print(f"Next resend can arrive via: {next_hint}")
            if sent_code.timeout:
                print(f"Wait at least {sent_code.timeout} s before the next resend.")
            continue
        try:
            await client.sign_in(phone=phone, code=code, phone_code_hash=sent_code.phone_code_hash)
            return
        except SessionPasswordNeededError:
            await _sign_in_with_password(client)
            return
        except PhoneCodeEmptyError:
            print("Telegram rejected an empty code. Try again.")
        except PhoneCodeInvalidError:
            print("Invalid code. Check the digits, or wait for the next Telegram message.")
        except PhoneCodeExpiredError:
            print("Code expired. Requesting a new code...")
            sent_code = await client.send_code_request(phone)
            print(f"New code delivered via: {_describe_code_type(sent_code)}")
    raise RuntimeError("No valid login code entered; session not generated.")


async def _qr_login(client: TelegramClient, max_refreshes: int = 5) -> None:
    qr = await client.qr_login()
    for attempt in range(1, max_refreshes + 1):
        print(f"\nQR login token {attempt}/{max_refreshes}. Scan it with the Telegram app:")
        print("Settings > Devices > Link Desktop Device, then point the camera here.")
        _print_qr(qr.url)
        try:
            await qr.wait()
            return
        except asyncio.TimeoutError:
            print("QR expired. Generating a new one...")
            await qr.recreate()
        except SessionPasswordNeededError:
            await _sign_in_with_password(client)
            return
    raise RuntimeError("QR login not completed; session not generated.")


async def _generate(phone: str, resend_first: bool, max_attempts: int, use_qr: bool) -> str:
    load_dotenv()
    api_id = int(_required_env("API_ID"))
    api_hash = _required_env("API_HASH")

    if not use_qr and not phone:
        phone = await _prompt(
            "Please enter your phone (international format, e.g. +14104388127): "
        )
    if not use_qr:
        phone = _normalize_phone(phone)

    client = TelegramClient(StringSession(), api_id, api_hash)
    await client.connect()
    try:
        if await client.is_user_authorized():
            return client.session.save()

        if use_qr:
            await _qr_login(client)
            if not await client.is_user_authorized():
                raise RuntimeError("QR login finished without an authorized session.")
            return client.session.save()

        sent_code = await client.send_code_request(phone)
        print(f"Login code requested for {phone}.")
        print(f"Telegram delivered it via: {_describe_code_type(sent_code)}")
        if type(sent_code.type).__name__ == "SentCodeTypeApp":
            print(
                "Open Telegram on an already logged-in device. The code is a message "
                "in the chat named 'Telegram'. Telegram does not send an SMS by default."
            )
        next_hint = _describe_next_type(sent_code)
        if next_hint:
            print(f"A resend can arrive via: {next_hint}")
        if sent_code.timeout:
            print(f"Wait at least {sent_code.timeout} s before another code request.")

        if resend_first:
            sent_code = await _resend_code(client, phone, sent_code)
            print(f"Resent. Code delivered via: {_describe_code_type(sent_code)}")

        await _sign_in_with_code(client, phone, sent_code, max_attempts)
        if not await client.is_user_authorized():
            raise RuntimeError("Login finished without an authorized session.")
        return client.session.save()
    finally:
        await client.disconnect()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a Telethon StringSession for the Telegram copier."
    )
    parser.add_argument(
        "--phone",
        default=os.getenv("TELEGRAM_PHONE", ""),
        help="Phone number in international format. Defaults to TELEGRAM_PHONE.",
    )
    parser.add_argument(
        "--resend",
        "--sms",
        dest="resend",
        action="store_true",
        help=(
            "Immediately resend the code so Telegram can switch the delivery channel. "
            "Telegram removed force-SMS, so --sms is an alias and no longer forces SMS."
        ),
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=3,
        help="How many times to ask for the login code (default: 3).",
    )
    parser.add_argument(
        "--qr",
        action="store_true",
        help=(
            "Log in by scanning a QR code with the already logged-in Telegram app. "
            "Use this when no login code ever arrives."
        ),
    )
    args = parser.parse_args()

    print("Starting Telegram login flow for StringSession generation...")
    print("Enter phone/code/2FA details when prompted.")
    print(
        "If no code arrives, run with --qr and scan the QR code from the Telegram app."
    )

    try:
        session_string = asyncio.run(
            _generate(args.phone, args.resend, args.max_attempts, args.qr)
        )
    except KeyboardInterrupt:
        print("\nCancelled by user.")
        return 1
    except FloodWaitError as exc:
        print(f"Error: Telegram flood wait. Retry in {exc.seconds} seconds.")
        return 1
    except (
        ApiIdInvalidError,
        PhoneNumberInvalidError,
        PhoneNumberBannedError,
        PhoneNumberUnoccupiedError,
    ) as exc:
        print(f"Error: Telegram rejected the API ID or phone number: {exc}")
        return 1
    except Exception as exc:
        print(f"Error: {exc}")
        return 1

    print("\nSESSION_STRING generated successfully:\n")
    print(session_string)
    print("\nStore this value in Appwrite Function environment variable: SESSION_STRING")
    print("Treat this string as a password: it grants full access to the account.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
