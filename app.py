# -*- coding: utf-8 -*-
"""ROYAL Bale bot: detects membership in groups, supergroups, and channels."""

import os
import time
import logging
import threading
import requests
from flask import Flask, jsonify

TOKEN = os.getenv("TOKEN", "").strip()
try:
    OWNER_ID = int(os.getenv("OWNER_ID", "").strip())
except (TypeError, ValueError):
    OWNER_ID = 0

API_BASE = f"https://tapi.bale.ai/bot{TOKEN}/"
POLL_TIMEOUT = 25
RETRY_DELAY = 5
REQUEST_TIMEOUT = 40

CHANNEL_PERMISSIONS = {
    "can_be_edited": True,
    "can_change_info": True,
    "can_post_messages": True,
    "can_edit_messages": True,
    "can_delete_messages": True,
    "can_invite_users": True,
    "can_restrict_members": True,
    "can_pin_messages": True,
    "can_promote_members": True,
    "can_send_messages": True,
    "can_send_media_messages": True,
    "can_reply_to_story": True,
    "can_send_link_message": True,
    "can_send_forwarded_message": True,
    "can_see_members": True,
    "can_add_story": True,
}

GROUP_PERMISSIONS = {
    "can_be_edited": True,
    "can_change_info": True,
    "can_delete_messages": True,
    "can_invite_users": True,
    "can_restrict_members": True,
    "can_pin_messages": True,
    "can_promote_members": True,
    "can_send_messages": True,
    "can_send_media_messages": True,
    "can_see_members": True,
}

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s | %(levelname)s | %(message)s")
log = logging.getLogger("royal-bale")
app = Flask(__name__)
poller_started = False
poller_lock = threading.Lock()


def api_call(method, payload=None):
    response = requests.post(API_BASE + method, json=payload or {},
                             timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    data = response.json()
    if not data.get("ok", False):
        raise RuntimeError(data.get("description", f"{method} failed"))
    return data.get("result")


BOT_ID = 0


def initialize_bot_identity():
    global BOT_ID
    try:
        me = api_call("getMe") or {}
        BOT_ID = me.get("id", 0)
        log.info("Connected to Bale bot account: id=%s username=%s",
                 BOT_ID, me.get("username", ""))
    except Exception:
        log.exception("Could not fetch bot identity with getMe.")


def promote_owner(chat_id, chat_type, title="unknown"):
    """Promote the configured owner only when ROYAL has promote permission."""
    if OWNER_ID <= 0:
        raise RuntimeError("OWNER_ID is missing or invalid.")

    chat_member = api_call("getChatMember", {
        "chat_id": chat_id,
        "user_id": BOT_ID
    }) if BOT_ID else None

    if chat_member:
        if chat_member.get("status") != "administrator":
            raise RuntimeError("ROYAL is not an administrator in this chat.")
        if not chat_member.get("can_promote_members", False):
            raise RuntimeError("ROYAL does not have can_promote_members.")

    permissions = CHANNEL_PERMISSIONS if chat_type == "channel" else GROUP_PERMISSIONS
    result = api_call("promoteChatMember", {
        "chat_id": chat_id,
        "user_id": OWNER_ID,
        **permissions
    })

    # Do not treat the promote response alone as proof. Ask Bale for the
    # owner's actual membership state immediately after the request.
    verified = api_call("getChatMember", {
        "chat_id": chat_id,
        "user_id": OWNER_ID
    }) or {}

    owner_status = verified.get("status", "unknown")
    owner_permissions = {
        key: value for key, value in verified.items()
        if key.startswith("can_")
    }

    if owner_status == "administrator":
        log.info(
            "OWNER VERIFIED AS ADMIN: owner=%s chat_id=%s title=%s type=%s permissions=%s",
            OWNER_ID, chat_id, title, chat_type, owner_permissions
        )
        try:
            api_call("sendMessage", {
                "chat_id": chat_id,
                "text": "✅ درخواست ارتقای مالک بررسی شد؛ وضعیت حساب مالک در بله: مدیر."
            })
        except Exception:
            log.exception("Could not send promotion confirmation message.")
    else:
        log.error(
            "OWNER PROMOTION NOT VERIFIED: owner=%s chat_id=%s title=%s "
            "type=%s returned_status=%s member_data=%s",
            OWNER_ID, chat_id, title, chat_type, owner_status, verified
        )
        try:
            api_call("sendMessage", {
                "chat_id": chat_id,
                "text": (
                    "⚠️ درخواست ارتقا ارسال شد، اما بله مدیر شدن مالک را تأیید نکرد. "
                    "لطفاً لاگ Render را بررسی کنید."
                )
            })
        except Exception:
            log.exception("Could not send promotion warning message.")

    if not result:
        log.warning("Bale API returned a false promotion result: chat_id=%s", chat_id)
    return result


def handle_membership_update(update):
    change = update.get("my_chat_member")
    if not isinstance(change, dict):
        return

    chat = change.get("chat") or {}
    member = change.get("new_chat_member") or {}
    chat_type = chat.get("type")
    status = member.get("status")
    chat_id = chat.get("id")
    title = chat.get("title") or chat_id

    if chat_type not in ("group", "supergroup", "channel"):
        return

    log.info("ROYAL membership update: type=%s title=%s status=%s",
             chat_type, title, status)

    if status in ("left", "kicked"):
        log.warning("ROYAL was removed from %s '%s'.", chat_type, title)
        return
    if status != "administrator":
        return
    if not member.get("can_promote_members", False):
        log.warning("ROYAL is admin in %s '%s' but lacks can_promote_members.",
                    chat_type, title)
        return

    try:
        promote_owner(chat_id, chat_type, title)
    except Exception:
        log.exception("Automatic owner promotion failed in %s '%s'.",
                      chat_type, title)


def handle_owner_command(update):
    """Owner-only /promote_me command. In groups it targets that group.
    In private chat use: /promote_me <numeric_chat_id> (works for channels too).
    """
    message = update.get("message")
    if not isinstance(message, dict):
        return

    sender = message.get("from") or {}
    if sender.get("id") != OWNER_ID:
        return

    text_value = (message.get("text") or "").strip()
    if not text_value:
        return
    parts = text_value.split()
    command = parts[0].split("@", 1)[0].lower()
    if command != "/promote_me":
        return

    current_chat = message.get("chat") or {}
    current_type = current_chat.get("type")
    current_id = current_chat.get("id")

    try:
        if current_type in ("group", "supergroup"):
            if len(parts) != 1:
                raise ValueError("In a group, use only /promote_me.")
            target_id = current_id
            target_type = current_type
            title = current_chat.get("title") or target_id
        elif current_type == "private":
            if len(parts) != 2:
                raise ValueError("In private chat, use /promote_me <chat_id>.")
            target_id = int(parts[1])
            target = api_call("getChat", {"chat_id": target_id})
            target_type = target.get("type")
            title = target.get("title") or target_id
            if target_type not in ("group", "supergroup", "channel"):
                raise ValueError("Target must be a group, supergroup, or channel.")
        else:
            raise ValueError("Run this command in a group, or privately with a chat ID.")

        promote_owner(target_id, target_type, title)
        log.info("Manual /promote_me command completed for chat %s.", title)
    except Exception as exc:
        log.exception("Manual /promote_me failed: %s", exc)


def polling_loop():
    offset = None
    log.info("ROYAL polling loop started.")
    initialize_bot_identity()
    while True:
        try:
            payload = {"timeout": POLL_TIMEOUT,
                       "allowed_updates": ["my_chat_member", "message"]}
            if offset is not None:
                payload["offset"] = offset
            updates = api_call("getUpdates", payload) or []
            for update in updates:
                log.info(
                    "Bale update received: update_id=%s keys=%s",
                    update.get("update_id"), list(update.keys())
                )
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                handle_membership_update(update)
                handle_owner_command(update)
        except requests.RequestException as exc:
            log.error("Network error while polling Bale: %s", exc)
            time.sleep(RETRY_DELAY)
        except Exception:
            log.exception("Unexpected polling error.")
            time.sleep(RETRY_DELAY)


def start_poller_once():
    global poller_started
    with poller_lock:
        if poller_started:
            return
        poller_started = True
        threading.Thread(target=polling_loop, name="bale-poller",
                         daemon=True).start()


@app.get("/")
def index():
    return jsonify({"name": "ROYAL", "status": "running",
                    "supported_chats": ["group", "supergroup", "channel"],
                    "owner_command": "/promote_me",
                    "health": "/health"})


@app.get("/health")
def health():
    return jsonify({"status": "ok",
                    "bot_configured": bool(TOKEN and OWNER_ID > 0)}), 200


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Missing TOKEN environment variable.")
    if OWNER_ID <= 0:
        raise SystemExit("OWNER_ID must be a positive numeric Bale user ID.")
    start_poller_once()
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "10000")))
else:
    if TOKEN and OWNER_ID > 0:
        start_poller_once()
