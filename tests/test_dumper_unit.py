"""Unit tests for new logic added to dumper.py."""
import csv
import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import dumper
from telethon.tl.types import (
    ReplyInlineMarkup, ReplyKeyboardMarkup, ReplyKeyboardHide, KeyboardButtonRow,
    KeyboardButton, KeyboardInlineButton, KeyboardInlineButtonRow,
    ButtonTypeDefault, InlineButtonTypeCallback, InlineButtonTypeUrl, InlineButtonTypeWebView,
)
from telethon.tl.types import (
    PeerUser, PeerChat, PeerChannel,
    MessageEmpty, MessageMediaPhoto, MessageMediaGeo, MessageMediaContact,
    MessageMediaPoll, MessageMediaVenue, MessageMediaDice, MessageMediaGame,
    MessageMediaInvoice, MessageMediaGeoLive, MessageMediaWebPage,
)


@pytest.fixture(autouse=True)
def reset_module_state(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(dumper, "API_ID", 123456)
    monkeypatch.setattr(dumper, "API_HASH", "abcdef")
    monkeypatch.setattr(dumper, "base_path", str(tmp_path))
    monkeypatch.setattr(dumper, "all_chats", {})
    monkeypatch.setattr(dumper, "all_users", {})
    monkeypatch.setattr(dumper, "messages_by_chat", {})
    monkeypatch.setattr(dumper, "message_counts_by_chat", {})
    monkeypatch.setattr(dumper, "NO_PHOTOS", False)
    monkeypatch.setattr(dumper, "USERS_CSV", False)
    monkeypatch.setattr(dumper, "NO_MEDIA", False)
    monkeypatch.setattr(dumper, "NO_HISTORY", False)
    monkeypatch.setattr(dumper, "HISTORY_DUMP_STEP", 200)
    yield


class FakeBot:
    """Awaitable callable returning a fixed response. Stand-in for TelegramClient."""
    def __init__(self, response=None, id="999"):
        self.response = response
        self.id = id
        self.calls = []
        self.downloaded_photos = []
        self.entity = None
        self.entity_calls = []

    async def __call__(self, request):
        self.calls.append(request)
        return self.response

    async def get_entity(self, peer):
        self.entity_calls.append(peer)
        return self.entity

    async def download_profile_photo(self, entity, file=None):
        self.downloaded_photos.append((entity, file))
        return "fake_photo.jpg"



# ---------- chat_display_name ----------

def test_chat_display_name_user_with_username():
    user = SimpleNamespace(first_name="Ivan", last_name="Petrov", username="ivanp")
    assert dumper.chat_display_name(user) == "Ivan Petrov (@ivanp)"


def test_chat_display_name_user_no_username():
    user = SimpleNamespace(first_name="Ivan", last_name=None, username=None)
    assert dumper.chat_display_name(user) == "Ivan"


def test_chat_display_name_group_no_username():
    group = SimpleNamespace(title="My Group", username=None)
    assert dumper.chat_display_name(group) == '"My Group"'


def test_chat_display_name_channel_with_username():
    chan = SimpleNamespace(title="News", username="news")
    assert dumper.chat_display_name(chan) == '"News" (@news)'


def test_chat_display_name_anonymous_user_with_username_only():
    obj = SimpleNamespace(first_name=None, last_name=None, username="solo")
    assert dumper.chat_display_name(obj) == "@solo"


def test_chat_display_name_unknown():
    assert dumper.chat_display_name(SimpleNamespace()) == "?"


# ---------- get_chat_id ----------

def _msg(peer_id, from_id=None):
    return SimpleNamespace(peer_id=peer_id, from_id=from_id, to_id=None)


def test_get_chat_id_peer_user():
    m = _msg(PeerUser(user_id=42))
    assert dumper.get_chat_id(m, bot_id=999) == "42"


def test_get_chat_id_peer_chat():
    m = _msg(PeerChat(chat_id=777), from_id=PeerUser(user_id=42))
    assert dumper.get_chat_id(m, bot_id=999) == "777"


def test_get_chat_id_peer_channel():
    m = _msg(PeerChannel(channel_id=12345), from_id=PeerUser(user_id=42))
    assert dumper.get_chat_id(m, bot_id=999) == "12345"


# ---------- get_from_id ----------

def test_get_from_id_pm_incoming():
    m = _msg(PeerUser(user_id=42), from_id=PeerUser(user_id=42))
    assert dumper.get_from_id(m, bot_id=999) == "42"


def test_get_from_id_pm_outgoing_from_bot():
    m = _msg(PeerUser(user_id=42), from_id=PeerUser(user_id=999))
    assert dumper.get_from_id(m, bot_id=999) == "999"


def test_get_from_id_basic_group():
    m = _msg(PeerChat(chat_id=777), from_id=PeerUser(user_id=42))
    assert dumper.get_from_id(m, bot_id=999) == "42"


def test_get_from_id_supergroup():
    m = _msg(PeerChannel(channel_id=12345), from_id=PeerUser(user_id=42))
    assert dumper.get_from_id(m, bot_id=999) == "42"


# ---------- append_user_csv ----------

def _user_stub(**overrides):
    base = dict(id=1, username="u", first_name="F", last_name="L",
                phone="+1", lang_code="en", bot=False, premium=False,
                verified=False, scam=False, fake=False)
    base.update(overrides)
    return SimpleNamespace(**base)


def test_append_user_csv_creates_with_header(tmp_path):
    dumper.append_user_csv(_user_stub(id=42, username="alice"))
    rows = list(csv.DictReader((tmp_path / "users.csv").open()))
    assert len(rows) == 1
    assert rows[0]["id"] == "42"
    assert rows[0]["username"] == "alice"


def test_append_user_csv_appends_no_duplicate_header(tmp_path):
    dumper.append_user_csv(_user_stub(id=1, username="a"))
    dumper.append_user_csv(_user_stub(id=2, username="b"))
    rows = list(csv.DictReader((tmp_path / "users.csv").open()))
    assert [r["id"] for r in rows] == ["1", "2"]


# ---------- save_user_info ----------

def test_save_user_info_users_csv_skips_json_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(dumper, "USERS_CSV", True)
    dumper.save_user_info(_user_stub(id=42))
    assert (tmp_path / "users.csv").exists()
    assert not (tmp_path / "42").exists()


def test_save_user_info_default_writes_json_dir(tmp_path):
    user = _user_stub(id=42)
    user.to_dict = lambda: {"id": 42, "username": "u"}
    dumper.save_user_info(user)
    assert (tmp_path / "42").is_dir()
    assert (tmp_path / "42" / "42.json").exists()
    assert not (tmp_path / "users.csv").exists()


# ---------- save_user_photos NO_PHOTOS ----------

@pytest.mark.asyncio
async def test_save_user_photos_no_photos_skips_api(monkeypatch):
    monkeypatch.setattr(dumper, "NO_PHOTOS", True)
    bot = FakeBot()
    await dumper.save_user_photos(bot, _user_stub(id=42))
    assert bot.calls == []

# ---------- save_chat_photo ----------
# NO_PHOTOS = True
@pytest.mark.asyncio
async def test_save_chat_photo_no_photos_skips_api(monkeypatch):
    monkeypatch.setattr(dumper, "NO_PHOTOS", True)
    bot = FakeBot()
    chat = SimpleNamespace(id=12345)
    await dumper.save_chat_photo(bot, chat)
    assert len(bot.downloaded_photos) == 0

# NO_PHOTOS = False
@pytest.mark.asyncio
async def test_save_chat_photo_works(monkeypatch):
    monkeypatch.setattr(dumper, "NO_PHOTOS", False)
    bot = FakeBot()
    chat = SimpleNamespace(id=12345)
    await dumper.save_chat_photo(bot, chat)
    assert len(bot.downloaded_photos) == 1

# ---------- save_chats_text_history ----------

def test_save_chats_text_history_no_history(monkeypatch, tmp_path):
    monkeypatch.setattr(dumper, "NO_HISTORY", True)
    monkeypatch.setattr(dumper, "messages_by_chat",
                        {"100": {"buf": ["[1][1][...] hi"], "history": []}})
    dumper.save_chats_text_history()
    assert list(tmp_path.iterdir()) == []


def test_save_chats_text_history_writes_default(monkeypatch, tmp_path):
    monkeypatch.setattr(dumper, "messages_by_chat",
                        {"100": {"buf": ["a", "b"], "history": []}})
    dumper.save_chats_text_history()
    p = tmp_path / "100" / "100_history.txt"
    assert p.read_text() == "a\nb\n"


def test_save_chats_text_history_skips_empty_buf(monkeypatch, tmp_path):
    monkeypatch.setattr(dumper, "messages_by_chat",
                        {"100": {"buf": [], "history": []}})
    dumper.save_chats_text_history()
    assert list(tmp_path.iterdir()) == []


# ---------- dump summary ----------

def test_get_dump_summary_empty():
    assert dumper.get_dump_summary() == (0, 0, 0, 0)


def test_get_dump_summary_counts_in_memory_state_and_media(monkeypatch, tmp_path):
    monkeypatch.setattr(dumper, "all_chats", {100: object(), 200: object()})
    monkeypatch.setattr(dumper, "all_users", {1: object(), 2: object()})
    monkeypatch.setattr(
        dumper,
        "messages_by_chat",
        {
            "100": {"history": ["first", "second"], "buf": ["third"]},
            "300": {"history": ["fourth"], "buf": []},
        },
    )
    monkeypatch.setattr(dumper, "message_counts_by_chat", {"100": 3, "300": 1})

    first_media_dir = tmp_path / "100" / "media"
    first_media_dir.mkdir(parents=True)
    (first_media_dir / "photo.jpg").write_bytes(b"photo")
    (tmp_path / "100" / "profile.jpg").write_bytes(b"profile")
    nested_media_dir = tmp_path / "300" / "media" / "documents"
    nested_media_dir.mkdir(parents=True)
    (nested_media_dir / "report.pdf").write_bytes(b"document")
    (tmp_path / "bot.json").write_text("{}")
    (tmp_path / "100" / "100.json").write_text("{}")
    (tmp_path / "100" / "100_history.txt").write_text("first\nsecond\n")

    assert dumper.get_dump_summary() == (2, 2, 4, 3)


def test_get_dump_summary_counts_messages_without_history(monkeypatch):
    monkeypatch.setattr(dumper, "message_counts_by_chat", {"100": 2})
    monkeypatch.setattr(dumper, "messages_by_chat", {})
    assert dumper.get_dump_summary() == (1, 0, 2, 0)


def test_get_dump_summary_does_not_double_count_marked_chat_id(monkeypatch):
    monkeypatch.setattr(dumper, "all_chats", {-1001234567: object()})
    monkeypatch.setattr(
        dumper,
        "messages_by_chat",
        {"1234567": {"history": ["one"], "buf": []}},
    )
    monkeypatch.setattr(dumper, "message_counts_by_chat", {"1234567": 1})
    assert dumper.get_dump_summary() == (1, 0, 1, 0)


def test_print_dump_summary(capsys):
    dumper.print_dump_summary()
    assert capsys.readouterr().out == (
        "Done: 0 chats, 0 users, 0 messages, 0 media files\n"
    )


# ---------- process_message text format ----------

def _message(message_id, from_peer, peer_id, text="hi"):
    return SimpleNamespace(
        id=message_id, from_id=from_peer, peer_id=peer_id, to_id=None,
        date="2026-04-01", message=text, action=None, media=None,
    )


@pytest.mark.asyncio
async def test_process_message_pm_incoming_format(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42), text="hello")
    await dumper.process_message(FakeBot(), m)
    out = capsys.readouterr().out
    assert "[5][42][2026-04-01] hello" in out


@pytest.mark.asyncio
async def test_process_message_pm_outgoing_format(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=999), PeerUser(user_id=42), text="reply")
    await dumper.process_message(FakeBot(), m)
    out = capsys.readouterr().out
    assert "[5][999][to:42][2026-04-01] reply" in out


@pytest.mark.asyncio
async def test_process_message_basic_group_format(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=42), PeerChat(chat_id=777), text="ho")
    await dumper.process_message(FakeBot(), m)
    out = capsys.readouterr().out
    assert "[5][from:42][group:777][2026-04-01] ho" in out


@pytest.mark.asyncio
async def test_process_message_supergroup_format(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=42), PeerChannel(channel_id=8888), text="x")
    await dumper.process_message(FakeBot(), m)
    out = capsys.readouterr().out
    assert "[5][from:42][group:8888][2026-04-01] x" in out


# ---------- history walk chat discovery ----------

def _group_entity(chat_id, title):
    entity = SimpleNamespace(
        id=chat_id, title=title, username=None,
        first_name=None, last_name=None,
        to_dict=lambda: {'id': chat_id, 'title': title},
    )
    return entity


@pytest.mark.asyncio
async def test_history_walk_saves_chat_info_and_photo(tmp_path):
    bot = FakeBot()
    bot.entity = _group_entity(777, 'Test Group')
    m = _message(5, PeerUser(user_id=42), PeerChat(chat_id=777), text="ho")
    await dumper.process_message(bot, m)

    info_path = tmp_path / '777' / '777.json'
    assert info_path.exists()
    assert json.load(open(info_path))['title'] == 'Test Group'
    assert bot.downloaded_photos, 'chat photo should be saved'
    assert bot.entity_calls == [PeerChat(chat_id=777)]


@pytest.mark.asyncio
async def test_history_walk_fetches_entity_once_per_chat(tmp_path):
    bot = FakeBot()
    bot.entity = _group_entity(777, 'Test Group')
    await dumper.process_message(bot, _message(5, PeerUser(user_id=42), PeerChat(chat_id=777)))
    await dumper.process_message(bot, _message(6, PeerUser(user_id=43), PeerChat(chat_id=777)))
    assert len(bot.entity_calls) == 1


@pytest.mark.asyncio
async def test_history_walk_respects_no_photos(tmp_path, monkeypatch):
    monkeypatch.setattr(dumper, "NO_PHOTOS", True)
    bot = FakeBot()
    bot.entity = _group_entity(777, 'Test Group')
    await dumper.process_message(bot, _message(5, PeerUser(user_id=42), PeerChat(chat_id=777)))

    assert (tmp_path / '777' / '777.json').exists(), 'info json should still be saved'
    assert not bot.downloaded_photos, 'photo download should be skipped with --no-photos'


# ---------- process_message NO_HISTORY ----------

@pytest.mark.asyncio
async def test_process_message_no_history_skips_buffer(monkeypatch):
    monkeypatch.setattr(dumper, "NO_HISTORY", True)
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42))
    await dumper.process_message(FakeBot(), m)
    assert dumper.messages_by_chat == {}
    assert dumper.message_counts_by_chat == {"42": 1}


@pytest.mark.asyncio
async def test_process_message_default_appends_buffer(monkeypatch):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42), text="hi")
    await dumper.process_message(FakeBot(), m)
    assert "42" in dumper.messages_by_chat
    assert any("hi" in line for line in dumper.messages_by_chat["42"]["buf"])


# ---------- process_message NO_MEDIA ----------

@pytest.mark.asyncio
async def test_process_message_no_media_keeps_text(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "NO_MEDIA", True)
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    save_calls = []
    async def fake_save(*a, **kw): save_calls.append(a)
    monkeypatch.setattr(dumper, "save_media_photo", fake_save)

    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaPhoto(photo=SimpleNamespace(id=12345))
    await dumper.process_message(FakeBot(), m)

    assert save_calls == []
    assert "Photo: media/12345.jpg" in capsys.readouterr().out


# ---------- process_message media descriptions ----------

@pytest.mark.asyncio
async def test_process_message_media_poll(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    poll = SimpleNamespace(
        question="Do you prefer Python or Go?",
        answers=["Python", "Go", "Both"],
    )
    m = _message(10, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaPoll(poll=poll, results=None)
    await dumper.process_message(FakeBot(), m)
    assert 'Poll: "Do you prefer Python or Go?" [3 options]' in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_poll_text_with_entities(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    q_obj = SimpleNamespace(text="Single choice?")
    poll = SimpleNamespace(question=q_obj, answers=[SimpleNamespace(text="Yes")])
    m = _message(11, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaPoll(poll=poll, results=None)
    await dumper.process_message(FakeBot(), m)
    assert 'Poll: "Single choice?" [1 option]' in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_venue(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(12, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaVenue(
        geo=SimpleNamespace(lat=40.785091, long=-73.968285),
        title="Central Park",
        address="New York, NY",
        provider="foursquare",
        venue_id="123",
        venue_type="park",
    )
    await dumper.process_message(FakeBot(), m)
    assert "Venue: Central Park, New York, NY" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_dice(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(13, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaDice(value=6, emoticon="🎲")
    await dumper.process_message(FakeBot(), m)
    assert "Dice: 🎲 6" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_game(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(14, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaGame(game=SimpleNamespace(title="Corsairs"))
    await dumper.process_message(FakeBot(), m)
    assert "Game: Corsairs" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_invoice(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(15, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaInvoice(
        title="Donation",
        description="Support dev",
        currency="USD",
        total_amount=500,
        start_param="donate",
    )
    await dumper.process_message(FakeBot(), m)
    assert "Invoice: Donation (500 USD)" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_geo_live(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(16, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaGeoLive(
        geo=SimpleNamespace(long=37.6176, lat=55.7558),
        period=900,
    )
    await dumper.process_message(FakeBot(), m)
    assert "Live geoposition: 55.7558, 37.6176 (period: 900s)" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_geo_is_lat_long(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(17, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaGeo(geo=SimpleNamespace(long=2.2945, lat=48.8584))
    await dumper.process_message(FakeBot(), m)
    assert "Geoposition: 48.8584, 2.2945" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_contact_without_vcard(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(18, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaContact(phone_number="+10000000000", first_name="QA", last_name="Fake",
                                  vcard="", user_id=0)
    await dumper.process_message(FakeBot(), m)
    assert capsys.readouterr().out.rstrip().endswith("Vcard: phone +10000000000, QA Fake")


@pytest.mark.asyncio
async def test_process_message_media_webpage(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(17, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaWebPage(
        webpage=SimpleNamespace(title="Example Domain", url="https://example.com")
    )
    await dumper.process_message(FakeBot(), m)
    assert "WebPage: Example Domain (https://example.com)" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_venue_partial(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(18, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaVenue(
        geo=None,
        title="Eiffel Tower",
        address="",
        provider="",
        venue_id="",
        venue_type="",
    )
    await dumper.process_message(FakeBot(), m)
    assert "Venue: Eiffel Tower" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_dice_emoticon_only(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(19, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaDice(value=None, emoticon="🎯")
    await dumper.process_message(FakeBot(), m)
    assert "Dice: 🎯" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_process_message_media_webpage_url_only(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(20, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.media = MessageMediaWebPage(
        webpage=SimpleNamespace(title="", url="https://example.org")
    )
    await dumper.process_message(FakeBot(), m)
    assert "WebPage: https://example.org" in capsys.readouterr().out


# ---------- process_message empty-counter print contract ----------

@pytest.mark.asyncio
async def test_process_message_prints_empty_counter_on_transition(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42), text="ok")
    await dumper.process_message(FakeBot(), m, empty_message_counter=29)
    out = capsys.readouterr().out
    assert out.count("Empty messages x29") == 1


@pytest.mark.asyncio
async def test_process_message_no_empty_print_when_counter_zero(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42), text="ok")
    await dumper.process_message(FakeBot(), m, empty_message_counter=0)
    out = capsys.readouterr().out
    assert "Empty messages" not in out


# ---------- process_message discover_user paths ----------

@pytest.mark.asyncio
async def test_process_message_resolves_outgoing_bot_recipient(monkeypatch):
    user_obj = _user_stub(id=42)
    user_obj.to_dict = lambda: {"id": 42}
    bot = FakeBot(response=SimpleNamespace(users=[user_obj]))
    resolved = []
    monkeypatch.setattr(dumper, "save_user_info", lambda u: resolved.append(("save", u.id)))
    monkeypatch.setattr(dumper, "print_user_info", lambda u: None)
    monkeypatch.setattr(dumper, "remove_old_text_history", lambda uid: None)
    async def fake_photos(b, u): resolved.append(("photos", u.id))
    monkeypatch.setattr(dumper, "save_user_photos", fake_photos)

    # Outgoing bot → user (user not yet in all_users).
    m = _message(5, PeerUser(user_id=999), PeerUser(user_id=42), text="hi user")
    await dumper.process_message(bot, m)

    assert ("save", 42) in resolved
    assert ("photos", 42) in resolved
    assert "42" in dumper.all_users


@pytest.mark.asyncio
async def test_process_message_does_not_resolve_known_user(monkeypatch):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    bot = FakeBot()
    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42))
    await dumper.process_message(bot, m)
    assert bot.calls == []  # no GetFullUserRequest issued


# ---------- discover_user ----------

@pytest.mark.asyncio
async def test_discover_user_resolves_and_caches(monkeypatch):
    user_obj = _user_stub(id=42)
    user_obj.to_dict = lambda: {"id": 42}
    bot = FakeBot(response=SimpleNamespace(users=[user_obj]))
    monkeypatch.setattr(dumper, "save_user_info", lambda u: None)
    monkeypatch.setattr(dumper, "print_user_info", lambda u: None)
    monkeypatch.setattr(dumper, "remove_old_text_history", lambda uid: None)
    async def noop(*a, **kw): pass
    monkeypatch.setattr(dumper, "save_user_photos", noop)

    await dumper.discover_user(bot, "42")
    assert "42" in dumper.all_users
    assert len(bot.calls) == 1


@pytest.mark.asyncio
async def test_discover_user_skips_when_known(monkeypatch):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    bot = FakeBot()
    await dumper.discover_user(bot, "42")
    assert bot.calls == []


# ---------- probe_max_id ----------

@pytest.mark.asyncio
async def test_probe_max_id_returns_highest_real():
    real_ids = {1, 10, 100}
    candidates = [10 ** i for i in range(0, 10)]
    msgs = [SimpleNamespace(id=c) if c in real_ids else MessageEmpty(id=c, peer_id=None)
            for c in candidates]
    bot = FakeBot(response=SimpleNamespace(messages=msgs))
    assert await dumper.probe_max_id(bot) == 100


class IdBot:
    """Answers GetMessagesRequest like Telegram: one entry per requested id, real if id <= last."""
    def __init__(self, last):
        self.last = last

    async def __call__(self, request):
        return SimpleNamespace(messages=[
            SimpleNamespace(id=i) if 0 < i <= self.last else MessageEmpty(id=i, peer_id=None)
            for i in request.id])


@pytest.mark.asyncio
async def test_probe_max_id_finds_messages_above_the_power_of_ten():
    assert await dumper.probe_max_id(IdBot(last=120)) == 120


@pytest.mark.asyncio
async def test_probe_max_id_reports_newer_messages_once(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "HISTORY_DUMP_STEP", 2)
    assert await dumper.probe_max_id(IdBot(last=120)) == 120
    assert capsys.readouterr().out.count("found newer messages") == 1


@pytest.mark.asyncio
async def test_upward_dump_keeps_going_while_batches_have_messages(monkeypatch):
    seen = []

    async def record(bot, m, counter=0):
        if isinstance(m, MessageEmpty):
            return True
        seen.append(m.id)
        return False
    monkeypatch.setattr(dumper, "process_message", record)
    monkeypatch.setattr(dumper, "save_chats_text_history", lambda: None)
    await dumper.get_chat_history(IdBot(last=999), from_id=dumper.HISTORY_DUMP_STEP, to_id=0)
    assert seen == list(range(1, 1000))


@pytest.mark.asyncio
async def test_probe_max_id_all_empty_returns_zero():
    candidates = [10 ** i for i in range(0, 10)]
    msgs = [MessageEmpty(id=c, peer_id=None) for c in candidates]
    bot = FakeBot(response=SimpleNamespace(messages=msgs))
    assert await dumper.probe_max_id(bot) == 0


# --- service messages (#33) -------------------------------------------------

from telethon.tl.types import (  # noqa: E402
    MessageActionBoostApply, MessageActionChatAddUser, MessageActionChatCreate,
    MessageActionChatDeletePhoto, MessageActionChatDeleteUser, MessageActionChatEditTitle,
    MessageActionChatJoinedByLink, MessageActionChatMigrateTo, MessageActionCustomAction,
    MessageActionGroupCall, MessageActionHistoryClear, MessageActionPhoneCall,
    MessageActionPinMessage,
)


@pytest.mark.parametrize("action, from_id, reply_to_msg_id, expected", [
    (MessageActionChatCreate(title="Team", users=[1, 2]), None, None, 'Created the group "Team"'),
    (MessageActionChatEditTitle(title="New name"), None, None, 'Changed the group title to "New name"'),
    (MessageActionChatDeletePhoto(), None, None, 'Removed the group photo'),
    (MessageActionChatAddUser(users=[42]), 42, None, 'Joined the group'),
    (MessageActionChatAddUser(users=[7, 8]), 42, None, 'Added 7, 8 to the group'),
    (MessageActionChatJoinedByLink(inviter_id=5), 42, None, 'Joined the group via invite link'),
    (MessageActionChatDeleteUser(user_id=42), 42, None, 'Left the group'),
    (MessageActionChatDeleteUser(user_id=7), 42, None, 'Removed 7 from the group'),
    (MessageActionChatMigrateTo(channel_id=100), None, None, 'Upgraded the group to a supergroup'),
    (MessageActionPinMessage(), None, 17, 'Pinned message 17'),
    (MessageActionPinMessage(), None, None, 'Pinned a message'),
    (MessageActionHistoryClear(), None, None, 'Cleared the chat history'),
    (MessageActionCustomAction(message="Bot says hi"), None, None, 'Bot says hi'),
    (MessageActionPhoneCall(call_id=1, duration=65), None, None, 'Phone call (65 s)'),
    (MessageActionGroupCall(call=None, duration=None), None, None, 'Started a group call'),
])
def test_describe_service_action(action, from_id, reply_to_msg_id, expected):
    assert dumper.describe_service_action(
        action, from_id=from_id, reply_to_msg_id=reply_to_msg_id,
    ) == expected


def test_describe_service_action_keeps_repr_for_unmapped_types():
    """An action without a description keeps what the history recorded before."""
    action = MessageActionBoostApply(boosts=2)
    assert dumper.describe_service_action(action) == str(action)


def _service_message(action, reply_to=None):
    """A service message in a basic group, sent by user 42."""
    return SimpleNamespace(
        id=5, peer_id=PeerChat(chat_id=100), from_id=PeerUser(user_id=42), to_id=None,
        date="2026-09-11 10:00:00", media=None, message="", action=action, reply_to=reply_to,
    )


def _history_line():
    (chat,) = dumper.messages_by_chat.values()
    return chat["buf"][-1]


@pytest.mark.asyncio
async def test_service_message_lands_in_history_as_readable_text():
    """Goes through the real get_from_id, so the self-join check sees the actual sender."""
    await dumper.process_message(FakeBot(), _service_message(MessageActionChatAddUser(users=[42])))

    line = _history_line()
    assert line.endswith("Joined the group")
    assert "MessageActionChatAddUser" not in line
    assert line.startswith("[5][from:42]")


@pytest.mark.asyncio
async def test_pinned_service_message_names_the_pinned_message():
    reply_to = SimpleNamespace(reply_to_msg_id=17)
    await dumper.process_message(FakeBot(), _service_message(MessageActionPinMessage(), reply_to))

    assert _history_line().endswith("Pinned message 17")


def test_parse_args_no_listen():
    args = dumper.parse_args(["--token", "123:abc", "--no-listen"])
    assert args.no_listen is True
    assert args.listen_only is False


def test_parse_args_listen_only_and_no_listen_rejected():
    with pytest.raises(SystemExit):
        dumper.parse_args(["--token", "123:abc", "--listen-only", "--no-listen"])


@pytest.mark.asyncio
async def test_main_exits_early_on_no_listen(monkeypatch, tmp_path):
    disconnect_called = []
    run_until_disconnected_called = []

    class DummyBot(FakeBot):
        def __init__(self):
            super().__init__(response=SimpleNamespace(users=[SimpleNamespace(to_dict=lambda: {})]))

        async def get_me(self):
            return SimpleNamespace(id=999)

        def on(self, event):
            return lambda fn: fn

        async def disconnect(self):
            disconnect_called.append(True)

        async def run_until_disconnected(self):
            run_until_disconnected_called.append(True)

    class DummyClient:
        def __init__(self, *a, **kw):
            pass

        async def start(self, **kw):
            return DummyBot()

    async def fake_get_chat_history(*a, **kw):
        return None

    monkeypatch.setattr(dumper, "TelegramClient", DummyClient)
    monkeypatch.setattr(dumper, "print_bot_info", lambda me: None)
    monkeypatch.setattr(dumper, "get_chat_history", fake_get_chat_history)

    args = SimpleNamespace(
        tor=False, token='999:fake', output=str(tmp_path), listen_only=False,
        start_from_id=0, down=False, lookahead=0, no_listen=True
    )
    await dumper.main(args)

    assert disconnect_called == [True]
    assert run_until_disconnected_called == []


# ---------- process_message: bot keyboard buttons ----------

def _buttons_message(markup, text="Choose:"):
    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42), text=text)
    m.reply_markup = markup
    return m


def _inline(label, button_type):
    return KeyboardInlineButton(text=label, type=button_type)


@pytest.mark.asyncio
async def test_process_message_inline_keyboard_buttons_line(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    markup = ReplyInlineMarkup(rows=[
        KeyboardInlineButtonRow(buttons=[
            _inline("Menu", InlineButtonTypeCallback(data=b"menu")),
            _inline("Help", InlineButtonTypeCallback(data=b"help")),
        ]),
        KeyboardInlineButtonRow(buttons=[
            _inline("🔎 Search", InlineButtonTypeCallback(data=b"search")),
            _inline("Website", InlineButtonTypeUrl(url="https://example.com")),
        ]),
    ])
    await dumper.process_message(FakeBot(), _buttons_message(markup))
    expected = "Buttons: [Menu] [Help] [🔎 Search] [Website → https://example.com]"
    out = capsys.readouterr().out
    assert "[5][42][2026-04-01] Choose:\n" + expected in out
    assert dumper.messages_by_chat["42"]["buf"][-1].endswith(expected)


@pytest.mark.asyncio
async def test_process_message_web_app_button_keeps_url(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    markup = ReplyInlineMarkup(rows=[
        KeyboardInlineButtonRow(buttons=[
            _inline("Open app", InlineButtonTypeWebView(url="https://app.example.com")),
        ]),
    ])
    await dumper.process_message(FakeBot(), _buttons_message(markup))
    out = capsys.readouterr().out
    assert "Buttons: [Open app → https://app.example.com]" in out


@pytest.mark.asyncio
async def test_process_message_reply_keyboard_buttons_line(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    markup = ReplyKeyboardMarkup(rows=[
        KeyboardButtonRow(buttons=[
            KeyboardButton(text="Yes", type=ButtonTypeDefault()),
            KeyboardButton(text="👍 No", type=ButtonTypeDefault()),
        ]),
    ])
    await dumper.process_message(FakeBot(), _buttons_message(markup))
    out = capsys.readouterr().out
    assert "Buttons: [Yes] [👍 No]" in out


@pytest.mark.asyncio
async def test_process_message_buttons_without_text(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    markup = ReplyKeyboardMarkup(rows=[
        KeyboardButtonRow(buttons=[KeyboardButton(text="Go", type=ButtonTypeDefault())]),
    ])
    await dumper.process_message(FakeBot(), _buttons_message(markup, text=""))
    out = capsys.readouterr().out
    assert "[5][42][2026-04-01] Buttons: [Go]" in out


@pytest.mark.asyncio
async def test_process_message_without_buttons_is_untouched(monkeypatch, capsys):
    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    await dumper.process_message(FakeBot(), _buttons_message(None))
    await dumper.process_message(FakeBot(), _buttons_message(ReplyKeyboardHide()))
    out = capsys.readouterr().out
    assert "Buttons:" not in out
    assert "[5][42][2026-04-01] Choose:" in out


@pytest.mark.asyncio
async def test_rich_message_history(monkeypatch, capsys):
    from telethon.tl import types as t

    monkeypatch.setattr(dumper, "all_users", {"42": object()})
    m = _message(5, PeerUser(user_id=42), PeerUser(user_id=42), text="")
    m.rich_message = t.RichMessage(blocks=[
        t.PageBlockParagraph(t.TextConcat([
            t.TextBold(t.TextPlain("Read ")),
            t.TextUrl(t.TextPlain("more"), "https://example.org", 0),
        ])),
        t.PageBlockButtonRow([t.PageButton(
            t.TextPlain("Go"), t.InlineButtonTypeUrl("https://example.org/go")
        )]),
        t.PageBlockDivider(),
    ], photos=[], documents=[])
    await dumper.process_message(FakeBot(), m)
    assert capsys.readouterr().out.splitlines() == [
        "[5][42][2026-04-01] Read more (https://example.org)",
        "Buttons: [Go → https://example.org/go]",
        "[PageBlockDivider]",
    ]
