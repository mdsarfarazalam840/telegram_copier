import os


def health_port() -> int:
    try:
        return int(os.getenv("HEALTH_PORT", "8080").strip() or "8080")
    except ValueError:
        return 8080


def catchup_limit() -> int:
    try:
        return max(1, min(5000, int(os.getenv("CATCHUP_LIMIT", "200").strip() or "200")))
    except ValueError:
        return 200


def state_backend() -> str:
    return (os.getenv("STATE_BACKEND", "appwrite").strip().lower() or "appwrite")


def state_file_path() -> str:
    return os.getenv("STATE_FILE_PATH", "/data/state.json").strip() or "/data/state.json"
