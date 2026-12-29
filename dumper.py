#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import os
import sys
import csv
import json
import asyncio
import socks
import shutil
import logging
import argparse

logging.basicConfig(format='%(asctime)s %(levelname)s %(name)s: %(message)s', level=logging.WARNING)

from telethon import TelegramClient, events
from telethon.tl.functions.messages import GetMessagesRequest
from telethon.tl.functions.users import GetFullUserRequest
from telethon.tl.functions.photos import GetUserPhotosRequest
from telethon.tl.types import PageBlockButtonRow, TextConcat, TextUrl
from telethon.tl.types import MessageService, MessageEmpty, User
from telethon.tl.types import PeerUser, PeerChat, PeerChannel
from telethon.errors.rpcerrorlist import AccessTokenExpiredError, AccessTokenInvalidError, RpcCallFailError
from telethon.tl.types import (
    MessageMediaGeo, MessageMediaPhoto, MessageMediaDocument, MessageMediaContact,
    MessageMediaPoll, MessageMediaVenue, MessageMediaDice, MessageMediaGame,
    MessageMediaInvoice, MessageMediaGeoLive, MessageMediaWebPage,
)
from telethon.tl.types import DocumentAttributeFilename, DocumentAttributeAudio, DocumentAttributeVideo, MessageActionChatEditPhoto
from telethon.tl.types import (
    MessageActionChannelCreate, MessageActionChannelMigrateFrom, MessageActionChatAddUser,
    MessageActionChatCreate, MessageActionChatDeletePhoto, MessageActionChatDeleteUser,
    MessageActionChatEditTitle, MessageActionChatJoinedByLink, MessageActionChatJoinedByRequest,
    MessageActionChatMigrateTo, MessageActionContactSignUp, MessageActionCustomAction,
    MessageActionGameScore, MessageActionGroupCall, MessageActionHistoryClear,
    MessageActionPhoneCall, MessageActionPinMessage, MessageActionScreenshotTaken,
    MessageActionTopicCreate,
)

# Telegram API credentials from https://my.telegram.org — pass via env (or -e in Docker).
# Never hard-code real values here: this file is public and git history is forever.
# Left at their defaults here, so that importing this module does not fail on a machine
# without credentials. bot_auth checks them before it reaches Telegram.
API_ID = int(os.environ.get('API_ID') or 0)
API_HASH = os.environ.get('API_HASH', '')

# messages count per cycle. it's optimal value, seriously
HISTORY_DUMP_STEP = 200
# lookahead counter, useful when supposedly incomplete history
# you can increase it
LOOKAHEAD_STEP_COUNT = 0

# TODO: make not global
all_chats = {}
all_users = {}
messages_by_chat = {}
message_counts_by_chat = {}
base_path = ''
NO_PHOTOS = False
USERS_CSV = False
NO_MEDIA = False
NO_HISTORY = False

# Optional live hooks for embedding (webapp streams these). None under CLI usage.
ON_MESSAGE = None  # callable(chat_id: str, line: str) -- line is the same text written to history
ON_USER = None     # callable(user_dict: dict) -- after profile json + photos are saved

USERS_CSV_FIELDS = [
    'id', 'username', 'first_name', 'last_name',
    'phone', 'lang_code', 'bot', 'premium', 'verified', 'scam', 'fake',
]


def print_bot_info(bot_info):
    print(f"ID: {bot_info.id}")
    print(f"Name: {bot_info.first_name}")
    print(f"Username: @{bot_info.username} - https://t.me/{bot_info.username}")


def print_user_info(user_info):
    print("="*20 + f"\nNEW USER DETECTED: {user_info.id}")
    print(f"First name: {user_info.first_name}")
    print(f"Last name: {user_info.last_name}")
    if user_info.username:
        print(f"Username: @{user_info.username} - https://t.me/{user_info.username}")
    else:
        print("User has no username")


def chat_display_name(chat):
    title = getattr(chat, 'title', None)
    username = getattr(chat, 'username', None)
    if title:
        return f'"{title}"' + (f' (@{username})' if username else '')
    first = getattr(chat, 'first_name', '') or ''
    last = getattr(chat, 'last_name', '') or ''
    name = (first + ' ' + last).strip()
    if username:
        return f'{name} (@{username})' if name else f'@{username}'
    return name or '?'


def append_user_csv(user):
    path = os.path.join(base_path, 'users.csv')
    is_new = not os.path.exists(path)
    with open(path, 'a', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=USERS_CSV_FIELDS, extrasaction='ignore')
        if is_new:
            w.writeheader()
        w.writerow({k: getattr(user, k, '') for k in USERS_CSV_FIELDS})


def save_user_info(user):
    user_id = str(user.id)
    if USERS_CSV:
        append_user_csv(user)
        return
    user_dir = os.path.join(base_path, user_id)
    if not os.path.exists(user_dir):
        os.mkdir(user_dir)
    user_media_dir = os.path.join(base_path, user_id, 'media')
    if not os.path.exists(user_media_dir):
        os.mkdir(user_media_dir)
    json.dump(user.to_dict(), open(os.path.join(user_dir, f'{user_id}.json'), 'w'))


async def safe_api_request(coroutine, comment):
    result = None
    try:
        result = await coroutine
    except RpcCallFailError as e:
        print(f"Telegram API error, {comment}: {str(e)}")
    except Exception as e:
        print(f"Some error, {comment}: {str(e)}")
    return result


async def save_chat_photo(bot, chat):
    if NO_PHOTOS:
        return
    chat_id = str(chat.id)
    chat_dir = os.path.join(base_path, chat_id)
    if not os.path.exists(chat_dir):
        os.mkdir(chat_dir)
    result = await safe_api_request(bot.download_profile_photo(chat, file=chat_dir), 'download chat photo')
    if not result:
        return


async def save_user_photos(bot, user):
    if NO_PHOTOS:
        return
    user_id = str(user.id)
    user_dir = os.path.join(base_path, user_id)
    if not os.path.exists(user_dir):
        os.mkdir(user_dir)
    result = await safe_api_request(bot(GetUserPhotosRequest(user_id=user.id,offset=0,max_id=0,limit=100)), 'get user photos')
    if not result:
        return
    for photo in result.photos:
        print(f"Saving photo {photo.id}...")
        await safe_api_request(bot.download_file(photo, os.path.join(user_dir, f'{photo.id}.jpg')), 'download user photo')


async def save_media_photo(bot, chat_id, photo):
    user_media_dir = os.path.join(base_path, chat_id, 'media')
    await safe_api_request(bot.download_file(photo, os.path.join(user_media_dir, f'{photo.id}.jpg')), 'download media photo')


def get_document_filename(document):
    for attr in document.attributes:
        if isinstance(attr, DocumentAttributeFilename):
            return attr.file_name
        # voice & round video
        if isinstance(attr, DocumentAttributeAudio) or isinstance(attr, DocumentAttributeVideo):
            return f'{document.id}.{document.mime_type.split("/")[1]}'


async def save_media_document(bot, chat_id, document):
    user_media_dir = os.path.join(base_path, chat_id, 'media')
    filename = os.path.join(user_media_dir, get_document_filename(document))
    if os.path.exists(filename):
        old_filename, extension = os.path.splitext(filename)
        filename = f'{old_filename}_{document.id}{extension}'
    await safe_api_request(bot.download_file(document, filename), 'download file')
    return filename


def remove_old_text_history(chat_id):
    user_dir = os.path.join(base_path, str(chat_id))
    history_filename = os.path.join(user_dir, f'{chat_id}_history.txt')
    if os.path.exists(history_filename):
        print(f"Removing old history of {chat_id}...")
        os.remove(history_filename)


def save_text_history(chat_id, messages):
    user_dir = os.path.join(base_path, str(chat_id))
    if not os.path.exists(user_dir):
        os.mkdir(user_dir)
    history_filename = os.path.join(user_dir, f'{chat_id}_history.txt')
    with open(history_filename, 'a', encoding='utf-8') as text_file:
        text_file.write('\n'.join(messages)+'\n')


def save_chats_text_history():
    if NO_HISTORY:
        return
    for m_chat_id, messages_dict in messages_by_chat.items():
        new_messages = messages_dict['buf']
        if not new_messages:
            continue
        print(f"Saving history of {m_chat_id} as a text...")
        save_text_history(m_chat_id, new_messages)
        messages_by_chat[m_chat_id]['history'] += new_messages
        messages_by_chat[m_chat_id]['buf'] = []


def get_dump_summary():
    user_ids = {str(user_id) for user_id in all_users}
    message_count = sum(message_counts_by_chat.values())

    media_count = 0
    if os.path.isdir(base_path):
        for root, _, filenames in os.walk(base_path):
            relative_parts = os.path.relpath(root, base_path).split(os.sep)
            in_media_dir = 'media' in relative_parts
            for filename in filenames:
                if in_media_dir:
                    media_count += 1
                elif root != base_path and not (
                    filename.endswith('.json')
                    or filename.endswith('_history.txt')
                    or filename in ('users.csv', 'last_message_id.txt')
                ):
                    media_count += 1

    return len(message_counts_by_chat), len(user_ids), message_count, media_count


def print_dump_summary():
    chat_count, user_count, message_count, media_count = get_dump_summary()
    print(
        f'Done: {chat_count} chats, {user_count} users, '
        f'{message_count} messages, {media_count} media files'
    )


def get_chat_id(message, bot_id):
    m = message
    m_chat_id = 0
    if isinstance(m.peer_id, PeerUser):
        if not m.to_id or not m.from_id:
            m_chat_id = str(m.peer_id.user_id)
        else:
            if m.from_id and int(m.from_id.user_id) == int(bot_id):
                m_chat_id = str(m.to_id.user_id)
            else:
                m_chat_id = str(m.from_id)
    elif isinstance(m.peer_id, PeerChat):
        m_chat_id = str(m.peer_id.chat_id)
    elif isinstance(m.peer_id, PeerChannel):
        m_chat_id = str(m.peer_id.channel_id)

    return m_chat_id


def get_from_id(message, bot_id):
    m = message
    from_id = 0
    if isinstance(m.peer_id, PeerUser):
        if not m.from_id:
            from_id = str(m.peer_id.user_id)
        else:
            from_id = str(m.from_id.user_id)
    elif isinstance(m.peer_id, PeerChat):
        from_id = str(m.from_id.user_id)
    elif isinstance(m.peer_id, PeerChannel):
        if isinstance(m.from_id, PeerUser):
            from_id = str(m.from_id.user_id)
        elif isinstance(m.from_id, PeerChannel):
            from_id = str(m.from_id.channel_id)

    return from_id


def describe_service_action(action, from_id=None, reply_to_msg_id=None):
    """Readable history text for a service message, e.g. "Joined the group".

    Covers the common MessageAction* types. Anything else falls back to
    telethon's repr, which is what the history recorded before, so an
    unmapped action loses nothing.
    """
    if isinstance(action, MessageActionChatCreate):
        return f'Created the group "{action.title}"'
    if isinstance(action, MessageActionChannelCreate):
        return f'Created the channel "{action.title}"'
    if isinstance(action, MessageActionChatEditTitle):
        return f'Changed the group title to "{action.title}"'
    if isinstance(action, MessageActionChatDeletePhoto):
        return 'Removed the group photo'
    if isinstance(action, MessageActionChatAddUser):
        users = [str(user_id) for user_id in action.users]
        if from_id is not None and users == [str(from_id)]:
            return 'Joined the group'
        return f'Added {", ".join(users)} to the group'
    if isinstance(action, MessageActionChatJoinedByLink):
        return 'Joined the group via invite link'
    if isinstance(action, MessageActionChatJoinedByRequest):
        return 'Joined the group (join request approved)'
    if isinstance(action, MessageActionChatDeleteUser):
        if from_id is not None and str(action.user_id) == str(from_id):
            return 'Left the group'
        return f'Removed {action.user_id} from the group'
    if isinstance(action, (MessageActionChatMigrateTo, MessageActionChannelMigrateFrom)):
        return 'Upgraded the group to a supergroup'
    if isinstance(action, MessageActionPinMessage):
        return f'Pinned message {reply_to_msg_id}' if reply_to_msg_id else 'Pinned a message'
    if isinstance(action, MessageActionHistoryClear):
        return 'Cleared the chat history'
    if isinstance(action, MessageActionScreenshotTaken):
        return 'Took a screenshot'
    if isinstance(action, MessageActionContactSignUp):
        return 'Joined Telegram'
    if isinstance(action, MessageActionCustomAction):
        return action.message
    if isinstance(action, MessageActionPhoneCall):
        return f'Phone call ({action.duration} s)' if action.duration else 'Phone call'
    if isinstance(action, MessageActionGroupCall):
        return f'Group call ended ({action.duration} s)' if action.duration else 'Started a group call'
    if isinstance(action, MessageActionTopicCreate):
        return f'Created the topic "{action.title}"'
    if isinstance(action, MessageActionGameScore):
        return f'Scored {action.score} in a game'
    return str(action)


def rich_text(value):
    """Flatten Telegram rich text while retaining link destinations."""
    if isinstance(value, str):
        return value
    if isinstance(value, TextConcat):
        return ''.join(rich_text(child) for child in value.texts)
    text = rich_text(value.text) if hasattr(value, 'text') else ''
    if isinstance(value, TextUrl):
        return f'{text} ({value.url})' if text else value.url
    return text


def format_rich_message(message):
    lines = []
    for block in message.blocks:
        if isinstance(block, PageBlockButtonRow):
            text = format_buttons_by_row([block])
        else:
            text = rich_text(block)
        lines.append(text or f'[{type(block).__name__}]')
    return '\n'.join(lines)


def format_buttons(reply_markup):
    """One-line summary of a bot keyboard, or '' if the message has none.

    Handles inline keyboards (ReplyInlineMarkup) and reply keyboards
    (ReplyKeyboardMarkup). Plain and callback buttons are written as
    [label], buttons with a url as [label → url]. Labels are kept verbatim
    (emoji included) and callback payloads are not decoded.
    """
    return format_buttons_by_row(getattr(reply_markup, 'rows', None) or [])


def format_buttons_by_row(rows):
    items = []
    for row in rows:
        for button in getattr(row, 'buttons', None) or []:
            label = rich_text(button)
            # Older telethon layouts keep the url on the button itself; newer
            # ones keep it on button.type (e.g. InlineButtonTypeUrl).
            url = (getattr(button, 'url', None)
                   or getattr(getattr(button, 'type', None), 'url', None))
            if url:
                items.append(f'[{label} → {url}]')
            else:
                items.append(f'[{label}]')
    if not items:
        return ''
    return 'Buttons: ' + ' '.join(items)


async def process_message(bot, m, empty_message_counter=0):
    m_chat_id = get_chat_id(m, bot.id)
    m_from_id = get_from_id(m, bot.id)

    is_from_user = m_chat_id == m_from_id

    if isinstance(m, MessageEmpty):
        empty_message_counter += 1
        return True
    elif empty_message_counter:
        print(f'Empty messages x{empty_message_counter}')
        empty_message_counter = 0

    history_tail = False
    message_text = ''

    if m.media:
        if isinstance(m.media, MessageMediaGeo):
            message_text = f'Geoposition: {m.media.geo.lat}, {m.media.geo.long}'
        elif isinstance(m.media, MessageMediaPhoto):
            if not NO_MEDIA:
                await save_media_photo(bot, m_chat_id, m.media.photo)
            message_text = f'Photo: media/{m.media.photo.id}.jpg'
        elif isinstance(m.media, MessageMediaContact):
            message_text = f'Vcard: phone {m.media.phone_number}, {m.media.first_name} {m.media.last_name}'
            if m.media.vcard:
                message_text += f', rawdata {m.media.vcard}'
        elif isinstance(m.media, MessageMediaDocument):
            if NO_MEDIA:
                filename = get_document_filename(m.media.document) or f'{m.media.document.id}'
                message_text = f'Document: media/{filename} (skipped)'
            else:
                full_filename = await save_media_document(bot, m_chat_id, m.media.document)
                filename = os.path.split(full_filename)[-1]
                message_text = f'Document: media/{filename}'
        elif isinstance(m.media, MessageMediaPoll):
            poll = getattr(m.media, 'poll', None)
            q = getattr(poll, 'question', '') if poll else ''
            if hasattr(q, 'text'):
                q = q.text
            answers = getattr(poll, 'answers', []) if poll else []
            num_options = len(answers) if answers else 0
            opt_label = 'option' if num_options == 1 else 'options'
            message_text = f'Poll: "{q}" [{num_options} {opt_label}]'
        elif isinstance(m.media, MessageMediaVenue):
            title = getattr(m.media, 'title', '')
            address = getattr(m.media, 'address', '')
            if title and address:
                message_text = f'Venue: {title}, {address}'
            elif title:
                message_text = f'Venue: {title}'
            elif address:
                message_text = f'Venue: {address}'
            else:
                message_text = 'Venue'
        elif isinstance(m.media, MessageMediaDice):
            emoticon = getattr(m.media, 'emoticon', '')
            value = getattr(m.media, 'value', None)
            if emoticon and value is not None:
                message_text = f'Dice: {emoticon} {value}'
            elif value is not None:
                message_text = f'Dice: {value}'
            elif emoticon:
                message_text = f'Dice: {emoticon}'
            else:
                message_text = 'Dice'
        elif isinstance(m.media, MessageMediaGame):
            game = getattr(m.media, 'game', None)
            title = getattr(game, 'title', '') if game else ''
            if title:
                message_text = f'Game: {title}'
            else:
                message_text = 'Game'
        elif isinstance(m.media, MessageMediaInvoice):
            title = getattr(m.media, 'title', '')
            currency = getattr(m.media, 'currency', '')
            amount = getattr(m.media, 'total_amount', None)
            if title and currency and amount is not None:
                message_text = f'Invoice: {title} ({amount} {currency})'
            elif title:
                message_text = f'Invoice: {title}'
            elif currency and amount is not None:
                message_text = f'Invoice: {amount} {currency}'
            else:
                message_text = 'Invoice'
        elif isinstance(m.media, MessageMediaGeoLive):
            geo = getattr(m.media, 'geo', None)
            period = getattr(m.media, 'period', None)
            geo_str = f'{geo.lat}, {geo.long}' if geo and hasattr(geo, 'long') and hasattr(geo, 'lat') else ''
            if geo_str and period:
                message_text = f'Live geoposition: {geo_str} (period: {period}s)'
            elif geo_str:
                message_text = f'Live geoposition: {geo_str}'
            else:
                message_text = 'Live geoposition'
        elif isinstance(m.media, MessageMediaWebPage):
            webpage = getattr(m.media, 'webpage', None)
            title = getattr(webpage, 'title', '') if webpage else ''
            url = getattr(webpage, 'url', '') if webpage else ''
            if title and url:
                message_text = f'WebPage: {title} ({url})'
            elif url:
                message_text = f'WebPage: {url}'
            elif title:
                message_text = f'WebPage: {title}'
        else:
            print(m.media)
        #TODO: add other media description
    else:
        if isinstance(m.action, MessageActionChatEditPhoto):
            if not NO_MEDIA:
                await save_media_photo(bot, m_chat_id, m.action.photo)
            message_text = f'Photo of chat was changed: media/{m.action.photo.id}.jpg'
        elif m.action:
            reply_to = getattr(m, 'reply_to', None)
            message_text = describe_service_action(
                m.action,
                from_id=m_from_id,
                reply_to_msg_id=getattr(reply_to, 'reply_to_msg_id', None),
            )

    if getattr(m, 'rich_message', None):
        message_text = format_rich_message(m.rich_message)
    elif m.message:
        message_text  = '\n'.join([message_text, m.message]).strip()

    buttons_line = format_buttons(getattr(m, 'reply_markup', None))
    if buttons_line:
        message_text = f'{message_text}\n{buttons_line}' if message_text else buttons_line

    is_group = isinstance(m.peer_id, (PeerChat, PeerChannel))
    is_outgoing_pm = (str(m_from_id) == str(bot.id)
                      and isinstance(m.peer_id, PeerUser)
                      and m_chat_id and str(m_chat_id) != str(m_from_id))
    if is_group and m_chat_id not in all_chats:
        await discover_chat(bot, m.peer_id, m_chat_id)
    if is_group:
        text = f'[{m.id}][from:{m_from_id}][group:{m_chat_id}][{m.date}] {message_text}'
    elif is_outgoing_pm:
        text = f'[{m.id}][{m_from_id}][to:{m_chat_id}][{m.date}] {message_text}'
    else:
        text = f'[{m.id}][{m_from_id}][{m.date}] {message_text}'
    print(text)

    if not NO_HISTORY:
        if not m_chat_id in messages_by_chat:
            messages_by_chat[m_chat_id] = {'buf': [], 'history': []}
        messages_by_chat[m_chat_id]['buf'].append(text)
    message_counts_by_chat[m_chat_id] = message_counts_by_chat.get(m_chat_id, 0) + 1

    if ON_MESSAGE:
        ON_MESSAGE(m_chat_id, text)

    user_to_resolve = None
    if is_from_user and m_from_id:
        user_to_resolve = m_from_id
    elif (isinstance(m.peer_id, PeerUser)
          and str(m_from_id) == str(bot.id)
          and m_chat_id and str(m_chat_id) != str(bot.id)):
        user_to_resolve = m_chat_id

    if user_to_resolve and user_to_resolve not in all_users:
        await discover_user(bot, user_to_resolve)

    return False


async def discover_chat(bot, peer, chat_id):
    """Fetch a group/channel entity once per run (history walk path) and
    save its info json and profile photo, like the live NewMessage handler does."""
    if chat_id in all_chats:
        return
    all_chats[chat_id] = peer
    entity = await safe_api_request(bot.get_entity(peer), f'get chat entity {chat_id}')
    if entity is None:
        return
    chat_dir = os.path.join(base_path, str(chat_id))
    if not os.path.exists(chat_dir):
        os.mkdir(chat_dir)
    with open(os.path.join(chat_dir, f'{chat_id}.json'), 'w') as f:
        json.dump(entity.to_dict(), f)
    print(f'NEW CHAT DISCOVERED: {chat_id} {chat_display_name(entity)}')
    await save_chat_photo(bot, entity)


async def discover_user(bot, user_id):
    if not user_id or user_id in all_users:
        return
    full_user = await safe_api_request(bot(GetFullUserRequest(int(user_id))), f'resolve user {user_id}')
    if not full_user or not full_user.users:
        return
    user = full_user.users[0]
    print_user_info(user)
    save_user_info(user)
    if not getattr(bot, 'resuming', False):
        remove_old_text_history(user_id)
    await save_user_photos(bot, user)
    all_users[user_id] = user
    if ON_USER:
        ON_USER(user.to_dict())


async def get_chat_history(bot, from_id=0, to_id=0, chat_id=None, lookahead=0):
    print(f'Dumping history from {from_id} to {to_id}...')
    messages = await bot(GetMessagesRequest(range(to_id, from_id)))
    empty_message_counter = 0
    history_tail = True  # an all-empty batch; only then do we spend lookahead or stop
    for m in messages.messages:
        is_empty = await process_message(bot, m, empty_message_counter)
        if is_empty:
            empty_message_counter += 1
        else:
            empty_message_counter = 0
            history_tail = False

    if empty_message_counter:
        print(f'Empty messages x{empty_message_counter}')

    save_chats_text_history()
    if not history_tail:
        return await get_chat_history(bot, from_id+HISTORY_DUMP_STEP, to_id+HISTORY_DUMP_STEP, chat_id, lookahead)
    else:
        if lookahead:
            return await get_chat_history(bot, from_id+HISTORY_DUMP_STEP, to_id+HISTORY_DUMP_STEP, chat_id, lookahead-1)
        else:
            print('History was fully dumped.')
            return None


async def probe_max_id(bot, max_pow=9):
    candidates = [10 ** i for i in range(0, max_pow + 1)]
    print(f'Probing max message id with candidates: {candidates}')
    msgs = await bot(GetMessagesRequest(candidates))
    highest = 0
    for m in msgs.messages:
        if not isinstance(m, MessageEmpty):
            print(f'  hit at id={m.id}')
            highest = max(highest, m.id)
    # powers of ten only give a lower bound: walk up until a whole batch is empty.
    # ponytail: a gap of more than one batch of deleted ids above the hit still cuts the top off
    probed = highest
    while highest:
        msgs = await bot(GetMessagesRequest(list(range(highest + 1, highest + 1 + HISTORY_DUMP_STEP))))
        real = [m.id for m in msgs.messages if not isinstance(m, MessageEmpty)]
        if not real or max(real) <= highest:
            break
        highest = max(real)
    if highest > probed:
        print(f'  found newer messages up to id={highest}')
    return highest


async def get_chat_history_down(bot, from_id, lookahead=0):
    if from_id <= 1:
        print('Reached the beginning of history.')
        return
    save_last_message_id(from_id)
    to_id = max(0, from_id - HISTORY_DUMP_STEP)
    print(f'Requesting message ids {from_id - 1}..{to_id} (batch of {from_id - to_id}, walking down)...')
    messages = await bot(GetMessagesRequest(range(to_id, from_id)))
    empty_message_counter = 0
    found_real = False
    for m in messages.messages:
        is_empty = await process_message(bot, m, empty_message_counter)
        if is_empty:
            empty_message_counter += 1
        else:
            empty_message_counter = 0
            found_real = True

    if empty_message_counter:
        print(f'Empty messages x{empty_message_counter}')

    save_chats_text_history()
    save_last_message_id(to_id)
    if to_id <= 1:
        print('History was fully dumped (down).')
        return
    if found_real:
        return await get_chat_history_down(bot, to_id, lookahead)
    if lookahead:
        return await get_chat_history_down(bot, to_id, lookahead - 1)
    print('No more messages within lookahead window. Stopping.')


def save_last_message_id(message_id):
    path = os.path.join(base_path, 'last_message_id.txt')
    with open(path, 'w') as f:
        f.write(str(message_id))
    return path


async def offer_downward_dump(bot, message_id, lookahead):
    saved_path = save_last_message_id(message_id)
    print(f'\n[!] Live message captured: id={message_id} (saved to {saved_path}).')
    loop = asyncio.get_running_loop()
    answer = await loop.run_in_executor(
        None, input,
        '    Start dumping history DOWN from this id now? [Y/n]: '
    )
    if answer.strip().lower() in ('', 'y', 'yes'):
        await get_chat_history_down(bot, from_id=message_id + 1, lookahead=lookahead)
        print_dump_summary()
        print('Downward dump finished. Continuing to listen for new messages...')
        return True
    print(f'Skipped. You can rerun later with: --start-from-id {message_id}')
    return False


def ask_bot_token():
    # The interactive prompt used to accept a paste with a newline or a space and hand the
    # mess to Telethon, which then failed somewhere further away. Ask again here instead,
    # where the mistake is easy to name. EOF (piped input) ends the loop.
    while True:
        try:
            token = input('Enter token bot: ').strip()
        except EOFError:
            print('ERROR: token was not provided, and there is no input to read. Pass it with --token')
            sys.exit(1)
        if ':' in token:
            return token
        print('ERROR: wrong format, use: 123456789:AAAbbb...; copying the whole line from @BotFather')


async def bot_auth(bot_token, proxy=None, output_dir=None, resume=False):
    # TODO: make not global
    global base_path
    # Name the missing variable instead of letting Telethon fail on the "Telegram" host,
    # which reads like a network or firewall problem.
    if not API_ID or not API_HASH:
        print('ERROR: API_ID and API_HASH are not set. Get them from https://my.telegram.org and pass them as environment variables, e.g. API_ID=123456 API_HASH=abcdef python dumper.py')
        sys.exit(1)
    if ':' not in bot_token:
        print("ERROR: token must look like 123456:ABC-DEF...; check the value passed")
        sys.exit(1)
    bot_id = bot_token.split(':')[0]
    if output_dir:
        base_path = os.path.join(output_dir, bot_id)
    else:
        base_path = bot_id
    if not os.path.exists(base_path):
        os.makedirs(base_path, exist_ok=True)
        # True only when the directory itself is new. An invalid token removes the
        # empty directory this run created, and only that one: a dump rotated to
        # <bot_id>_<timestamp> is the user's data, and it is left where it is.
        created_now = True
    elif not resume:
        created_now = False
        import time
        new_path = f'{base_path}_{str(int(time.time()))}'
        os.rename(base_path, new_path)
        os.mkdir(base_path)
        old_session = os.path.join(new_path, f'{bot_id}.session')
        new_session = os.path.join(base_path, f'{bot_id}.session')
        if os.path.exists(old_session):
            shutil.copyfile(old_session, new_session)
    else:
        # resume: an existing dump is continued in place, never rotated.
        created_now = False

    # advantages of Telethon using for bots: https://github.com/telegram-mtproto/botapi-comparison
    try:
        bot = await TelegramClient(os.path.join(base_path, bot_id), API_ID, API_HASH, proxy=proxy).start(bot_token=bot_token)
        bot.id = bot_id
        bot.resuming = resume
    except AccessTokenExpiredError:
        # An expired token and an invalid one are neither the same mistake nor the same
        # fix: revoked means the owner has to revoke and reissue, wrong means a typo.
        print('ERROR: bot token has expired, it was revoked. Issue a new one with @BotFather and try again.')
        sys.exit(1)
    except AccessTokenInvalidError:
        # Nothing useful is in the directory: the client never started, so the only
        # file is the session Telethon made on the way to the failed login. Leaving
        # it behind makes the next run rotate an empty dump and mistake the bot for
        # a previously used one. Only the created directory is removed; a previous
        # dump already rotated to <bot_id>_<timestamp> is left where it is.
        if created_now:
            shutil.rmtree(base_path, ignore_errors=True)
        print('ERROR: bot token is invalid or corrupted. Use: 123456789:AAAbbb...; check that you copied the whole string and the bot ID matches')
        sys.exit(1)

    me = await bot.get_me()
    print_bot_info(me)
    user = await bot(GetFullUserRequest(me))
    all_users[me.id] = user
    user_info = user.users[0].to_dict()
    user_info['token'] = bot_token
    with open(os.path.join(base_path, 'bot.json'), 'w') as bot_info_file:
        json.dump(user_info, bot_info_file, default=str)

    return bot


async def main(args):
    proxy = (socks.SOCKS5, '127.0.0.1', 9050) if args.tor else None
    bot_token = args.token or ask_bot_token()
    resume = getattr(args, 'resume', False)
    start_from_id = args.start_from_id
    if resume:
        directory = os.path.join(args.output or '', bot_token.split(':')[0])
        checkpoint = os.path.join(directory, 'last_message_id.txt')
        try:
            with open(checkpoint, encoding='ascii') as saved:
                start_from_id = int(saved.read().strip())
            if start_from_id < 0:
                raise ValueError('negative message id')
        except (OSError, ValueError):
            raise SystemExit(
                f'Cannot resume: {checkpoint} is missing or invalid. '
                'Start a downward dump with --down first.'
            ) from None
    bot = await bot_auth(bot_token, proxy=proxy, output_dir=args.output, resume=resume)

    offer_state = {'pending': args.listen_only}
    did_dump = bool(args.start_from_id) or not args.listen_only

    @bot.on(events.NewMessage)
    async def save_new_user_history(event):
        #TODO: old messages processing
        sender = event.message.sender
        chat = await event.get_chat()
        chat_id = get_chat_id(event.message, bot.id)
        if not chat_id in all_chats:
            if isinstance(event.message.peer_id, (PeerChat, PeerChannel)):
                await save_chat_photo(bot, chat)
            all_chats[chat_id] = event.message.input_chat
            print('='*20 + f'\nNEW CHAT DETECTED: {chat_id} {chat_display_name(chat)}')
            if isinstance(sender, User) and sender.id not in all_users:
                print_user_info(sender)
                save_user_info(sender)
                await save_user_photos(bot, sender)

        await process_message(bot, event.message)
        save_chats_text_history()

        # offer once: a declined offer prints how to rerun with --start-from-id
        if offer_state['pending']:
            offer_state['pending'] = False
            await offer_downward_dump(bot, event.message.id, args.lookahead)

    if resume or start_from_id:
        await get_chat_history_down(bot, from_id=start_from_id, lookahead=args.lookahead)
    elif args.listen_only:
        print("Bot history dumping disabled due to `--listen-only` flag, switching to the listen mode...")
    elif args.down:
        max_id = await probe_max_id(bot)
        if max_id:
            print(f'Highest probed id: {max_id}. Dumping downwards from {max_id + 1}...')
            await get_chat_history_down(bot, from_id=max_id + 1, lookahead=args.lookahead)
        else:
            print('No messages found via id probe. Nothing to dump downwards.')
    else:
        await get_chat_history(bot, from_id=HISTORY_DUMP_STEP, to_id=0, lookahead=args.lookahead)

    if did_dump:
        print_dump_summary()

    if getattr(args, 'no_listen', False):
        if hasattr(bot, 'disconnect'):
            res = bot.disconnect()
            if asyncio.iscoroutine(res):
                await res
        return

    print('Press Ctrl+C to stop listening for new messages...')
    await bot.run_until_disconnected()


def build_parser():
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", help="Telegram bot token to check")
    parser.add_argument("--listen-only", help="Don't dump all the bot history", action="store_true")
    parser.add_argument("--lookahead", help="Additional cycles to skip empty messages",
                        default=LOOKAHEAD_STEP_COUNT, type=int)
    parser.add_argument("--batch-size", help="Number of message ids requested per cycle (default: 200)",
                        default=HISTORY_DUMP_STEP, type=int)
    parser.add_argument("--start-from-id", help="Dump history downwards starting from this message id",
                        default=0, type=int)
    parser.add_argument("--down", help="Walk message ids downwards (auto-probes max id if --start-from-id is not set)",
                        action="store_true")
    parser.add_argument("--resume", help="Continue a downward dump from the saved last_message_id.txt",
                        action="store_true")
    parser.add_argument("--no-photos", help="Skip downloading user profile photos", action="store_true")
    parser.add_argument("--no-media", help="Skip downloading message media (photos and documents); keep metadata only",
                        action="store_true")
    parser.add_argument("--no-history", help="Do not write per-chat text history files",
                        action="store_true")
    parser.add_argument("--users-csv", help="Save users to a single users.csv instead of per-user JSON dirs",
                        action="store_true")
    parser.add_argument("--tor", help="enable Tor socks proxy", action="store_true")
    parser.add_argument("--output", help="Directory to save the dump (default: ./<bot_id>)")
    parser.add_argument("--no-listen", help="Exit after dumping history instead of listening for new messages",
                        action="store_true")
    return parser


def parse_args(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.listen_only and args.no_listen:
        parser.error("Cannot combine --listen-only with --no-listen")
    if args.resume and (args.listen_only or args.start_from_id):
        parser.error("Cannot combine --resume with --listen-only or --start-from-id")
    return args


if __name__ == '__main__':
    sys.stdout.reconfigure(line_buffering=True)  # logs show up under nohup/systemd
    args = parse_args()

    NO_PHOTOS = args.no_photos
    USERS_CSV = args.users_csv
    NO_MEDIA = args.no_media
    NO_HISTORY = args.no_history
    HISTORY_DUMP_STEP = max(1, args.batch_size)

    try:
        asyncio.run(main(args))
    except KeyboardInterrupt:
        downward = args.resume or args.start_from_id or (args.down and not args.listen_only)
        print('Interrupted. History so far is saved' + ('; continue with --resume.' if downward else '.'))
        sys.exit(130)
