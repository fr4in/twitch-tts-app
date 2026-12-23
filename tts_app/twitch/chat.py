"""Разбор события channel.chat.message (EventSub) в ChatMessage."""

from __future__ import annotations

from ..models import ChatMessage


def parse_chat_event(event: dict, channel_login: str) -> ChatMessage | None:
    if not isinstance(event, dict):
        return None
    nick = str(event.get("chatter_user_login") or "").strip().lower()
    if not nick:
        return None
    if event.get("chatter_is_anonymous"):
        return None
    message = event.get("message") or {}
    text = str(message.get("text") or "")
    display_name = str(event.get("chatter_user_name") or nick)

    badge_sets: set[str] = set()
    for badge in event.get("badges") or []:
        if isinstance(badge, dict) and badge.get("set_id"):
            badge_sets.add(str(badge["set_id"]).lower())

    mentions: list[str] = []
    seen_mentions: set[str] = set()
    emote_spans: list[tuple[int, int]] = []
    offset = 0
    fragments = message.get("fragments") or []
    if isinstance(fragments, list):
        for fragment in fragments:
            if not isinstance(fragment, dict):
                continue
            frag_text = str(fragment.get("text") or "")
            start = offset
            end = offset + len(frag_text)
            offset = end
            frag_type = str(fragment.get("type") or "").lower()
            if frag_type in ("emote", "cheermote"):
                if frag_text:
                    emote_spans.append((start, end))
            elif frag_type == "mention":
                mention = fragment.get("mention") or {}
                login = str(mention.get("user_login") or "").strip().lower()
                if login and login not in seen_mentions:
                    seen_mentions.add(login)
                    mentions.append(login)

    reply_to: str | None = None
    reply = event.get("reply") or message.get("reply") or {}
    if isinstance(reply, dict):
        for key in ("parent_user_login", "thread_user_login"):
            login = str(reply.get(key) or "").strip().lower()
            if login:
                reply_to = login
                break

    is_broadcaster = nick == str(channel_login or "").strip().lower() or "broadcaster" in badge_sets
    is_mod = "moderator" in badge_sets
    is_vip = "vip" in badge_sets
    is_subscriber = "subscriber" in badge_sets or "founder" in badge_sets

    return ChatMessage(
        message_id=str(event.get("message_id") or ""),
        nick=nick,
        display_name=display_name,
        text=text,
        is_broadcaster=is_broadcaster,
        is_mod=is_mod,
        is_vip=is_vip,
        is_subscriber=is_subscriber,
        mentions=mentions,
        reply_to=reply_to,
        emote_spans=emote_spans,
    )
