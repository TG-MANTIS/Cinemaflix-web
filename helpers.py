import re
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton

BUTTON_PATTERN = re.compile(r"\[([^\[\]]+)\]\((https?://[^\s\)]+)\)")


def extract_buttons_and_text(raw_text: str | None) -> tuple[str, InlineKeyboardMarkup | None]:
    """
    Parses [Button Label](https://...) from text.
    Separate buttons on the same line with ' | ' for side-by-side layout.
    Returns (cleaned_text, InlineKeyboardMarkup | None).
    """
    if not raw_text:
        return "", None

    rows: list[list[InlineKeyboardButton]] = []
    cleaned_lines: list[str] = []

    for line in raw_text.splitlines():
        matches = BUTTON_PATTERN.findall(line)
        if matches:
            stripped_line = BUTTON_PATTERN.sub("", line).replace("|", "").strip()
            if stripped_line:
                cleaned_lines.append(stripped_line)

            row_btns: list[InlineKeyboardButton] = []
            for label, url in matches:
                row_btns.append(InlineKeyboardButton(label.strip(), url=url.strip()))
            if row_btns:
                rows.append(row_btns)
        else:
            cleaned_lines.append(line)

    cleaned_text = "\n".join(cleaned_lines).strip()
    markup = InlineKeyboardMarkup(rows) if rows else None
    return cleaned_text, markup


def human_readable_size(size_bytes: int | None) -> str:
    if not size_bytes or size_bytes <= 0:
        return "Unknown"
    units = ["B", "KB", "MB", "GB", "TB"]
    size = float(size_bytes)
    for unit in units:
        if size < 1024.0:
            return f"{size:.2f} {unit}" if unit != "B" else f"{int(size)} {unit}"
        size /= 1024.0
    return f"{size:.2f} PB"


def extract_media_info(msg: Message) -> tuple[str, str, str]:
    """Returns (filename, filesize_str, existing_caption)."""
    existing_caption = msg.caption.html if msg.caption else ""

    media = (
        msg.document
        or msg.video
        or msg.audio
        or msg.animation
        or msg.voice
        or msg.video_note
        or msg.photo
    )

    if msg.photo:
        size = getattr(msg.photo, "file_size", 0)
        return "Photo.jpg", human_readable_size(size), existing_caption

    if media:
        raw_name = getattr(media, "file_name", None)
        if not raw_name:
            if msg.video:
                raw_name = "Video.mp4"
            elif msg.audio:
                raw_name = "Audio.mp3"
            elif msg.animation:
                raw_name = "Animation.mp4"
            elif msg.voice:
                raw_name = "Voice.ogg"
            else:
                raw_name = "File"
        size = getattr(media, "file_size", 0)
        return str(raw_name), human_readable_size(size), existing_caption

    return "Message", "—", existing_caption


def build_custom_caption(msg: Message, template: str | None) -> str | None:
    """
    Applies custom caption template with placeholders:
    {filename}, {filesize}, {caption}
    """
    filename, filesize, existing_caption = extract_media_info(msg)

    if not template:
        return existing_caption if existing_caption else None

    rendered = template
    if "{caption}" in rendered and not existing_caption:
        rendered = rendered.replace("<i>{caption}</i>", "").replace("{caption}", "")

    rendered = rendered.format(
        filename=filename,
        filesize=filesize,
        caption=existing_caption,
    ).strip()

    return rendered if rendered else None

