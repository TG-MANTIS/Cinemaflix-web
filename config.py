import os
from dotenv import load_dotenv

load_dotenv()

API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")

MONGO_URI = os.environ.get("MONGO_URI", "")
DB_NAME = os.environ.get("DB_NAME", "adv_filestore_en")

DB_CHANNEL = int(os.environ.get("DB_CHANNEL", "0"))
LOG_CHANNEL = int(os.environ.get("LOG_CHANNEL", "0"))
TARGET_CHANNEL = int(os.environ.get("TARGET_CHANNEL", "0"))

ADMINS = [
    int(x) for x in os.environ.get("ADMINS", "").split() if x.strip().isdigit()
]

FSUB_CHANNEL = int(os.environ.get("FSUB_CHANNEL", "0"))
AUTO_DELETE_SECONDS = int(os.environ.get("AUTO_DELETE_SECONDS", "600"))
PROTECT_CONTENT = os.environ.get("PROTECT_CONTENT", "False").lower() == "true"

DEFAULT_CAPTION = (
    "<b>📁 {filename}</b>\n"
    "<b>💾 Size:</b> <code>{filesize}</code>\n\n"
    "<i>{caption}</i>"
)

PORT = int(os.environ.get("PORT", "8080"))

