import time
import base64
from bson import ObjectId
from motor.motor_asyncio import AsyncIOMotorClient
from config import (
    MONGO_URI, DB_NAME, AUTO_DELETE_SECONDS,
    PROTECT_CONTENT, DEFAULT_CAPTION
)

client = AsyncIOMotorClient(MONGO_URI)
db = client[DB_NAME]

users_col = db["users"]
files_col = db["file_batches"]
settings_col = db["bot_settings"]
filters_col = db["chat_filters"]


async def add_user(user_id: int):
    await users_col.update_one(
        {"_id": user_id},
        {"$setOnInsert": {"joined_at": int(time.time())}},
        upsert=True,
    )


async def get_all_users() -> list[int]:
    return [doc["_id"] async for doc in users_col.find({}, {"_id": 1})]


async def get_settings() -> dict:
    doc = await settings_col.find_one({"_id": "global"})
    if not doc:
        default_cfg = {
            "_id": "global",
            "auto_delete": AUTO_DELETE_SECONDS,
            "protect_content": PROTECT_CONTENT,
            "custom_caption": DEFAULT_CAPTION,
            "use_custom_caption": True,
        }
        await settings_col.insert_one(default_cfg)
        return default_cfg
    return doc


async def update_setting(key: str, value):
    await settings_col.update_one(
        {"_id": "global"},
        {"$set": {key: value}},
        upsert=True,
    )


async def save_file_batch(message_ids: list[int], creator_id: int) -> str:
    result = await files_col.insert_one(
        {
            "msg_ids": message_ids,
            "creator_id": creator_id,
            "created_at": int(time.time()),
            "downloads": 0,
        }
    )
    raw_id = str(result.inserted_id).encode("utf-8")
    return base64.urlsafe_b64encode(raw_id).decode("utf-8").rstrip("=")


def decode_token(token: str) -> str | None:
    try:
        padded = token + "=" * ((4 - len(token) % 4) % 4)
        return base64.urlsafe_b64decode(padded.encode("utf-8")).decode("utf-8")
    except Exception:
        return None


async def get_file_batch(token: str) -> dict | None:
    oid_str = decode_token(token)
    if not oid_str or not ObjectId.is_valid(oid_str):
        return None
    doc = await files_col.find_one({"_id": ObjectId(oid_str)})
    if doc:
        await files_col.update_one({"_id": doc["_id"]}, {"$inc": {"downloads": 1}})
    return doc


async def set_filter(chat_id: int, keyword: str, db_msg_id: int, raw_text: str | None, created_by: int):
    kw = keyword.strip().lower()
    await filters_col.update_one(
        {"chat_id": chat_id, "keyword": kw},
        {
            "$set": {
                "db_msg_id": db_msg_id,
                "raw_text": raw_text or "",
                "created_by": created_by,
                "updated_at": int(time.time()),
            }
        },
        upsert=True,
    )


async def get_filter(chat_id: int, keyword: str) -> dict | None:
    kw = keyword.strip().lower()
    return await filters_col.find_one({"chat_id": chat_id, "keyword": kw})


async def list_filters(chat_id: int) -> list[str]:
    cursor = filters_col.find({"chat_id": chat_id}, {"keyword": 1}).sort("keyword", 1)
    return [doc["keyword"] async for doc in cursor]


async def delete_filter(chat_id: int, keyword: str) -> bool:
    kw = keyword.strip().lower()
    res = await filters_col.delete_one({"chat_id": chat_id, "keyword": kw})
    return res.deleted_count > 0


async def delete_all_filters(chat_id: int) -> int:
    res = await filters_col.delete_many({"chat_id": chat_id})
    return res.deleted_count

